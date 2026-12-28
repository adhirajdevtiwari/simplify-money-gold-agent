# Five-minute walkthrough script

Record in this order; it follows the assignment's list (boot, a question
answered, a purchase, a SIP created, three instalments, tracing a user through
the logs, tests passing). Have two terminals open: one for commands, one for
`tail -f logs/app.jsonl`.

**0:00 - boot.**
```bash
docker compose up --build
curl -s localhost:8000/health | jq
```
Say: FastAPI, SQLite, no key needed, price comes from a stub vendor at
`/dev/price` so it runs offline.

**0:30 - a question answered.**
```bash
curl -s -X POST localhost:8000/v1/chat -H 'Content-Type: application/json' \
  -d '{"user_id":"demo","message":"Is gold a good investment right now?"}' | jq -r .reply
```
Say: it refuses to advise, and offers the price, a purchase or a SIP instead.
Then show one that is understood but not executed:
`"I want to invest 5000"` -> asks one-time or SIP.

**1:15 - a purchase.**
```bash
curl -s -X POST localhost:8000/v1/chat -H 'Content-Type: application/json' \
  -d '{"user_id":"demo","message":"buy 500"}' | jq '{reply, action}'
```
Say: 50,000 paise in, 422 units of gold out (0.0422 g), one ledger row.
Send it again and point at the replay: one charge, not two.

**2:00 - a SIP.**
```bash
curl -s -X POST localhost:8000/v1/chat -H 'Content-Type: application/json' \
  -d '{"user_id":"demo","message":"Start a SIP of Rs 500 in gold every month from the 31st"}' | jq -r .reply
```
Say: the 31st clamps to the last day of shorter months.

**2:30 - three instalments.**
```bash
curl -s -X POST localhost:8000/v1/chat -H 'Content-Type: application/json' \
  -d '{"user_id":"demo","message":"SIP of Rs 100 daily"}' | jq -r .reply
for d in 0 1 2; do curl -s -X POST "localhost:8000/v1/internal/run-due-sips?as_of=$(date -d "+$d day" +%F)" | jq -c '.instalments'; done
curl -s localhost:8000/v1/users/demo/ledger | jq '.balance'
```
Say: the endpoint is what the background runner calls; here it moves time
forward so you can see instalments settle. Then pause, run again, show nothing
is charged.

**3:30 - the log.**
```bash
python3 tools/trace.py --user demo
```
Say: this reads only the log file, no database, and rebuilds the purchases,
instalments, totals and final balance, then checks the last logged balance
against the sum of the settled entries.

**4:15 - tests.**
```bash
docker compose exec -T api python -m pytest -q
```
Say: 91 tests. Point at `test_purchase_rounding.py` - it fails if the purchase
calculation truncates, or rounds through a float, or rounds twice.

**4:45 - close.** One line on what is unfinished (`unfinished.md`): no auth, no
real PSP, no sell side.
