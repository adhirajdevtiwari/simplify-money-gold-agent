# What is unfinished, and how I'd finish it

Running out of time on something is fine. Pretending it works is not. In rough
order of how much it would matter in production.

## 1. There is no authentication

`user_id` is a string in the request body. Anyone who can reach the API can act
as anyone. Everything else here assumes identity is solved upstream.

**How I'd finish it:** issue a signed session token from the app's login, derive
`user_id` from the token server-side, drop the field from every request body, and
add a per-user rate limit while I'm there.

## 2. No real money moves

The ledger records a purchase; no payment instrument is charged, and there is no
refund, reversal or settlement path. This is deliberate for a take-home, but it
means the ledger is a book of intent, not a book of record.

**How I'd finish it:** an order state machine (`created -> payment_pending ->
paid -> gold_credited -> failed`), a PSP webhook as the only thing that can move
an order to `paid`, reconciliation against the PSP's settlement file, and a
refund path that writes a negative ledger entry rather than editing history.

## 3. No sell or withdraw

Gold can be bought, never sold. Kuber.AI's real flow has both, with a spread
between the buy and sell price that I have not modelled at all.

**How I'd finish it:** a sell price alongside the buy price, a spread and a
making-charge field on the quote, sell entries in the same ledger (negative
`gold_units`), and a withdrawal flow with bank details that is a different
product surface entirely.

## 4. One price source, and it is a stub

`/dev/price` stands in for a vendor. There is one source, no cross-check, no
median across sources, and no sanity band on the number it returns.

**How I'd finish it:** two or three real sources, a median with a maximum
deviation rule, a rejection band (a 30% jump in a minute is a bad feed, not a
market), and the same degraded/staleness logic per source.

## 5. SQLite, one process

WAL mode and `BEGIN IMMEDIATE` are correct here, but SQLite is a single writer
and the app is a single process. The idempotency guarantee leans on the database
unique index, which is the right place for it, but it does not survive moving to
a database without that constraint enforced the same way.

**How I'd finish it:** Postgres, the same unique index, `SELECT ... FOR UPDATE` on
the user row for the daily-cap check, and a proper migration tool.

## 6. The SIP runner is a thread

It ticks every 30 seconds inside the web process. If the process is down over a
due date, the instalment is caught up on the next tick, in order, which is the
behaviour I want - but there is no leader election, no distributed lock, and no
dead-letter queue. Two replicas would both run it.

**How I'd finish it:** a durable job queue (or a cron worker with a
`FOR UPDATE SKIP LOCKED` claim on due SIPs), one worker role, retries with
backoff, and an alert when an instalment has been deferred for more than N ticks.

## 7. Duplicate suppression is a heuristic

Identical amount + identical schedule inside five minutes = duplicate, unless the
user says "again". That is right far more often than it is wrong, but it is a
guess about intent, and the "again" escape hatch is English-ish.

**How I'd finish it:** make the duplicate an explicit confirm step in the UI
("you just bought Rs 500 - buy again?"), keep the key-based path for retries, and
drop the time window once the client always sends a key.

## 8. The LLM is thin

One provider, one prompt, no streaming, no tool calls, no evaluation set. The
reply safety filter is a blocklist of phrases plus a number check; it will not
catch a confident sentence that is subtly wrong.

**How I'd finish it:** a small eval set (the sixteen inputs plus variations), a
scored rubric per intent, a proper output schema, and the model only ever
producing text inside slots the deterministic pipeline has already filled.

## 9. Hinglish is a word list

Detection is a lexicon, and the Hinglish replies are hand-written templates, not
generated. It handles the brief's example and not much more: no Devanagari, no
code-mixed spellings, no regional variation.

**How I'd finish it:** a language-ID model on the message, a translation step for
intent classification only, and human-written reply templates per language rather
than model-generated ones - money messages should be predictable.

## 10. Operational gaps

No metrics or traces beyond the JSON log, no rate limiting, no idempotency-key
expiry or cleanup, no PII redaction (message text goes into the log on purpose,
for traceability - that needs a retention policy), and no alerting on a spike in
`security.injection_blocked` or `price.stale_refused`.

## 11. The bonus items I skipped

Voice input, a second specialist capability with a router, and the
duplicate/double-charge reconciliation exercise. All three are genuinely
optional; I spent the time on the money path instead.

**How I'd approach the reconciliation one:** given a transaction log, group by
`(user, amount, minute)` to find duplicates, compare ledger entries against PSP
settlements to find a double charge, and treat a purchase with no confirming
ledger line as missing - then emit a report of every anomaly with the ids needed
to fix it.
