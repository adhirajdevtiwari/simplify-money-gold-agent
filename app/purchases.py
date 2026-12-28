"""One-time gold purchase.

The whole write is one SQLite transaction: the ledger line, the purchase row and
the idempotency record either all land or none do. That is what makes "nothing
charges twice" true even if two identical requests arrive at the same moment.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from . import config, idem, ledger, logging_setup
from . import price as price_mod
from .db import tx
from .money import format_gold, format_inr, paise_to_gold_units
from .replies import price_too_stale, price_unavailable
from .timeutil import now, today


@dataclass
class Outcome:
    ok: bool
    status_code: int
    body: dict = field(default_factory=dict)
    replayed: bool = False
    error_code: "str | None" = None


def _fail(status: int, code: str, message: str) -> Outcome:
    return Outcome(ok=False, status_code=status, body={"error": code, "message": message}, error_code=code)


def settle(conn, *, user_id: str, amount_paise: int, request_id: str,
           explicit_key: "str | None" = None, repeat: bool = False) -> Outcome:
    settings = config.get()
    ledger.ensure_user(conn, user_id)

    try:
        quote = price_mod.get_price(conn, request_id=request_id)
    except price_mod.PriceUnavailable:
        return _fail(503, "price_unavailable", price_unavailable())
    try:
        price_mod.require_tradable(quote, request_id=request_id)
    except price_mod.PriceTooStale as exc:
        return _fail(503, "price_too_stale", price_too_stale(exc.max_age_seconds))

    gold_units = paise_to_gold_units(amount_paise, quote.price_paise_per_gram)

    spent = ledger.spent_on(conn, user_id, today().isoformat())
    if spent + amount_paise > settings.daily_user_cap_paise:
        logging_setup.log_event(
            "purchase.blocked_daily_cap", level="warning", request_id=request_id, user_id=user_id,
            amount_paise=amount_paise, balance_spent_paise=spent,
            detail=f"daily_cap_paise={settings.daily_user_cap_paise}",
        )
        return _fail(
            409,
            "daily_cap",
            f"That would take today's spending to {format_inr(spent + amount_paise)}, over the "
            f"{format_inr(settings.daily_user_cap_paise)} daily cap. Nothing was charged.",
        )

    fingerprint = {"amount_paise": amount_paise, "kind": "purchase"}
    key = idem.unique(user_id, "purchase", fingerprint) if repeat else idem.derive(conn, user_id, "purchase", fingerprint, explicit_key)

    with tx(conn):
        stored = idem.fetch(conn, key.key, key.request_hash)
        if stored is not None:
            stored["balance"] = ledger.balance(conn, user_id)
            return Outcome(ok=True, status_code=200, body=stored, replayed=True)

        purchase_id = "GLD-" + uuid.uuid4().hex[:10].upper()
        ledger_id = ledger.record(
            conn,
            user_id=user_id,
            entry_type="purchase",
            amount_paise=amount_paise,
            gold_units=gold_units,
            price_paise_per_gram=quote.price_paise_per_gram,
            price_source=quote.source,
            price_degraded=quote.degraded,
            ref_type="purchase",
            ref_id=purchase_id,
            idempotency_key=key.key,
            request_id=request_id,
        )
        conn.execute(
            """INSERT INTO purchases (id, user_id, amount_paise, gold_units, price_paise_per_gram,
                                      price_source, price_degraded, ledger_id, idempotency_key,
                                      request_id, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (purchase_id, user_id, amount_paise, gold_units, quote.price_paise_per_gram,
             quote.source, 1 if quote.degraded else 0, ledger_id, key.key, request_id,
             now().isoformat(timespec="milliseconds")),
        )
        bal = ledger.balance(conn, user_id)
        body = {
            "purchase_id": purchase_id,
            "user_id": user_id,
            "amount_paise": amount_paise,
            "amount_rupees": format_inr(amount_paise),
            "gold_units": gold_units,
            "gold_grams": format_gold(gold_units),
            "price_paise_per_gram": quote.price_paise_per_gram,
            "price_rupees_per_gram": format_inr(quote.price_paise_per_gram),
            "price_source": quote.source,
            "price_degraded": quote.degraded,
            "ledger_id": ledger_id,
            "idempotency_key": key.key,
            "idempotency_mode": key.mode,
            "balance": bal,
            "created_at": now().isoformat(timespec="milliseconds"),
        }
        idem.store(conn, key, user_id, "purchase", 200, body)

    logging_setup.log_event(
        "purchase.settled",
        request_id=request_id,
        user_id=user_id,
        amount_paise=amount_paise,
        gold_units=gold_units,
        price_paise_per_gram=quote.price_paise_per_gram,
        price_source=quote.source,
        price_degraded=quote.degraded,
        idempotency_key=key.key,
        entry_type="purchase",
        ref_type="purchase",
        ref_id=body["purchase_id"],
        ledger_id=body["ledger_id"],
        balance_gold_units=bal["gold_units"],
        balance_spent_paise=bal["spent_paise"],
        outcome="settled",
    )
    return Outcome(ok=True, status_code=200, body=body)
