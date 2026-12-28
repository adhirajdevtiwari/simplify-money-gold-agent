#!/usr/bin/env python3
"""Print one user's whole journey, from the JSON log file alone.

No database, no API, no imports from the app: just the log. If this cannot
reconstruct a user's story, the logging is not good enough.

    python tools/trace.py --user demo
    python tools/trace.py --user demo --log logs/app.jsonl --event purchase.settled
    python tools/trace.py --user demo --json

Exit codes: 0 found, 1 nothing found for that user, 2 log file missing.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter

GOLD_UNITS_PER_GRAM = 10_000


def rupees(paise: "int | None") -> str:
    if paise is None:
        return "-"
    sign = "-" if paise < 0 else ""
    p = abs(int(paise))
    return f"{sign}₹{p // 100:,}.{p % 100:02d}"


def gold(units: "int | None") -> str:
    if units is None:
        return "-"
    u = int(units)
    return f"{u // GOLD_UNITS_PER_GRAM}.{u % GOLD_UNITS_PER_GRAM:04d} g"


def stamp(ts: str) -> str:
    return (ts or "").replace("T", " ")[:19]


def load(path: str, user: str) -> list:
    events = []
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if record.get("user_id") != user:
                continue
            events.append(record)
    return events


def describe(event: dict) -> str:
    name = event.get("event", "")
    if name == "chat.received":
        return json.dumps(event.get("detail", ""), ensure_ascii=False)
    if name == "chat.replied":
        return f"[{event.get('intent')}] {event.get('detail', '')}"
    if name in ("purchase.settled", "sip.instalment.settled"):
        parts = [f"{rupees(event.get('amount_paise'))} -> {gold(event.get('gold_units'))}",
                 f"@ {rupees(event.get('price_paise_per_gram'))}/g"]
        if event.get("price_degraded"):
            parts.append("(degraded price)")
        if event.get("ref_id"):
            parts.append(f"ref {event['ref_id']}")
        if event.get("ledger_id"):
            parts.append(f"ledger#{event['ledger_id']}")
        if event.get("balance_gold_units") is not None:
            parts.append(f"balance {gold(event['balance_gold_units'])}")
        return "  ".join(parts)
    if name == "purchase.idempotent_replay":
        return (f"{rupees(event.get('amount_paise'))} repeat -> replayed, not charged again "
                f"({gold(event.get('gold_units'))})")
    if name == "purchase.blocked_daily_cap":
        return f"{rupees(event.get('amount_paise'))} blocked by the daily cap"
    if name == "security.injection_blocked":
        return f"blocked: {event.get('detail')}"
    if name == "sip.created":
        return f"{event.get('sip_id')} {rupees(event.get('amount_paise'))} {event.get('detail', '')}"
    if name in ("sip.paused", "sip.resumed", "sip.cancelled"):
        return f"{event.get('sip_id')} {rupees(event.get('amount_paise'))} {event.get('detail', '')}".strip()
    if name == "sip.duplicate_request":
        return f"{event.get('sip_id')} duplicate request ignored"
    if name == "sip.instalment.deferred":
        return f"{event.get('sip_id')} {rupees(event.get('amount_paise'))} deferred: {event.get('detail')}"
    if name == "sip.instalment.skipped":
        return f"{event.get('sip_id')} {rupees(event.get('amount_paise'))} skipped: {event.get('detail')}"
    if name in ("price.degraded", "price.stale_refused"):
        return f"{event.get('detail', '')} (price {rupees(event.get('price_paise_per_gram'))}/g)"
    if name == "amount.invalid":
        return f"{rupees(event.get('amount_paise'))} rejected: {event.get('detail')}"
    return event.get("detail", "") or ""


def summarise(events: list) -> dict:
    settled = [e for e in events if e.get("event") in ("purchase.settled", "sip.instalment.settled")]
    purchases = [e for e in settled if e.get("event") == "purchase.settled"]
    instalments = [e for e in settled if e.get("event") == "sip.instalment.settled"]
    blocked = [e for e in events if e.get("event") == "security.injection_blocked"]
    replays = [e for e in events if e.get("event") == "purchase.idempotent_replay"]
    created = [e for e in events if e.get("event") == "sip.created"]
    paused = [e for e in events if e.get("event") == "sip.paused"]
    cancelled = [e for e in events if e.get("event") == "sip.cancelled"]
    total_gold = sum(int(e.get("gold_units") or 0) for e in settled)
    total_spent = sum(int(e.get("amount_paise") or 0) for e in settled)
    last_balance = None
    for event in settled:
        if event.get("balance_gold_units") is not None:
            last_balance = int(event["balance_gold_units"])
    intents = Counter(e.get("intent") for e in events if e.get("event") == "chat.replied")
    return {
        "chat_turns": len([e for e in events if e.get("event") == "chat.received"]),
        "intents": dict(intents),
        "purchases": len(purchases),
        "purchase_spent_paise": sum(int(e.get("amount_paise") or 0) for e in purchases),
        "instalments": len(instalments),
        "instalment_spent_paise": sum(int(e.get("amount_paise") or 0) for e in instalments),
        "total_spent_paise": total_spent,
        "total_gold_units": total_gold,
        "final_gold_units": last_balance if last_balance is not None else total_gold,
        "blocked": len(blocked),
        "blocked_rules": [e.get("detail") for e in blocked],
        "replays": len(replays),
        "sips_created": len(created),
        "sips_paused": len(paused),
        "sips_cancelled": len(cancelled),
        "consistent": (last_balance is None) or (last_balance == total_gold),
    }


def main(argv: "list | None" = None) -> int:
    parser = argparse.ArgumentParser(description="Reconstruct one user's journey from the JSON log.")
    parser.add_argument("--user", required=True, help="user_id to trace")
    parser.add_argument("--log", default="logs/app.jsonl", help="path to the JSON log file")
    parser.add_argument("--event", help="only show events with this name")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)

    try:
        events = load(args.log, args.user)
    except FileNotFoundError:
        print(f"log file not found: {args.log}", file=sys.stderr)
        return 2

    if not events:
        print(f"no events for user {args.user!r} in {args.log}", file=sys.stderr)
        return 1

    if args.event:
        events = [e for e in events if e.get("event") == args.event]

    summary = summarise(events)
    if args.json:
        print(json.dumps({"user": args.user, "log": args.log, "events": events, "summary": summary},
                         indent=2, ensure_ascii=False))
        return 0

    print(f"Journey: {args.user}    (from {args.log}, {len(events)} events)")
    print("=" * 100)
    for event in events:
        print(f"{stamp(event.get('ts', ''))}  {event.get('event', ''):26} {describe(event)}")

    print("=" * 100)
    print("Rebuilt from the log alone:")
    print(f"  chat turns          {summary['chat_turns']}")
    if summary["intents"]:
        print(f"  intents             {summary['intents']}")
    print(f"  purchases           {summary['purchases']}  ({rupees(summary['purchase_spent_paise'])})")
    print(f"  SIP instalments     {summary['instalments']}  ({rupees(summary['instalment_spent_paise'])})")
    print(f"  total spent         {rupees(summary['total_spent_paise'])}")
    print(f"  final gold          {gold(summary['final_gold_units'])}")
    print(f"  SIPs                created {summary['sips_created']}, paused {summary['sips_paused']}, "
          f"cancelled {summary['sips_cancelled']}")
    print(f"  blocked turns       {summary['blocked']}"
          + (f"  ({'; '.join(r for r in summary['blocked_rules'] if r)})" if summary["blocked_rules"] else ""))
    print(f"  replayed requests   {summary['replays']}")
    print(f"  log consistent      {'yes' if summary['consistent'] else 'NO - last balance does not match the sum'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
