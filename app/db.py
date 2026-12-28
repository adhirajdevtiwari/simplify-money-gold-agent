"""SQLite storage.

One file, WAL mode, every write inside an explicit transaction. The `ledger`
table is the single source of truth for what a user owns and what they paid;
`purchases`, `sips` and `sip_instalments` are indexes into it, never a second
copy of the money.
"""
from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager

from . import config

_INIT_LOCK = threading.Lock()
_INITIALISED: set[str] = set()

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id     TEXT PRIMARY KEY,
    created_at  TEXT NOT NULL
);

-- Single source of truth. Positive amount_paise/gold_units always mean
-- "money out of the user's wallet, gold into the user's account".
CREATE TABLE IF NOT EXISTS ledger (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id               TEXT NOT NULL,
    created_at            TEXT NOT NULL,
    entry_type            TEXT NOT NULL,          -- purchase | sip_instalment
    amount_paise          INTEGER NOT NULL,
    gold_units            INTEGER NOT NULL,
    price_paise_per_gram  INTEGER NOT NULL,
    price_source          TEXT NOT NULL,
    price_degraded        INTEGER NOT NULL DEFAULT 0,
    ref_type              TEXT NOT NULL,
    ref_id                TEXT NOT NULL,
    idempotency_key       TEXT NOT NULL,
    request_id            TEXT,
    meta_json             TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ledger_idem_uq ON ledger(user_id, idempotency_key);
CREATE UNIQUE INDEX IF NOT EXISTS ledger_ref_uq  ON ledger(ref_type, ref_id);
CREATE INDEX IF NOT EXISTS ledger_user_ts ON ledger(user_id, id);

CREATE TABLE IF NOT EXISTS idempotency (
    key           TEXT PRIMARY KEY,
    user_id       TEXT NOT NULL,
    scope         TEXT NOT NULL,
    request_hash  TEXT NOT NULL,
    status_code   INTEGER NOT NULL,
    response_json TEXT NOT NULL,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS purchases (
    id                    TEXT PRIMARY KEY,
    user_id               TEXT NOT NULL,
    amount_paise          INTEGER NOT NULL,
    gold_units            INTEGER NOT NULL,
    price_paise_per_gram  INTEGER NOT NULL,
    price_source          TEXT NOT NULL,
    price_degraded        INTEGER NOT NULL DEFAULT 0,
    ledger_id             INTEGER NOT NULL,
    idempotency_key       TEXT NOT NULL,
    request_id            TEXT,
    created_at            TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS purchases_user ON purchases(user_id, id);

CREATE TABLE IF NOT EXISTS sips (
    id              TEXT PRIMARY KEY,
    user_id         TEXT NOT NULL,
    amount_paise    INTEGER NOT NULL,
    frequency       TEXT NOT NULL,                -- daily | weekly | monthly
    anchor_day      INTEGER,                      -- monthly: 1..31 (clamped per month)
    anchor_weekday  INTEGER,                      -- weekly: 0=Mon .. 6=Sun
    start_date      TEXT NOT NULL,                -- YYYY-MM-DD (IST)
    next_run_date   TEXT NOT NULL,                -- YYYY-MM-DD (IST)
    status          TEXT NOT NULL,                -- active | paused | cancelled
    fingerprint     TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    paused_at       TEXT,
    cancelled_at    TEXT,
    resumed_at      TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS sips_idem_uq ON sips(user_id, idempotency_key);
CREATE INDEX IF NOT EXISTS sips_user ON sips(user_id, status);

CREATE TABLE IF NOT EXISTS sip_instalments (
    id                    TEXT PRIMARY KEY,
    sip_id                TEXT NOT NULL,
    user_id               TEXT NOT NULL,
    scheduled_for         TEXT NOT NULL,          -- YYYY-MM-DD (IST)
    status                TEXT NOT NULL,          -- settled | skipped
    amount_paise          INTEGER,
    gold_units            INTEGER,
    price_paise_per_gram  INTEGER,
    ledger_id             INTEGER,
    idempotency_key       TEXT NOT NULL,
    request_id            TEXT,
    note                  TEXT,
    created_at            TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS instalment_slot_uq ON sip_instalments(sip_id, scheduled_for);
CREATE UNIQUE INDEX IF NOT EXISTS instalment_idem_uq ON sip_instalments(idempotency_key);

CREATE TABLE IF NOT EXISTS price_cache (
    id                    INTEGER PRIMARY KEY CHECK (id = 1),
    price_paise_per_gram  INTEGER NOT NULL,
    source                TEXT NOT NULL,
    fetched_at            TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chat_state (
    user_id       TEXT PRIMARY KEY,
    pending_json  TEXT,
    updated_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     TEXT NOT NULL,
    role        TEXT NOT NULL,                    -- user | assistant
    text        TEXT NOT NULL,
    intent      TEXT,
    request_id  TEXT,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_user ON messages(user_id, id);
"""


def connect(path: "str | None" = None) -> sqlite3.Connection:
    db_path = path or config.get().db_path
    parent = os.path.dirname(os.path.abspath(db_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=10.0, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(path: "str | None" = None) -> None:
    db_path = path or config.get().db_path
    with _INIT_LOCK:
        conn = connect(db_path)
        try:
            conn.executescript(SCHEMA)
        finally:
            conn.close()
        _INITIALISED.add(db_path)


def ensure_ready(path: "str | None" = None) -> None:
    db_path = path or config.get().db_path
    if db_path not in _INITIALISED:
        init_db(db_path)


@contextmanager
def tx(conn: sqlite3.Connection):
    """Explicit write transaction. BEGIN IMMEDIATE takes the write lock up
    front, so two concurrent purchases cannot interleave their reads."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except Exception:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def one(conn: sqlite3.Connection, sql: str, params: tuple = ()):
    return conn.execute(sql, params).fetchone()


def all_rows(conn: sqlite3.Connection, sql: str, params: tuple = ()):
    return conn.execute(sql, params).fetchall()


def reset_for_tests() -> None:
    _INITIALISED.clear()
