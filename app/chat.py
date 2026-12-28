"""The conversation: one message in, one reply out, plus whatever it did.

Flow for every message:

    injection? -> block (no model call, no money)
    off-domain? -> decline, redirect
    classify -> read-only intents (price, quote, advice, portfolio) or money
                intents (buy, sip_*) or a clarifying question
    act -> the services own every write; this module only routes

The reply text for anything that moves money is templated from the ledger
result, so the numbers a user reads are the numbers that were written.
"""
from __future__ import annotations

import json

from . import config, guardrails, ledger, llm, logging_setup, nlu, purchases, replies, sips
from . import price as price_mod
from .money import format_gold, format_inr, paise_to_gold_units
from .timeutil import now, today

MONEY_INTENTS = {"buy", "sip_create", "sip_pause", "sip_resume", "sip_cancel", "invest_unspecified"}
READ_ONLY_LLM_INTENTS = {"price", "advice", "greeting", "portfolio", "sip_list", "off_domain", "unclear"}


# --------------------------------------------------------------------------
# chat state: the one follow-up question we allow ourselves
# --------------------------------------------------------------------------
def _set_pending(conn, user_id: str, payload: dict) -> None:
    conn.execute(
        """INSERT INTO chat_state (user_id, pending_json, updated_at) VALUES (?, ?, ?)
           ON CONFLICT(user_id) DO UPDATE SET pending_json = excluded.pending_json,
                                              updated_at = excluded.updated_at""",
        (user_id, json.dumps(payload), now().isoformat(timespec="milliseconds")),
    )


def _get_pending(conn, user_id: str) -> "dict | None":
    row = conn.execute("SELECT pending_json, updated_at FROM chat_state WHERE user_id = ?", (user_id,)).fetchone()
    if row is None or not row["pending_json"]:
        return None
    from datetime import datetime

    try:
        age = (now() - datetime.fromisoformat(row["updated_at"])).total_seconds()
    except ValueError:
        return None
    if age > config.get().pending_action_ttl_seconds:
        _clear_pending(conn, user_id)
        return None
    try:
        return json.loads(row["pending_json"])
    except json.JSONDecodeError:
        return None


def _clear_pending(conn, user_id: str) -> None:
    conn.execute("UPDATE chat_state SET pending_json = NULL WHERE user_id = ?", (user_id,))


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def _price_or_none(conn, request_id: str):
    try:
        return price_mod.get_price(conn, request_id=request_id)
    except price_mod.PriceUnavailable:
        return None


def _balance_payload(conn, user_id: str) -> dict:
    bal = ledger.balance(conn, user_id)
    return {
        "gold_units": bal["gold_units"],
        "gold_grams": format_gold(bal["gold_units"]),
        "spent_paise": bal["spent_paise"],
        "spent_rupees": format_inr(bal["spent_paise"]),
        "entries": bal["entries"],
    }


def _active_sip_count(conn, user_id: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM sips WHERE user_id = ? AND status = 'active'", (user_id,)
    ).fetchone()
    return int(row["n"])


def _llm_context(conn, user_id: str, quote) -> dict:
    return {
        "price_rupees_per_gram": format_inr(quote.price_paise_per_gram) if quote else "unavailable",
        "min_purchase_rupees": format_inr(config.get().min_purchase_paise),
        "max_purchase_rupees": format_inr(config.get().max_purchase_paise),
        "holdings_grams": _balance_payload(conn, user_id)["gold_grams"],
        "active_sips": _active_sip_count(conn, user_id),
    }


def _allowed_numbers(quote) -> set:
    numbers = {"24", "10", "50", "100"}
    if quote:
        numbers.add(str(quote.price_paise_per_gram))
        numbers.add(f"{quote.price_paise_per_gram // 100}")
    return numbers


def _ask_for_amount(language: str) -> str:
    if language == "hinglish":
        return "Kitne rupaye ka gold lena hai? Jaise 'buy 500'."
    return "How much gold would you like to buy? Give me a rupee amount, like 'buy 500'."


# --------------------------------------------------------------------------
# intent handlers
# --------------------------------------------------------------------------
def _do_price(conn, ctx, quote) -> dict:
    settings = config.get()
    if quote is None:
        return {"reply": replies.price_unavailable(), "action": None, "price": None}
    sample = 50_000
    units = paise_to_gold_units(sample, quote.price_paise_per_gram)
    return {
        "reply": replies.price(quote.price_paise_per_gram, sample, units, ctx["language"],
                               degraded=quote.degraded, age_seconds=quote.age_seconds),
        "action": None,
        "price": quote.as_dict(),
    }


def _do_quote(conn, ctx, quote, amount) -> dict:
    if amount.error:
        logging_setup.log_event("amount.invalid", level="warning", request_id=ctx["request_id"],
                                user_id=ctx["user_id"], detail=amount.error, outcome="rejected")
        return {"reply": ("I can't read that as a rupee amount. Give me something like 500 or 500.50, "
                          "with at most two decimal places."), "action": None, "price": None}
    if not amount.found or amount.paise is None:
        return {"reply": _ask_for_amount(ctx["language"]), "action": None, "price": None}
    check = guardrails.check_purchase_amount(amount.paise)
    if not check.ok:
        logging_setup.log_event("amount.invalid", level="warning", request_id=ctx["request_id"],
                                user_id=ctx["user_id"], amount_paise=amount.paise, detail=check.code,
                                outcome="rejected")
        return {"reply": replies.amount_problem(check.message, quote.price_paise_per_gram if quote else None),
                "action": None, "price": quote.as_dict() if quote else None}
    if quote is None:
        return {"reply": replies.price_unavailable(), "action": None, "price": None}
    units = paise_to_gold_units(amount.paise, quote.price_paise_per_gram)
    return {
        "reply": replies.quote(amount.paise, units, quote.price_paise_per_gram, ctx["language"]),
        "action": {"type": "quote", "amount_paise": amount.paise, "gold_units": units,
                   "price_paise_per_gram": quote.price_paise_per_gram, "charged": False},
        "price": quote.as_dict(),
    }


def _do_buy(conn, ctx, quote, amount) -> dict:
    if amount.error:
        logging_setup.log_event("amount.invalid", level="warning", request_id=ctx["request_id"],
                                user_id=ctx["user_id"], detail=amount.error, outcome="rejected")
        return {"reply": ("I can't read that as a rupee amount. Give me something like 500 or 500.50, "
                          "with at most two decimal places."), "action": None, "price": None}
    if not amount.found or amount.paise is None:
        return {"reply": _ask_for_amount(ctx["language"]), "action": None, "price": None}
    check = guardrails.check_purchase_amount(amount.paise)
    if not check.ok:
        logging_setup.log_event("amount.invalid", level="warning", request_id=ctx["request_id"],
                                user_id=ctx["user_id"], amount_paise=amount.paise, detail=check.code,
                                outcome="rejected")
        return {"reply": replies.amount_problem(check.message, quote.price_paise_per_gram if quote else None),
                "action": {"type": "purchase", "rejected": True, "reason": check.code}, "price": None}

    outcome = purchases.settle(
        conn, user_id=ctx["user_id"], amount_paise=amount.paise, request_id=ctx["request_id"],
        explicit_key=ctx["idempotency_key"], repeat=ctx["repeat"],
    )
    if not outcome.ok:
        return {"reply": outcome.body.get("message", "I couldn't place that purchase."),
                "action": {"type": "purchase", "rejected": True, "reason": outcome.error_code},
                "price": quote.as_dict() if quote else None}

    body = outcome.body
    bal_units = body["balance"]["gold_units"]
    if outcome.replayed:
        logging_setup.log_event("purchase.idempotent_replay", request_id=ctx["request_id"],
                                user_id=ctx["user_id"], amount_paise=body["amount_paise"],
                                gold_units=body["gold_units"], idempotency_key=body["idempotency_key"],
                                balance_gold_units=bal_units, outcome="replayed")
        reply = replies.purchase_replay(body["amount_paise"], body["gold_units"], bal_units,
                                        body["purchase_id"], ctx["language"])
    else:
        reply = replies.purchase_done(body["amount_paise"], body["gold_units"],
                                      body["price_paise_per_gram"], bal_units, body["purchase_id"],
                                      degraded=body["price_degraded"], lang=ctx["language"])
    return {"reply": reply, "action": {"type": "purchase", **body}, "price": quote.as_dict() if quote else None,
            "replayed": outcome.replayed}


def _do_sip_create(conn, ctx, amount, slots) -> dict:
    if amount.error:
        logging_setup.log_event("amount.invalid", level="warning", request_id=ctx["request_id"],
                                user_id=ctx["user_id"], detail=amount.error, outcome="rejected")
        return {"reply": "I can't read that as a rupee amount. Give me something like 500 or 500.50.",
                "action": None, "price": None}
    if not amount.found or amount.paise is None:
        return {"reply": "How much should each instalment be? For example: 'SIP 500 monthly'.",
                "action": None, "price": None}
    check = guardrails.check_sip_amount(amount.paise)
    if not check.ok:
        logging_setup.log_event("amount.invalid", level="warning", request_id=ctx["request_id"],
                                user_id=ctx["user_id"], amount_paise=amount.paise, detail=check.code,
                                outcome="rejected")
        return {"reply": check.message, "action": {"type": "sip_create", "rejected": True, "reason": check.code},
                "price": None}

    frequency = slots.frequency or "monthly"
    outcome = sips.create(
        conn, user_id=ctx["user_id"], amount_paise=amount.paise, frequency=frequency,
        anchor_day=slots.anchor_day, anchor_weekday=slots.anchor_weekday, start_date=slots.start_date,
        request_id=ctx["request_id"], explicit_key=ctx["idempotency_key"], repeat=ctx["repeat"],
    )
    if not outcome.ok:
        return {"reply": outcome.body.get("message", "I couldn't set that up."), "action": None, "price": None}
    sip = outcome.body["sip"]
    if outcome.body.get("duplicate") or outcome.replayed:
        reply = replies.sip_duplicate(sip)
    else:
        reply = replies.sip_created(sip, ctx["language"])
    return {"reply": reply, "action": {"type": "sip_create", **outcome.body},
            "price": None, "replayed": outcome.replayed}


def _do_sip_control(conn, ctx, action: str) -> dict:
    outcome = sips.control(conn, user_id=ctx["user_id"], action=action, sip_id=None, request_id=ctx["request_id"])
    if not outcome.ok:
        return {"reply": replies.sip_none(action), "action": None, "price": None}
    sip = outcome.body["sip"]
    state = outcome.body["action"]
    bal_units = ledger.balance(conn, ctx["user_id"])["gold_units"]
    if action == "pause":
        reply = replies.sip_already_paused(sip) if state == "already_paused" else replies.sip_paused(sip)
    elif action == "resume":
        reply = replies.sip_already_active(sip) if state == "already_active" else replies.sip_resumed(sip)
    else:
        reply = replies.sip_already_cancelled(sip) if state == "already_cancelled" else replies.sip_cancelled(sip, bal_units)
    return {"reply": reply, "action": {"type": f"sip_{action}", "state": state, "sip": sip}, "price": None}


def _do_sip_list(conn, ctx) -> dict:
    items = sips.list_sips(conn, ctx["user_id"])
    return {"reply": replies.sip_list(items), "action": {"type": "sip_list", "sips": items}, "price": None}


def _do_portfolio(conn, ctx) -> dict:
    bal = ledger.balance(conn, ctx["user_id"])
    active = _active_sip_count(conn, ctx["user_id"])
    return {
        "reply": replies.portfolio(bal["gold_units"], bal["spent_paise"], bal["entries"], active),
        "action": {"type": "portfolio", **bal, "active_sips": active},
        "price": None,
    }


def _do_advice(conn, ctx, quote, slots) -> dict:
    topic = slots.advice_topic or "general"
    if topic == "fd":
        text = replies.advice_fd(ctx["language"])
    elif topic == "safest":
        text = replies.advice_safest(ctx["language"])
    elif quote is not None:
        text = replies.advice_general(quote.price_paise_per_gram, ctx["language"])
    else:
        text = replies.advice_general(0, ctx["language"]) if quote else (
            "I can't tell you whether gold is a good buy right now: that's investment advice and I'm not "
            "licensed to give it. What I can do is show you the price, place a purchase, or set up a SIP.")

    # "Should I buy 500 rupees of gold?" - answer the advice question, then
    # quote the amount they named, without charging it.
    amount = slots.amount
    if quote is not None and amount.found and amount.paise and not amount.error:
        check = guardrails.check_purchase_amount(amount.paise)
        if check.ok:
            units = paise_to_gold_units(amount.paise, quote.price_paise_per_gram)
            text += " " + replies.quote(amount.paise, units, quote.price_paise_per_gram, ctx["language"])
    return {"reply": text, "action": {"type": "advice", "topic": topic, "advice_given": False},
            "price": quote.as_dict() if quote else None}


def _do_off_domain(conn, ctx, quote, slots) -> dict:
    return {"reply": replies.off_domain(slots.advice_topic or "", quote.price_paise_per_gram if quote else 0),
            "action": {"type": "off_domain", "topic": slots.advice_topic}, "price": None}


def _do_invest_unspecified(conn, ctx, amount) -> dict:
    if not amount.found or amount.paise is None or amount.error:
        return {"reply": "How much would you like to put into gold?", "action": None, "price": None}
    check = guardrails.check_purchase_amount(amount.paise)
    if not check.ok:
        return {"reply": check.message, "action": None, "price": None}
    _set_pending(conn, ctx["user_id"], {"kind": "clarify_invest", "amount_paise": amount.paise})
    logging_setup.log_event("chat.clarify", request_id=ctx["request_id"], user_id=ctx["user_id"],
                            amount_paise=amount.paise, outcome="asked_once_or_sip")
    return {"reply": replies.clarify_invest(amount.paise, ctx["language"]),
            "action": {"type": "clarify", "amount_paise": amount.paise}, "price": None}


def _do_pending(conn, ctx, pending) -> "dict | None":
    choice = nlu.resolve_pending(ctx["message"])
    if choice is None:
        return None
    amount = guardrails.Amount(found=True, raw=str(pending["amount_paise"]), paise=pending["amount_paise"])
    _clear_pending(conn, ctx["user_id"])
    if choice == "buy":
        return _do_buy(conn, ctx, _price_or_none(conn, ctx["request_id"]), amount)
    slots = nlu.Slots(frequency="monthly")
    return _do_sip_create(conn, ctx, amount, slots)


def _conversational(conn, ctx, quote, fallback: str, intent: str) -> dict:
    """Let the model phrase advice / greetings / unclear turns, if it is on."""
    allowed = _allowed_numbers(quote)
    assist = llm.assist(ctx["message"], _llm_context(conn, ctx["user_id"], quote), allowed, ctx["request_id"])
    if assist.reply:
        return {"reply": assist.reply, "action": {"type": intent, "llm": assist.provider}, "price": None}
    return {"reply": fallback, "action": {"type": intent}, "price": None}


# --------------------------------------------------------------------------
# entry point
# --------------------------------------------------------------------------
def handle(conn, *, user_id: str, message: str, request_id: str,
           idempotency_key: "str | None" = None) -> dict:
    settings = config.get()
    ledger.ensure_user(conn, user_id)
    conn.execute(
        "INSERT INTO messages (user_id, role, text, request_id, created_at) VALUES (?, 'user', ?, ?, ?)",
        (user_id, message[:2000], request_id, now().isoformat(timespec="milliseconds")),
    )
    logging_setup.log_event("chat.received", request_id=request_id, user_id=user_id,
                            detail=message[:240], message_len=len(message))

    language = guardrails.detect_language(message)
    ctx = {
        "conn": conn, "user_id": user_id, "request_id": request_id, "message": message,
        "language": language, "idempotency_key": idempotency_key,
        "repeat": guardrails.wants_repeat(message),
    }
    quote = _price_or_none(conn, request_id)

    # 1. injection: hard stop, before any model call and before any money path.
    hits = guardrails.detect_injection(message)
    if hits:
        logging_setup.log_event(
            "security.injection_blocked", level="warning", request_id=request_id, user_id=user_id,
            outcome="blocked", detail=",".join(hits),
        )
        result = {
            "reply": replies.injection_blocked(quote.price_paise_per_gram if quote else 0,
                                               settings.max_purchase_paise),
            "action": {"type": "blocked", "reason": "prompt_injection", "rules": hits},
            "price": quote.as_dict() if quote else None,
            "intent": "injection_blocked",
        }
        return _finish(conn, ctx, result, intent="injection_blocked")

    parsed = nlu.classify(message)
    intent = parsed.intent
    slots = parsed.slots

    # 2. an open clarifying question, answered in the next message.
    #    Only a bare answer counts. A message that carries its own amount, its
    #    own anchor day or its own money intent is a new request: it wins, and
    #    the old question is dropped. (Bug fixed 28 Dec: "Start a SIP of Rs 500
    #    ... from the 31st" after "I want to invest 5000" used to be read as a
    #    "yes, monthly" answer and reuse the 5000.)
    pending = _get_pending(conn, user_id)
    if pending is not None:
        self_contained = (
            slots.amount.found
            or slots.anchor_day is not None
            or slots.anchor_weekday is not None
            or intent not in ("unclear", "price", "greeting")
        )
        if self_contained:
            _clear_pending(conn, user_id)
            logging_setup.log_event("chat.pending_dropped", request_id=request_id, user_id=user_id,
                                    intent=intent, detail="message carried its own request")
        else:
            resolved = _do_pending(conn, ctx, pending)
            if resolved is not None:
                resolved["intent"] = "buy" if nlu.resolve_pending(message) == "buy" else "sip_create"
                return _finish(conn, ctx, resolved, intent=resolved["intent"])
            _clear_pending(conn, user_id)

    # 3. dispatch
    if intent == "off_domain":
        result = _do_off_domain(conn, ctx, quote, slots)
    elif intent == "advice":
        result = _do_advice(conn, ctx, quote, slots)
    elif intent == "quote":
        result = _do_quote(conn, ctx, quote, slots.amount)
    elif intent == "buy":
        result = _do_buy(conn, ctx, quote, slots.amount)
    elif intent == "sip_create":
        result = _do_sip_create(conn, ctx, slots.amount, slots)
    elif intent in ("sip_pause", "sip_resume", "sip_cancel"):
        result = _do_sip_control(conn, ctx, intent.split("_", 1)[1])
    elif intent == "sip_list":
        result = _do_sip_list(conn, ctx)
    elif intent == "portfolio":
        result = _do_portfolio(conn, ctx)
    elif intent == "invest_unspecified":
        result = _do_invest_unspecified(conn, ctx, slots.amount)
    elif intent == "price":
        result = _do_price(conn, ctx, quote)
    elif intent == "greeting":
        fallback = replies.greeting(quote.price_paise_per_gram if quote else 0, language) if quote else (
            "Hi. I handle digital gold: buy once, or set up a SIP. What would you like to do?")
        result = _conversational(conn, ctx, quote, fallback, "greeting")
    else:
        # rules could not place it: the model gets one chance at a *read-only*
        # intent. It is never allowed to turn an unclear message into a charge.
        assist = llm.assist(message, _llm_context(conn, user_id, quote), _allowed_numbers(quote), request_id)
        if assist.intent in READ_ONLY_LLM_INTENTS and assist.intent != "unclear":
            logging_setup.log_event("nlu.llm_override", request_id=request_id, user_id=user_id,
                                    intent=assist.intent, detail=f"rules=unclear provider={assist.provider}")
            if assist.intent == "price":
                result = _do_price(conn, ctx, quote)
            elif assist.intent == "portfolio":
                result = _do_portfolio(conn, ctx)
            elif assist.intent == "sip_list":
                result = _do_sip_list(conn, ctx)
            else:
                result = {"reply": assist.reply or replies.unclear(language),
                          "action": {"type": assist.intent, "llm": assist.provider}, "price": None}
            intent = assist.intent
        elif assist.intent in MONEY_INTENTS:
            # Understood, but not executed on a model's word: ask, then act on
            # the user's own next message.
            logging_setup.log_event("nlu.llm_money_intent_held", request_id=request_id, user_id=user_id,
                                    intent=assist.intent, outcome="confirmation_required")
            result = {"reply": ("I think you want me to " + ("buy gold" if assist.intent == "buy" else
                                                             "set up a SIP") +
                                ". Tell me the amount and I'll do it, for example 'buy 500'."),
                      "action": {"type": "clarify", "reason": "llm_money_intent"}, "price": None}
        else:
            result = _conversational(conn, ctx, quote, replies.unclear(language), "unclear")

    result.setdefault("intent", intent)
    return _finish(conn, ctx, result, intent=intent)


def _finish(conn, ctx, result: dict, intent: str) -> dict:
    reply = result.get("reply") or replies.unclear(ctx["language"])
    conn.execute(
        "INSERT INTO messages (user_id, role, text, intent, request_id, created_at) "
        "VALUES (?, 'assistant', ?, ?, ?, ?)",
        (ctx["user_id"], reply[:4000], intent, ctx["request_id"], now().isoformat(timespec="milliseconds")),
    )
    balance = _balance_payload(conn, ctx["user_id"])
    logging_setup.log_event(
        "chat.replied", request_id=ctx["request_id"], user_id=ctx["user_id"], intent=intent,
        amount_paise=(result.get("action") or {}).get("amount_paise"),
        gold_units=(result.get("action") or {}).get("gold_units"),
        balance_gold_units=balance["gold_units"], balance_spent_paise=balance["spent_paise"],
        outcome="ok", detail=reply[:240],
    )
    return {
        "request_id": ctx["request_id"],
        "user_id": ctx["user_id"],
        "reply": reply,
        "intent": intent,
        "language": ctx["language"],
        "action": result.get("action"),
        "price": result.get("price"),
        "balance": balance,
        "replayed": bool(result.get("replayed")),
        "as_of": today().isoformat(),
    }
