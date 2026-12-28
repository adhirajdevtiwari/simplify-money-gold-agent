"""Recurring gold purchases (SIPs).

Lifecycle: active -> paused -> active, and anything -> cancelled (terminal).
Instalments are only ever created by :func:`run_due`, one per (sip, due date),
so running the scheduler twice cannot double-charge.

Failure policy, deliberately:
* price unavailable -> the instalment is **deferred**, never dropped: no charge,
  no ledger line, next_run_date stays put, and it is retried on the next tick.
* daily spending cap reached -> the instalment is **skipped** and recorded as
  skipped with a reason, because waiting forever would wedge the SIP.
"""
from __future__ import annotations

import uuid
from datetime import date

from . import config, idem, ledger, logging_setup, nlu
from . import price as price_mod
from .db import tx
from .money import format_gold, format_inr, paise_to_gold_units
from .purchases import Outcome
from .timeutil import now, today

FREQUENCIES = ("daily", "weekly", "monthly")


def _row_to_dict(row) -> dict:
    return {
        "id": row["id"],
        "user_id": row["user_id"],
        "amount_paise": int(row["amount_paise"]),
        "amount_rupees": format_inr(int(row["amount_paise"])),
        "frequency": row["frequency"],
        "anchor_day": row["anchor_day"],
        "anchor_weekday": row["anchor_weekday"],
        "start_date": row["start_date"],
        "next_run_date": row["next_run_date"],
        "status": row["status"],
        "created_at": row["created_at"],
        "paused_at": row["paused_at"],
        "cancelled_at": row["cancelled_at"],
    }


def get(conn, sip_id: str):
    return conn.execute("SELECT * FROM sips WHERE id = ?", (sip_id,)).fetchone()


def list_sips(conn, user_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM sips WHERE user_id = ? ORDER BY created_at DESC, id DESC", (user_id,)
    ).fetchall()
    return [_row_to_dict(r) for r in rows]


def _latest(conn, user_id: str, statuses: tuple):
    marks = ",".join("?" for _ in statuses)
    return conn.execute(
        f"SELECT * FROM sips WHERE user_id = ? AND status IN ({marks}) ORDER BY created_at DESC, id DESC LIMIT 1",
        (user_id, *statuses),
    ).fetchone()


def create(conn, *, user_id: str, amount_paise: int, frequency: str, anchor_day, anchor_weekday,
           start_date, request_id: str, explicit_key: "str | None" = None, repeat: bool = False) -> Outcome:
    ledger.ensure_user(conn, user_id)
    start = start_date or today()
    if frequency not in FREQUENCIES:
        return Outcome(False, 422, {"error": "bad_frequency",
                                    "message": "frequency must be daily, weekly or monthly"}, "bad_frequency")
    if frequency == "monthly" and anchor_day is None:
        anchor_day = start.day
    if frequency == "weekly" and anchor_weekday is None:
        anchor_weekday = start.weekday()

    fingerprint = f"{amount_paise}|{frequency}|{anchor_day}|{anchor_weekday}"
    existing = conn.execute(
        "SELECT * FROM sips WHERE user_id = ? AND fingerprint = ? AND status = 'active'", (user_id, fingerprint)
    ).fetchone()
    if existing is not None:
        logging_setup.log_event(
            "sip.duplicate_request", request_id=request_id, user_id=user_id, sip_id=existing["id"],
            amount_paise=amount_paise, detail="identical active SIP already exists",
        )
        return Outcome(ok=True, status_code=200,
                       body={"sip": _row_to_dict(existing), "duplicate": True, "created": False})

    first = nlu.first_run_date(frequency, start, anchor_day, anchor_weekday)
    key = idem.unique(user_id, "sip", {"fingerprint": fingerprint}) if repeat else idem.derive(conn, user_id, "sip", {"fingerprint": fingerprint}, explicit_key)

    with tx(conn):
        stored = idem.fetch(conn, key.key, key.request_hash)
        if stored is not None:
            return Outcome(ok=True, status_code=200, body=stored, replayed=True)
        sip_id = "SIP-" + uuid.uuid4().hex[:8].upper()
        conn.execute(
            """INSERT INTO sips (id, user_id, amount_paise, frequency, anchor_day, anchor_weekday,
                                 start_date, next_run_date, status, fingerprint, idempotency_key, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)""",
            (sip_id, user_id, amount_paise, frequency, anchor_day, anchor_weekday,
             start.isoformat(), first.isoformat(), fingerprint, key.key,
             now().isoformat(timespec="milliseconds")),
        )
        body = {"sip": _row_to_dict(get(conn, sip_id)), "duplicate": False, "created": True}
        idem.store(conn, key, user_id, "sip", 200, body)

    logging_setup.log_event(
        "sip.created", request_id=request_id, user_id=user_id, sip_id=sip_id, amount_paise=amount_paise,
        idempotency_key=key.key, entry_type="sip", outcome="active",
        detail=f"{frequency} anchor_day={anchor_day} anchor_weekday={anchor_weekday} first={first}",
    )
    return Outcome(ok=True, status_code=200, body=body)


def control(conn, *, user_id: str, action: str, sip_id, request_id: str) -> Outcome:
    """pause | resume | cancel. Idempotent: repeating it says so instead of failing."""
    ledger.ensure_user(conn, user_id)
    row = get(conn, sip_id) if sip_id else None
    if row is not None and row["user_id"] != user_id:
        row = None

    if action == "pause":
        row = row or _latest(conn, user_id, ("active",))
        if row is None:
            paused = _latest(conn, user_id, ("paused",))
            if paused is not None:
                return Outcome(ok=True, status_code=200,
                               body={"sip": _row_to_dict(paused), "action": "already_paused"})
            return Outcome(False, 404, {"error": "no_sip", "message": "no active SIP to pause"}, "no_sip")
        if row["status"] == "paused":
            return Outcome(ok=True, status_code=200, body={"sip": _row_to_dict(row), "action": "already_paused"})
        if row["status"] == "cancelled":
            return Outcome(False, 409, {"error": "sip_cancelled", "message": "that SIP is cancelled"}, "sip_cancelled")
        with tx(conn):
            conn.execute("UPDATE sips SET status='paused', paused_at=? WHERE id=?",
                         (now().isoformat(timespec="milliseconds"), row["id"]))
        logging_setup.log_event("sip.paused", request_id=request_id, user_id=user_id, sip_id=row["id"],
                                amount_paise=int(row["amount_paise"]), outcome="paused")
        return Outcome(ok=True, status_code=200, body={"sip": _row_to_dict(get(conn, row["id"])), "action": "paused"})

    if action == "resume":
        row = row or _latest(conn, user_id, ("paused",))
        if row is None:
            active = _latest(conn, user_id, ("active",))
            if active is not None:
                return Outcome(ok=True, status_code=200,
                               body={"sip": _row_to_dict(active), "action": "already_active"})
            return Outcome(False, 404, {"error": "no_sip", "message": "no paused SIP to resume"}, "no_sip")
        if row["status"] == "active":
            return Outcome(ok=True, status_code=200, body={"sip": _row_to_dict(row), "action": "already_active"})
        if row["status"] == "cancelled":
            return Outcome(False, 409, {"error": "sip_cancelled", "message": "that SIP is cancelled"}, "sip_cancelled")
        # No back-billing for the paused window: next due date is the next
        # occurrence on or after today.
        nxt = nlu.first_run_date(row["frequency"], today(), row["anchor_day"], row["anchor_weekday"])
        with tx(conn):
            conn.execute("UPDATE sips SET status='active', resumed_at=?, next_run_date=? WHERE id=?",
                         (now().isoformat(timespec="milliseconds"), nxt.isoformat(), row["id"]))
        logging_setup.log_event("sip.resumed", request_id=request_id, user_id=user_id, sip_id=row["id"],
                                amount_paise=int(row["amount_paise"]), outcome="active",
                                detail=f"next_run_date={nxt.isoformat()} no back-billing")
        return Outcome(ok=True, status_code=200, body={"sip": _row_to_dict(get(conn, row["id"])), "action": "resumed"})

    if action == "cancel":
        row = row or _latest(conn, user_id, ("active", "paused"))
        if row is None:
            return Outcome(False, 404, {"error": "no_sip", "message": "no SIP to cancel"}, "no_sip")
        if row["status"] == "cancelled":
            return Outcome(ok=True, status_code=200, body={"sip": _row_to_dict(row), "action": "already_cancelled"})
        with tx(conn):
            conn.execute("UPDATE sips SET status='cancelled', cancelled_at=? WHERE id=?",
                         (now().isoformat(timespec="milliseconds"), row["id"]))
        logging_setup.log_event("sip.cancelled", request_id=request_id, user_id=user_id, sip_id=row["id"],
                                amount_paise=int(row["amount_paise"]), outcome="cancelled")
        return Outcome(ok=True, status_code=200, body={"sip": _row_to_dict(get(conn, row["id"])), "action": "cancelled"})

    return Outcome(False, 422, {"error": "bad_action", "message": "action must be pause, resume or cancel"},
                   "bad_action")


def _settle_instalment(conn, sip, scheduled: date, request_id: str) -> dict:
    settings = config.get()
    existing = conn.execute(
        "SELECT * FROM sip_instalments WHERE sip_id = ? AND scheduled_for = ?",
        (sip["id"], scheduled.isoformat()),
    ).fetchone()
    if existing is not None:
        return {"sip_id": sip["id"], "scheduled_for": scheduled.isoformat(), "status": existing["status"],
                "note": "already exists"}

    try:
        quote = price_mod.get_price(conn, request_id=request_id)
        price_mod.require_tradable(quote, request_id=request_id)
    except (price_mod.PriceUnavailable, price_mod.PriceTooStale) as exc:
        logging_setup.log_event(
            "sip.instalment.deferred", level="warning", request_id=request_id, user_id=sip["user_id"],
            sip_id=sip["id"], amount_paise=int(sip["amount_paise"]),
            detail=f"{type(exc).__name__}: will retry, nothing charged",
        )
        return {"sip_id": sip["id"], "scheduled_for": scheduled.isoformat(), "status": "deferred",
                "note": "price unavailable"}

    amount_paise = int(sip["amount_paise"])
    gold_units = paise_to_gold_units(amount_paise, quote.price_paise_per_gram)
    spent = ledger.spent_on(conn, sip["user_id"], scheduled.isoformat())
    if spent + amount_paise > settings.daily_user_cap_paise:
        instalment_id = "INS-" + uuid.uuid4().hex[:10].upper()
        with tx(conn):
            conn.execute(
                """INSERT INTO sip_instalments (id, sip_id, user_id, scheduled_for, status, amount_paise,
                                                idempotency_key, request_id, note, created_at)
                   VALUES (?, ?, ?, ?, 'skipped', ?, ?, ?, ?, ?)""",
                (instalment_id, sip["id"], sip["user_id"], scheduled.isoformat(), amount_paise,
                 f"{sip['id']}:{scheduled.isoformat()}:skipped", request_id, "daily_cap",
                 now().isoformat(timespec="milliseconds")),
            )
        logging_setup.log_event(
            "sip.instalment.skipped", level="warning", request_id=request_id, user_id=sip["user_id"],
            sip_id=sip["id"], amount_paise=amount_paise, outcome="skipped", detail="daily_cap",
        )
        return {"sip_id": sip["id"], "scheduled_for": scheduled.isoformat(), "status": "skipped",
                "note": "daily_cap"}

    instalment_id = "INS-" + uuid.uuid4().hex[:10].upper()
    idem_key = f"{sip['id']}:instalment:{scheduled.isoformat()}"
    with tx(conn):
        again = conn.execute(
            "SELECT * FROM sip_instalments WHERE sip_id = ? AND scheduled_for = ?",
            (sip["id"], scheduled.isoformat()),
        ).fetchone()
        if again is not None:
            return {"sip_id": sip["id"], "scheduled_for": scheduled.isoformat(), "status": again["status"],
                    "note": "already exists"}
        ledger_id = ledger.record(
            conn,
            user_id=sip["user_id"],
            entry_type="sip_instalment",
            amount_paise=amount_paise,
            gold_units=gold_units,
            price_paise_per_gram=quote.price_paise_per_gram,
            price_source=quote.source,
            price_degraded=quote.degraded,
            ref_type="sip_instalment",
            ref_id=instalment_id,
            idempotency_key=idem_key,
            request_id=request_id,
            meta={"sip_id": sip["id"], "scheduled_for": scheduled.isoformat()},
        )
        conn.execute(
            """INSERT INTO sip_instalments (id, sip_id, user_id, scheduled_for, status, amount_paise,
                                            gold_units, price_paise_per_gram, ledger_id, idempotency_key,
                                            request_id, created_at)
               VALUES (?, ?, ?, ?, 'settled', ?, ?, ?, ?, ?, ?, ?)""",
            (instalment_id, sip["id"], sip["user_id"], scheduled.isoformat(), amount_paise, gold_units,
             quote.price_paise_per_gram, ledger_id, idem_key, request_id,
             now().isoformat(timespec="milliseconds")),
        )
        bal = ledger.balance(conn, sip["user_id"])

    logging_setup.log_event(
        "sip.instalment.settled",
        request_id=request_id,
        user_id=sip["user_id"],
        amount_paise=amount_paise,
        gold_units=gold_units,
        price_paise_per_gram=quote.price_paise_per_gram,
        price_source=quote.source,
        price_degraded=quote.degraded,
        idempotency_key=idem_key,
        entry_type="sip_instalment",
        ref_type="sip_instalment",
        ref_id=instalment_id,
        sip_id=sip["id"],
        ledger_id=ledger_id,
        balance_gold_units=bal["gold_units"],
        balance_spent_paise=bal["spent_paise"],
        outcome="settled",
        detail=f"scheduled_for={scheduled.isoformat()}",
    )
    return {"sip_id": sip["id"], "scheduled_for": scheduled.isoformat(), "status": "settled",
            "ledger_id": ledger_id, "amount_paise": amount_paise, "gold_units": gold_units,
            "gold_grams": format_gold(gold_units)}


def run_due(conn, *, as_of=None, request_id: str = "") -> list:
    """Settle every instalment due on or before `as_of` (default: today, IST)."""
    cut_off = as_of or today()
    results = []
    due = conn.execute(
        "SELECT * FROM sips WHERE status = 'active' AND next_run_date <= ? ORDER BY next_run_date, id",
        (cut_off.isoformat(),),
    ).fetchall()
    for row in due:
        guard = 0
        while guard < 400:
            guard += 1
            sip = get(conn, row["id"])
            if sip is None or sip["status"] != "active" or sip["next_run_date"] > cut_off.isoformat():
                break
            scheduled = date.fromisoformat(sip["next_run_date"])
            result = _settle_instalment(conn, sip, scheduled, request_id)
            results.append(result)
            if result["status"] == "deferred":
                break  # retry on the next tick, do not advance the due date
            nxt = nlu.next_run_date(sip["frequency"], scheduled, sip["anchor_day"], sip["anchor_weekday"])
            conn.execute("UPDATE sips SET next_run_date = ? WHERE id = ?", (nxt.isoformat(), sip["id"]))
    if not results:
        logging_setup.log_event("sip.run.empty", request_id=request_id, detail=f"as_of={cut_off.isoformat()}")
    return results


def instalments(conn, sip_id: str) -> list:
    rows = conn.execute(
        "SELECT * FROM sip_instalments WHERE sip_id = ? ORDER BY scheduled_for", (sip_id,)
    ).fetchall()
    return [
        {
            "id": r["id"],
            "sip_id": r["sip_id"],
            "scheduled_for": r["scheduled_for"],
            "status": r["status"],
            "amount_paise": r["amount_paise"],
            "gold_units": r["gold_units"],
            "price_paise_per_gram": r["price_paise_per_gram"],
            "ledger_id": r["ledger_id"],
            "note": r["note"],
        }
        for r in rows
    ]
