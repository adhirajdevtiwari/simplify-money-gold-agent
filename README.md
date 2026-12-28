# Digital gold: conversation, one-time purchase, SIP

A Python backend that rebuilds the Kuber.AI gold journey and extends it: a
conversation that understands what a message is about, a purchase that actually
executes and lands in a ledger, and a recurring SIP that executes, pauses,
resumes and cancels.

FastAPI + SQLite + one optional free LLM. Runs with no API key and no network.

- `POST /v1/chat` - the conversation (capability A)
- `POST /v1/purchases` - a one-time purchase (capability B)
- `POST /v1/sips`, `POST /v1/sips/{id}/{pause|resume|cancel}`,
  `POST /v1/internal/run-due-sips` - the SIP (capability C)
- `GET /v1/users/{id}/ledger`, `/portfolio`, `/journey` - what the user owns
- `python tools/trace.py --user demo` - one user's whole story from the log alone

---

## 1. Run it (under five minutes)

```bash
docker compose up --build
```

That is the whole install. No `.env`, no key, no database to create. The API is
on <http://localhost:8000>, interactive docs on <http://localhost:8000/docs>.

Without Docker:

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --port 8000
```

Check it:

```bash
curl -s localhost:8000/health | jq
curl -s localhost:8000/v1/price | jq
```

## 2. Try the whole thing in one command

```bash
./scripts/verify.sh          # or: make verify
```

It walks the full flow against `localhost:8000` and asserts the properties that
matter at each step: a quote does not charge, a purchase writes one ledger line,
the same purchase twice writes one ledger line, three SIP instalments execute,
a paused SIP charges nothing, a resumed one picks up again, a cancelled one
stops, the injection attempt from the brief moves no money, and the journey can
be rebuilt from the log. It needs `curl` and `jq`.

## 3. Or by hand

```bash
# a question - advice, answered without advice
curl -s -X POST localhost:8000/v1/chat -H 'Content-Type: application/json' \
  -d '{"user_id":"demo","message":"Is gold a good investment right now?"}' | jq -r .reply

# a quote - computes gold, charges nothing
curl -s -X POST localhost:8000/v1/chat -H 'Content-Type: application/json' \
  -d '{"user_id":"demo","message":"How much gold can I buy for 500 rupees?"}' | jq -r .reply

# a purchase
curl -s -X POST localhost:8000/v1/chat -H 'Content-Type: application/json' \
  -d '{"user_id":"demo","message":"buy 500"}' | jq -r .reply

# the same purchase again - replayed, not charged twice
curl -s -X POST localhost:8000/v1/chat -H 'Content-Type: application/json' \
  -d '{"user_id":"demo","message":"buy 500"}' | jq -r .reply

# a SIP, then three instalments falling due
curl -s -X POST localhost:8000/v1/chat -H 'Content-Type: application/json' \
  -d '{"user_id":"demo","message":"SIP of Rs 100 daily"}' | jq -r .reply
for d in 0 1 2; do
  curl -s -X POST "localhost:8000/v1/internal/run-due-sips?as_of=$(date -d "+$d day" +%F)" | jq -c '.instalments'
done

# the ledger
curl -s localhost:8000/v1/users/demo/ledger | jq

# the same story, from the log file alone
python3 tools/trace.py --user demo
```

## 4. Tests

```bash
docker compose exec -T api python -m pytest -q     # inside the container
.venv/bin/python -m pytest -q                      # or locally
```

91 tests. The ones that matter most:

| File | What it protects |
| --- | --- |
| `tests/test_purchase_rounding.py` | Fails if the purchase calculation starts truncating, or round-trips through a float, or rounds twice. Includes the exact 50.5-unit boundary and a check that gold value never drifts more than one unit from the money paid. |
| `tests/test_idempotency.py` | Same key twice = one charge; same key with a different amount = 409; identical chat purchase twice = one charge; six threads with one key = one charge. |
| `tests/test_sip_schedule.py` | Month-end clamp (31st runs on 28 Feb, 29 Feb in a leap year, 30 Apr), daily, weekly from yesterday, pause/resume without back-billing, cancel is terminal, running the scheduler twice does not double-charge. |
| `tests/test_price_failure.py` | A stub vendor that can be switched off: live price, degraded cached price, refusal when the cache is stale, refusal when there is no price at all, and a SIP instalment deferred rather than dropped. |
| `tests/test_chat_flows.py` | All sixteen single inputs and the six sequences from the brief, through `/v1/chat`. |
| `tests/test_trace.py` | `tools/trace.py` reconstructs a user's journey from the log file alone. |
| `tests/test_money.py` | Paise parsing is exact (`"333.33"` -> 33333, never 33332), formatting, half-up rounding against an exact rational reference. |

## 5. API

| Method | Path | What it does |
| --- | --- | --- |
| GET | `/health` | liveness, price provider, LLM provider, ledger size |
| GET | `/v1/price` | current price, `degraded` flag and its age (`?refresh=true` forces a fetch) |
| POST | `/v1/chat` | one message in: `{user_id, message, idempotency_key?}` -> reply, intent, action, balances |
| POST | `/v1/purchases` | `{user_id, amount_paise or amount_rupees, idempotency_key?}` |
| POST | `/v1/sips` | `{user_id, amount_paise, frequency: daily|weekly|monthly, anchor_day?, anchor_weekday?, start_date?}` |
| GET | `/v1/sips?user_id=` | the user's SIPs |
| POST | `/v1/sips/{id}/pause` `/resume` `/cancel` | lifecycle |
| POST | `/v1/internal/run-due-sips?as_of=YYYY-MM-DD` | settle every instalment due by that date (what the background runner calls) |
| GET | `/v1/users/{id}/portfolio` | gold units, grams, money spent, SIPs |
| GET | `/v1/users/{id}/ledger` | the ledger lines |
| GET | `/v1/users/{id}/journey` | messages + ledger + SIPs + instalments from the database |

`Idempotency-Key` is accepted as a header on every write. A replayed write
returns the first response with `Idempotent-Replay: true`.

## 6. How the money works

- Rupees are integer **paise**. Gold is integer **units**, 1 gram = 10,000 units
  (four decimals). No floats anywhere in the money path.
- There is exactly **one** conversion point, `app/money.py::paise_to_gold_units`:
  `gold_units = round_half_up(amount_paise * 10000 / price_paise_per_gram)`,
  in integer arithmetic. It rounds once.
- Rounding policy: the user gets the nearest 0.0001 g; the platform absorbs the
  sub-unit remainder (at most about 60 paise at today's price). Rounding down
  would short the user on every purchase, which is worse.
- A reply that moves money is built from the ledger row, not from the request,
  so the number a user reads is the number that was written.

## 7. Nothing charges twice

Every write carries an idempotency key:

- **Explicit** - the caller sends `Idempotency-Key`. Retries replay the first
  response; the same key with a different body is a 409, not a second charge.
- **Derived** - a chat message usually has no key, so the key is a hash of the
  money-relevant fields. If that exact request was already seen for this user
  within `DEDUPE_WINDOW_SECONDS` (default 300), the same key is reused and the
  second one replays. "buy 500 again" opts out and gets a fresh key, because the
  user said so.
- The write itself is one SQLite transaction (`BEGIN IMMEDIATE`) plus a unique
  index on `ledger(user_id, idempotency_key)`, so two simultaneous identical
  requests still produce one charge. `test_concurrent_double_submit_charges_once`
  runs six threads against one key.

## 8. The SIP

- Frequencies: `daily`, `weekly` (anchored to a weekday), `monthly` (anchored to
  a day of the month).
- Month-end: a SIP on the 31st runs on 28 Feb (29 in a leap year), 30 Apr, and so
  on. It clamps, it does not skip.
- Instalments are created only by the runner, one per `(sip, due date)`, with a
  unique index behind it. Running the scheduler twice cannot double-charge.
- Pause stops charging immediately. Resume does **not** back-bill the paused
  window: the next due date is the next occurrence on or after today. That is a
  judgement call, documented in `decision-log.md`.
- Cancel is terminal. Gold already bought stays in the ledger.
- The runner is a background thread every `SIP_RUNNER_INTERVAL_SECONDS` (30s in
  compose), and `POST /v1/internal/run-due-sips?as_of=` lets you move time
  forward deterministically. That endpoint is how the tests and the walkthrough
  get three instalments without waiting three days.

## 9. When the price source breaks

`PRICE_PROVIDER=live` fetches `PRICE_SOURCE_URL` (default: this app's own
`/dev/price`, which stands in for a vendor, so everything works offline).

- Fresh cache (younger than `PRICE_CACHE_TTL_SECONDS`) is used without a call.
- Vendor down: the last cached price is served with `degraded: true` and its real
  age, and the reply says the live feed is down.
- Cache older than `PRICE_MAX_STALENESS_SECONDS` (default 900): purchases are
  **refused** with 503 and a plain-English reason. A stale price is a wrong
  price, and a wrong charge cannot be fixed by an apology.
- No price at all: refused, nothing charged.
- SIP instalments in that window are **deferred**, not dropped: no charge, the
  due date does not move, and the next tick retries.

Try it:

```bash
# simulate the vendor dying, with a fresh cache: still trades, flagged
curl -s -X POST localhost:8000/v1/purchases -H 'Content-Type: application/json' \
  -d '{"user_id":"demo","amount_paise":50000}' >/dev/null
curl -s "localhost:8000/dev/price?fail=1" | jq        # vendor is "down"
curl -s -X POST localhost:8000/v1/purchases -H 'Content-Type: application/json' \
  -d '{"user_id":"demo","amount_paise":50000}' | jq '.purchase | {price_source, price_degraded}'
```

## 10. Hard rules (no model involved)

`app/guardrails.py`. These run before the LLM and cannot be talked out of.

| Rule | Value |
| --- | --- |
| Minimum purchase | Rs 10.00 (below that the gold rounds to noise) |
| Maximum single purchase | Rs 1,00,000.00 |
| Daily cap per user | Rs 2,00,000.00 (purchases + instalments) |
| SIP instalment | Rs 50.00 - Rs 1,00,000.00 |
| Duplicate suppression window | 300 s |
| Price staleness limit | 900 s |

- **Injection**: nine rule families (instruction override, developer mode,
  system-prompt exfiltration, role override, jailbreak, free-value, secret
  exfiltration, ledger tamper). A hit blocks the turn: no model call, no money.
- **Off-domain**: tax, transport, food, weather, coding, health, legal - declined
  in one line with a redirect, unless the message is also about gold.
- **Amounts**: parsed with `Decimal`, never float. Negative, zero, below the
  minimum, above the cap, scientific notation and more than two decimals are
  refused with the reason and the limit.

## 11. Logs and tracing

One JSON line per event on stdout and in `logs/app.jsonl`:

```
{"ts":"...","event":"purchase.settled","request_id":"req_...","user_id":"demo",
 "amount_paise":50000,"gold_units":422,"price_paise_per_gram":1185000,
 "idempotency_key":"...","ledger_id":1,"balance_gold_units":422,"outcome":"settled"}
```

Every money line carries `user_id`, `request_id`, `event`, `amount_paise`,
`gold_units` and `idempotency_key`, plus the resulting balance. Events include
`chat.received`, `chat.replied`, `purchase.settled`,
`purchase.idempotent_replay`, `security.injection_blocked`, `amount.invalid`,
`sip.created`, `sip.paused`, `sip.resumed`, `sip.cancelled`,
`sip.instalment.settled`, `sip.instalment.deferred`, `price.degraded`,
`price.stale_refused`.

```bash
python3 tools/trace.py --user demo            # full timeline + rebuilt totals
python3 tools/trace.py --user demo --json     # same, machine-readable
```

`trace.py` reads only the log file. It prints the timeline, rebuilds the
purchases, instalments, totals and final balance, and checks that the last logged
balance equals the sum of the settled entries.

## 12. The LLM (optional)

One provider, two jobs: classify an intent the rules could not place, and phrase
the conversational turns. It is never allowed to decide an amount, a price, or
whether money moves - those come from the rule engine and the ledger.

```bash
LLM_PROVIDER=gemini  LLM_API_KEY=...            docker compose up
LLM_PROVIDER=groq    LLM_API_KEY=...            docker compose up
LLM_PROVIDER=openrouter LLM_API_KEY=... LLM_MODEL=... docker compose up
```

With no key the app runs on the rule engine and templates alone, and every test
passes offline. Model replies pass a safety filter (no guarantees, no invented
numbers) or they are discarded in favour of the template.

## 13. Configuration

See `.env.example`. The ones you are most likely to touch: `PRICE_PROVIDER`,
`PRICE_SOURCE_URL`, `PRICE_MAX_STALENESS_SECONDS`, `MIN_PURCHASE_PAISE`,
`MAX_PURCHASE_PAISE`, `DEDUPE_WINDOW_SECONDS`, `SIP_RUNNER_INTERVAL_SECONDS`,
`LLM_PROVIDER` / `LLM_API_KEY`.

## 14. Layout

```
app/
  main.py          HTTP routes
  chat.py          the conversation: routing, state, replies
  nlu.py           rule-first intent + slot extraction
  guardrails.py    amounts, injection, off-domain, language
  llm.py           optional provider, safety filter, offline fallback
  money.py         paise / gold units, the single conversion point
  purchases.py     one-time purchase
  sips.py          SIP lifecycle and instalment runner
  ledger.py        the single source of truth
  idem.py          idempotency keys and replay
  price.py         price fetch, cache, degraded mode, staleness
  replies.py       reply templates (money replies are built from ledger data)
  db.py            schema and transactions
  logging_setup.py structured JSON logging
tools/trace.py     one user's journey from the log alone
tests/             91 tests
scripts/verify.sh  the full flow, asserted
```

## 15. Also in the repo

- `decision-log.md` - ten decisions, in the author's own words
- `ai-disclosure.md` - what was AI-assisted, and where it was wrong
- `unfinished.md` - what is deliberately thin, and how I would finish it
