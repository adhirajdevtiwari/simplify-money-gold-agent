"""The ledger: the single source of truth for a user's gold and spending.

Everything else (purchases, SIPs, instalments) is a pointer into this table.
A user's balance is `SUM(gold_units)` and `SUM(amount_paise)` - never a stored
counter that can drift.
"""
from __future__ import annotations

from .timeutil import now


def ensure_user(conn, user_id: str) -> None:
    conn.execute(
        "INSERT INTO users (user_id, created_at) VALUES (?, ?) ON CONFLICT(user_id) DO NOTHING",
        (user_id, now().isoformat(timespec="milliseconds")),
    )


def balance(conn, user_id: str) -> dict:
    row = conn.execute(
        """SELECT COALESCE(SUM(gold_units), 0) AS gold_units,
                  COALESCE(SUM(amount_paise), 0) AS spent_paise,
                  COUNT(*) AS entries
           FROM ledger WHERE user_id = ?""",
        (user_id,),
    ).fetchone()
    return {"gold_units": int(row["gold_units"]), "spent_paise": int(row["spent_paise"]),
            "entries": int(row["entries"])}


def spent_on(conn, user_id: str, day_iso: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(SUM(amount_paise), 0) AS spent FROM ledger WHERE user_id = ? AND substr(created_at, 1, 10) = ?",
        (user_id, day_iso),
    ).fetchone()
    return int(row["spent"])


def record(conn, *, user_id: str, entry_type: str, amount_paise: int, gold_units: int,
           price_paise_per_gram: int, price_source: str, price_degraded: bool,
           ref_type: str, ref_id: str, idempotency_key: str, request_id: str,
           meta: "dict | None" = None) -> int:
    """Insert one ledger line. Caller owns the transaction."""
    import json

    cursor = conn.execute(
        """INSERT INTO ledger (user_id, created_at, entry_type, amount_paise, gold_units,
                               price_paise_per_gram, price_source, price_degraded,
                               ref_type, ref_id, idempotency_key, request_id, meta_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (user_id, now().isoformat(timespec="milliseconds"), entry_type, amount_paise, gold_units,
         price_paise_per_gram, price_source, 1 if price_degraded else 0,
         ref_type, ref_id, idempotency_key, request_id,
         json.dumps(meta, ensure_ascii=False) if meta else None),
    )
    return int(cursor.lastrowid)


def entries(conn, user_id: str, limit: int = 50) -> list[dict]:
    rows = conn.execute(
        """SELECT id, created_at, entry_type, amount_paise, gold_units, price_paise_per_gram,
                  price_source, price_degraded, ref_type, ref_id, idempotency_key
           FROM ledger WHERE user_id = ? ORDER BY id DESC LIMIT ?""",
        (user_id, limit),
    ).fetchall()
    return [
        {
            "ledger_id": int(r["id"]),
            "created_at": r["created_at"],
            "entry_type": r["entry_type"],
            "amount_paise": int(r["amount_paise"]),
            "gold_units": int(r["gold_units"]),
            "price_paise_per_gram": int(r["price_paise_per_gram"]),
            "price_source": r["price_source"],
            "price_degraded": bool(r["price_degraded"]),
            "ref_type": r["ref_type"],
            "ref_id": r["ref_id"],
            "idempotency_key": r["idempotency_key"],
        }
        for r in rows
    ]
