"""Money and gold arithmetic.

House rules for the whole codebase:

* Rupee amounts are integer **paise** (1 rupee = 100 paise). Never float, never
  a rounded-to-nearest-rupee integer.
* Gold is integer **units**, 1 gram = 10,000 units (4 decimal places).
* Text is parsed with Decimal, never float: "333.33" must be 33333 paise, and
  float("333.33") * 100 is not that.
* There is exactly ONE place where paise become gold:
  :func:`paise_to_gold_units`. It rounds half-up, once. Nothing else rounds
  gold, and nothing converts back and forth.
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

PAISE_PER_RUPEE = 100
GOLD_UNITS_PER_GRAM = 10_000

_AMOUNT_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
_STRIP = str.maketrans("", "", ",_ ₹")


class MoneyError(ValueError):
    """A value that cannot be represented exactly as paise or gold units."""


def parse_rupees_to_paise(raw: "str | int | Decimal") -> int:
    """Parse a rupee amount into integer paise, exactly.

    Accepts ints (rupees), Decimals, and plain decimal strings such as
    "500", "500.5", "333.33", "-5000". Rejects anything with more than two
    decimal places, scientific notation, or non-numeric junk: an amount the
    ledger cannot represent exactly is an error, never a rounded guess.
    """
    if isinstance(raw, bool):
        raise MoneyError("not an amount")
    if isinstance(raw, int):
        return raw * PAISE_PER_RUPEE
    if isinstance(raw, Decimal):
        text = str(raw)
    else:
        text = str(raw).strip()
        for prefix in ("₹", "Rs.", "Rs", "INR", "inr", "rs"):
            if text.startswith(prefix):
                text = text[len(prefix):]
        text = text.translate(_STRIP).strip()
    if not text:
        raise MoneyError("empty amount")
    if not _AMOUNT_RE.match(text):
        raise MoneyError("not a plain rupee amount")
    try:
        value = Decimal(text)
    except InvalidOperation as exc:  # pragma: no cover - regex already guards
        raise MoneyError("not a plain rupee amount") from exc
    if -value.as_tuple().exponent > 2:
        raise MoneyError("more than 2 decimal places")
    return int(value.scaleb(2).to_integral_value())


def _indian_group(n: int) -> str:
    s = str(n)
    if len(s) <= 3:
        return s
    head, tail = s[:-3], s[-3:]
    parts: list[str] = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return ",".join(parts + [tail])


def rupees_str(paise: int) -> str:
    sign = "-" if paise < 0 else ""
    p = abs(paise)
    return f"{sign}{_indian_group(p // PAISE_PER_RUPEE)}.{p % PAISE_PER_RUPEE:02d}"


def format_inr(paise: int) -> str:
    sign = "-" if paise < 0 else ""
    return f"{sign}₹{rupees_str(abs(paise))}"


def gold_units_str(units: int) -> str:
    sign = "-" if units < 0 else ""
    u = abs(units)
    return f"{sign}{u // GOLD_UNITS_PER_GRAM}.{u % GOLD_UNITS_PER_GRAM:04d}"


def format_gold(units: int) -> str:
    return gold_units_str(units) + " g"


def paise_to_gold_units(amount_paise: int, price_paise_per_gram: int) -> int:
    """THE conversion point: paise -> gold units, integer math, round half-up.

    gold_units = round_half_up(amount_paise * 10_000 / price_paise_per_gram)

    Implemented as (2*num + price) // (2*price) so it is exact integer
    arithmetic with a single rounding step. Rounding down here would short the
    user by up to 0.0001 g on every purchase; rounding twice (e.g. via a float
    gram value) would drift differently on different machines.
    """
    if amount_paise <= 0:
        raise MoneyError("amount must be positive")
    if price_paise_per_gram <= 0:
        raise MoneyError("price must be positive")
    numerator = amount_paise * GOLD_UNITS_PER_GRAM
    return (2 * numerator + price_paise_per_gram) // (2 * price_paise_per_gram)
