"""Money and gold arithmetic: exact, integer, one rounding point."""
from __future__ import annotations

from decimal import Decimal
from fractions import Fraction

import pytest

from app.money import (
    GOLD_UNITS_PER_GRAM,
    MoneyError,
    format_gold,
    format_inr,
    gold_units_str,
    paise_to_gold_units,
    parse_rupees_to_paise,
    rupees_str,
)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("500", 50000),
        ("500.00", 50000),
        ("500.5", 50050),
        ("333.33", 33333),
        ("0.5", 50),
        ("0.05", 5),
        ("1,000.50", 100050),
        ("₹500", 50000),
        ("Rs 500", 50000),
        ("Rs. 500.25", 50025),
        ("-5000", -500000),
        (500, 50000),
        (Decimal("333.33"), 33333),
    ],
)
def test_parse_rupees_is_exact(raw, expected):
    assert parse_rupees_to_paise(raw) == expected


@pytest.mark.parametrize("raw", ["333.333", "0.001", "1e11", "1E5", "abc", "", "5.5.5", "--5"])
def test_parse_rupees_rejects_what_it_cannot_represent(raw):
    with pytest.raises(MoneyError):
        parse_rupees_to_paise(raw)


def test_parse_rupees_is_not_float_maths():
    # float("333.33") * 100 == 33332.999999999996 -> int() would give 33332.
    assert parse_rupees_to_paise("333.33") == 33333
    assert parse_rupees_to_paise("0.07") == 7
    assert parse_rupees_to_paise("1.15") == 115


def test_formatting():
    assert format_inr(33333) == "₹333.33"
    assert format_inr(50000) == "₹500.00"
    assert format_inr(5) == "₹0.05"
    assert format_inr(-500000) == "-₹5,000.00"
    assert format_inr(118500000) == "₹11,85,000.00"  # Indian grouping
    assert rupees_str(100000000) == "10,00,000.00"
    assert format_gold(422) == "0.0422 g"
    assert format_gold(8) == "0.0008 g"
    assert format_gold(10000) == "1.0000 g"
    assert gold_units_str(1) == "0.0001"


def test_half_up_at_the_exact_boundary():
    # 1010 paise at 200000 paise/gram is exactly 50.5 units.
    assert paise_to_gold_units(1010, 200_000) == 51
    # Truncation would give 50; Python's round() (half-even) would also give 50.
    assert paise_to_gold_units(1010, 200_000) != 50


def test_conversion_matches_an_exact_rational_reference():
    import random

    rng = random.Random(20261228)
    for _ in range(500):
        amount = rng.randint(1, 10**8)
        price = rng.randint(100_000, 2_000_000)
        exact = Fraction(amount * GOLD_UNITS_PER_GRAM, price)
        reference = (2 * exact.numerator + exact.denominator) // (2 * exact.denominator)
        assert paise_to_gold_units(amount, price) == reference


def test_conversion_never_drifts_by_more_than_one_unit():
    price = 1_185_000
    for amount in (1000, 10_000, 33_333, 50_000, 70_000, 99_999, 1_000_000, 10_000_000):
        units = paise_to_gold_units(amount, price)
        value_paise = Fraction(units * price, GOLD_UNITS_PER_GRAM)
        assert abs(value_paise - amount) <= Fraction(price, GOLD_UNITS_PER_GRAM) / 2


def test_conversion_rejects_nonsense():
    with pytest.raises(MoneyError):
        paise_to_gold_units(0, 1_185_000)
    with pytest.raises(MoneyError):
        paise_to_gold_units(-500, 1_185_000)
    with pytest.raises(MoneyError):
        paise_to_gold_units(500, 0)
