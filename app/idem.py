"""Idempotency keys.

Two shapes, both landing in the same `idempotency` table:

* **explicit** - the caller sent an `Idempotency-Key`. Retries of that key
  return the first response, byte for byte, and never charge twice.
* **derived** - no key was sent (a chat message usually has none). The key is
  a hash of the money-relevant fields, and if that exact request was already
  seen for this user inside DEDUPE_WINDOW_SECONDS the *same* key is reused, so
  the second one replays instead of charging. An explicit "again" from the user
  opts out and gets a unique key instead.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import timedelta

from . import config
from .timeutil import now


class IdempotencyConflict(RuntimeError):
    """Same key, different payload: refuse rather than guess which one wins."""


@dataclass
class Key:
    key: str
    request_hash: str
    mode: str  # explicit | derived


def derive(conn, user_id: str, scope: str, fingerprint: dict, explicit: "str | None" = None) -> Key:
    digest = hashlib.sha256(json.dumps(fingerprint, sort_keys=True, default=str).encode()).hexdigest()
    if explicit:
        return Key(f"{user_id}:{scope}:k:{explicit}", digest, "explicit")
    window = max(1, config.get().dedupe_window_seconds)
    cutoff = (now() - timedelta(seconds=window)).isoformat(timespec="milliseconds")
    row = conn.execute(
        """SELECT key FROM idempotency
           WHERE user_id = ? AND scope = ? AND request_hash = ? AND created_at >= ?
           ORDER BY created_at DESC LIMIT 1""",
        (user_id, scope, digest, cutoff),
    ).fetchone()
    if row is not None:
        return Key(row["key"], digest, "derived_recent")
    return Key(f"{user_id}:{scope}:auto:{digest[:24]}:{uuid.uuid4().hex[:8]}", digest, "derived")


def unique(user_id: str, scope: str, fingerprint: dict) -> Key:
    """A key that can never collide: used when the user explicitly says 'again'."""
    digest = hashlib.sha256(json.dumps(fingerprint, sort_keys=True, default=str).encode()).hexdigest()
    stamp = f"{now().timestamp():.6f}"
    return Key(f"{user_id}:{scope}:once:{digest[:16]}:{stamp}", digest, "once")


def fetch(conn, key: str, request_hash: str) -> "dict | None":
    row = conn.execute(
        "SELECT request_hash, status_code, response_json FROM idempotency WHERE key = ?", (key,)
    ).fetchone()
    if row is None:
        return None
    if row["request_hash"] != request_hash:
        raise IdempotencyConflict(
            "this Idempotency-Key was already used with a different request body"
        )
    body = json.loads(row["response_json"])
    body["replayed"] = True
    return body


def store(conn, key: Key, user_id: str, scope: str, status_code: int, body: dict) -> None:
    conn.execute(
        """INSERT INTO idempotency (key, user_id, scope, request_hash, status_code, response_json, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (key.key, user_id, scope, key.request_hash, status_code,
         json.dumps(body, ensure_ascii=False), now().isoformat(timespec="milliseconds")),
    )
