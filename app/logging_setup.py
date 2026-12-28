"""One structured JSON line per event.

The log is the audit trail, not a debugging aid: a single user's whole journey
must be reconstructable from these lines alone (see tools/trace.py). Every
money-moving line carries user_id, request_id, event, amount_paise, gold_units
and idempotency_key.
"""
from __future__ import annotations

import json
import os
import threading

from . import config
from .timeutil import now_iso

_LOCK = threading.Lock()
_STATE = {"path": None, "stdout": False, "configured": False}

# Stable field order, so a human reading raw lines sees the same shape each time.
_ORDER = (
    "request_id",
    "user_id",
    "intent",
    "amount_paise",
    "gold_units",
    "price_paise_per_gram",
    "price_source",
    "price_degraded",
    "idempotency_key",
    "entry_type",
    "ref_type",
    "ref_id",
    "sip_id",
    "ledger_id",
    "balance_gold_units",
    "balance_spent_paise",
    "outcome",
    "detail",
)


def configure(path: "str | None" = None, stdout: "bool | None" = None) -> None:
    s = config.get()
    _STATE["path"] = path if path is not None else s.log_path
    _STATE["stdout"] = s.log_stdout if stdout is None else stdout
    _STATE["configured"] = True
    if _STATE["path"]:
        parent = os.path.dirname(os.path.abspath(_STATE["path"]))
        os.makedirs(parent, exist_ok=True)


def reset() -> None:
    _STATE.update({"path": None, "stdout": False, "configured": False})


def log_event(event: str, level: str = "info", **fields) -> dict:
    if not _STATE["configured"]:
        configure()
    record = {"ts": now_iso(), "level": level, "event": event}
    remaining = dict(fields)
    for key in _ORDER:
        if key in remaining:
            value = remaining.pop(key)
            if value is not None:
                record[key] = value
    for key in sorted(remaining):
        if remaining[key] is not None:
            record[key] = remaining[key]
    line = json.dumps(record, ensure_ascii=False, separators=(",", ":"), default=str)
    with _LOCK:
        path = _STATE["path"]
        if path:
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        if _STATE["stdout"]:
            print(line, flush=True)
    return record
