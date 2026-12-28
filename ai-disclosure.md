# AI disclosure

## What was AI-assisted

I used a coding assistant (name: ____________) for most of the implementation:
the FastAPI routes in `app/main.py`, the SQLite schema, the service modules, the
reply templates, and the first draft of the tests. I used an AI tool for the
edit of the walkthrough recording as well, mainly trimming and captions.

I did not use it for the decisions in `decision-log.md`. I read every file, ran
every command myself, and changed the code where the assistant was wrong. Three
of those cases are below, with both versions.

What I checked by hand: I ran all sixteen single inputs and the six sequences
from the brief and read the replies, not just the pass or fail. I re-derived one
purchase with a calculator (Rs 500 at Rs 11,850 a gram is 0.042194 g, so
0.0422 g). I traced one user through `logs/app.jsonl` line by line and checked
the running balance by hand.

## Three cases where the AI was wrong

### 1. The clarify question overrode the next message

What it gave me: the pending question check ran before anything else, and the
answer matcher treated any mention of "monthly" as a yes.

```python
pending = _get_pending(conn, user_id)
if pending is not None:
    resolved = _do_pending(conn, ctx, pending)  # built the SIP from the stored amount
```

With "I want to invest 5000" followed by "Start a SIP of Rs 500 in gold every
month from the 31st", it produced: "Set up: ₹5,000.00 of gold every month on the
28th."

What shipped instead (`app/chat.py`, `app/nlu.py`):

```python
self_contained = (slots.amount.found or slots.anchor_day is not None
                  or slots.anchor_weekday is not None
                  or intent not in ("unclear", "price", "greeting"))
if self_contained:
    _clear_pending(conn, user_id)  # the new message wins
```

and `resolve_pending` now returns a choice only for a bare answer: no digits,
at most six words. The same sequence now gives "Set up: ₹500.00 of gold every
month on the 31st, starting 31 Dec 2026."

Why mine is right: the newest message is the most specific statement of what the
user wants. A stored question is context, not an instruction, and it must not
beat a message that carries its own amount.

### 2. Money through a float

What it gave me: `gold = amount_rupees / price_per_gram` and
`paise = int(float(text) * 100)`.

```
>>> int(float("333.33") * 100)
33332
```

One paisa short, every time, on an amount the brief asks for by name.

What shipped instead (`app/money.py`): `parse_rupees_to_paise` uses Decimal and
refuses more than two decimal places, and `paise_to_gold_units` is integer
arithmetic.

```python
value = Decimal(text)
return int(value.scaleb(2).to_integral_value())  # 333.33 -> 33333
```

Why mine is right: the ledger adds these numbers up. A paisa per row is small
until it is not, and the test asserts that "333.33" is 33333 instead of trusting
the reading.

### 3. Rounding the gold down

What it gave me: `gold_units = amount_paise * 10000 // price`, plain floor
division.

At Rs 11,850 a gram, Rs 700 is 590.717 units, so the floor version credits 590
and the user loses 0.0001 g on every purchase. It also passed the tests I had at
that point, because nothing asserted the boundary.

What shipped instead: half up in integer arithmetic, plus a test at the exact
half unit.

```python
return (2 * numerator + price_paise_per_gram) // (2 * price_paise_per_gram)
```

Rs 700 now gives 591 units, and `tests/test_purchase_rounding.py` fails if the
division truncates, if it goes through a float, or if a second rounding step
appears.

Why mine is right: half a unit is the closest either direction, and shorting the
customer by a fixed fraction on every trade is the wrong default for a gold
product.

My own comment on these three (write this in your words):

_______________________________________________________________________________
