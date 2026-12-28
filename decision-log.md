# Decision log

## 1. Money is integers, not decimals or floats

What I picked: rupee amounts are integer paise, and gold is integer units of
1/10,000 of a gram. Both live in `app/money.py`, and every column that holds
money is an INTEGER in `app/db.py`.

What I rejected: rupees as a float, Decimal in the database, or gold as a float
gram.

Why: a float cannot hold 0.1 exactly and the error adds up across a ledger.
Decimal in SQLite comes back as text, so I would have to be careful at every
read. Integers are exact, they sort correctly, and summing them cannot drift.
The cost is that every amount has to be converted at the edge, which is why
parsing goes through `parse_rupees_to_paise` and never through `float()`.

## 2. One function converts paise to gold, and it rounds once

What I picked: `paise_to_gold_units` in `app/money.py` is the only place that
turns money into gold. It does integer arithmetic and rounds half up:
`(2 * amount_paise * 10000 + price) // (2 * price)`.

What I rejected: rounding in the service, rounding in SQL, or rounding twice
(money to grams, then grams to four decimals).

Why: two rounding steps can round in different directions, and the answer then
depends on the order. One step is testable. The test at the exact half unit
boundary fails if anyone truncates or uses Python's `round()`, which rounds half
to even and gives a different answer there.

The policy also matters: half up can give the user up to half a unit more gold
than the money strictly buys. At Rs 11,850 a gram that is under 60 paise. I would
rather absorb that than short the user on every purchase.

## 3. Idempotency keys, with a 300 second replay window

What I picked: every write goes through `app/idem.py`. A caller can send an
`Idempotency-Key` header. If they do not (a chat message usually does not), I
hash the money fields and reuse the same key when that exact request was seen
for the same user in the last 300 seconds. The write is one transaction with a
unique index on `ledger(user_id, idempotency_key)`.

What I rejected: trusting the client to retry safely, or checking "did this user
just buy this amount" with a SELECT and no constraint behind it.

Why: a SELECT then INSERT has a gap where two requests both pass the check. The
unique index closes it, and `test_concurrent_double_submit_charges_once` runs six
threads against one key to prove it. The window has a cost: a real second Rs 500
purchase inside five minutes is treated as a duplicate unless the user says
"again". A double charge is the worse failure, so I took the other one.

## 4. The ledger is the only place a balance comes from

What I picked: `app/ledger.py`. One row per settled event with `amount_paise`,
`gold_units`, the price used, and the idempotency key. The balance is
`SUM(gold_units)` and `SUM(amount_paise)`, computed when someone asks.

What I rejected: a balance column on the user row, updated on each purchase.

Why: a stored balance is a second copy of the truth. If a write half fails, or
someone edits a row, the balance and the history disagree and there is no way to
say which is right. Summing is cheap at this size, and it makes the invariant
checkable: `tools/trace.py` rebuilds the same totals from the log file and
compares them with the last logged balance.

## 5. Hard rules decide money and safety, not the model

What I picked: `app/guardrails.py`. Amount parsing, limits, injection detection
and off domain routing are plain regex and integer checks. The model in
`app/llm.py` is only asked when the rules return "unclear", and it can only pick
a read only intent or suggest wording.

What I rejected: letting the LLM classify everything and validating afterwards.

Why: the injection input in the brief has to fail the same way every time,
including when the model is down or there is no API key. Rules first means the
block happens before any network call. The model can still phrase an answer, but
the number in a receipt comes from the ledger row, so a bad generation cannot
change what was charged.

## 6. When the price feed dies, serve the cache and refuse to trade on it once it is old

What I picked: `app/price.py`. Live fetch with a 60 second cache. If the fetch
fails, the last price is served with `degraded: true` and its real age. A
purchase may only settle on a price younger than 900 seconds. SIP instalments in
that window are deferred, not skipped: no charge, the due date stays, the next
tick retries.

What I rejected: falling back to a hardcoded price, or failing every request the
moment the vendor is down.

Why: a hardcoded fallback is a wrong price that looks real. Failing everything
would take the app down for a 30 second blip. The middle path keeps quotes and
chat working, tells the user the feed is down, and refuses only the thing that
cannot be undone, which is a charge at a stale price.

## 7. The clarify question must not eat the next message

What I picked: in `app/chat.py` a pending question is only answered by a bare
reply, meaning no digits and at most six words (`nlu.resolve_pending`). A
message that carries its own amount, anchor day or money intent clears the
pending question and is parsed on its own.

What I rejected: my first version, which checked the pending question before
anything else and matched "every month" as a yes to "one time or SIP?".

Why: I hit this while recording. "I want to invest 5000" followed by "Start a
SIP of Rs 500 in gold every month from the 31st" created a Rs 5,000 SIP on the
28th, because the stored amount won and the 31st was ignored. The fix is a rule
about which message owns the turn, and there is now a test for that exact
sequence.

## 8. SQLite instead of Postgres

What I picked: one SQLite file, WAL mode, `BEGIN IMMEDIATE` for writes, in
`app/db.py`.

What I rejected: Postgres in docker compose, or an in memory store.

Why: the reviewer has to run this with one command and no services. SQLite gives
me real transactions and real unique constraints with no container to start. The
cost is one writer at a time and no row locks. The daily cap check reads a sum
and then writes inside the same transaction, which is correct for one process
and would not be enough for several. With more time this moves to Postgres and
`SELECT ... FOR UPDATE` on the user row.

## 9. No auth, and I am calling that a gap

What I picked: `user_id` comes in the request body. Anyone who can reach the API
can act as any user.

What I rejected: a half built auth layer, or a shared secret in a header.

Why: identity belongs upstream of this service, and a fake login would have
looked more finished than it is. I put it at the top of `unfinished.md` instead
of hiding it. The fix is a signed session token, `user_id` read from the token
rather than the body, and a rate limit per user.

## 10. SIP instalments run from a tick, and time can be moved by hand

What I picked: `run_due(as_of)` in `app/sips.py`. A background thread in
`app/main.py` calls it every 30 seconds, and
`POST /v1/internal/run-due-sips?as_of=` lets a reviewer do the same for any
date. Each instalment is keyed by SIP and due date, with a unique index behind
it.

What I rejected: creating instalments when the user reads their portfolio, or a
real cron plus a queue.

Why: a read should never move money, so settling lazily on a GET was out. A real
queue means infrastructure the reviewer has to run. The tick plus the endpoint
gives the same behaviour and makes the three instalment demo deterministic
instead of a three day wait. Two replicas would both run the tick, which is
another reason this is written as a single process design.
