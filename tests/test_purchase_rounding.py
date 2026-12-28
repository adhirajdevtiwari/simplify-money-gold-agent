"""Rounding regression tests.

These are the tests that must fail if someone changes the purchase calculation:
a truncating division, a float round-trip, or a second rounding step all break
them.
"""
from __future__ import annotations

from fractions import Fraction

from app.money import GOLD_UNITS_PER_GRAM

PRICE = 1_185_000  # Rs 11,850.00 per gram, the default static price


def _ledger(client, user="rounding"):
    return client.get(f"/v1/users/{user}/ledger").json()


def test_purchase_rounds_half_up_not_down(client):
    # 70000 * 10000 / 1185000 = 590.717... -> 591 units.
    # A truncating implementation returns 590, which is the bug this catches.
    resp = client.post("/v1/purchases", json={"user_id": "rounding", "amount_paise": 70000})
    assert resp.status_code == 200, resp.text
    purchase = resp.json()["purchase"]
    assert purchase["gold_units"] == 591
    assert purchase["gold_units"] != 590
    assert purchase["gold_grams"] == "0.0591 g"


def test_ledger_row_matches_the_response_to_the_unit(client):
    resp = client.post("/v1/purchases", json={"user_id": "rounding", "amount_paise": 70000})
    purchase = resp.json()["purchase"]
    entry = _ledger(client)["entries"][0]
    assert entry["ledger_id"] == purchase["ledger_id"]
    assert entry["gold_units"] == purchase["gold_units"] == 591
    assert entry["amount_paise"] == 70000
    assert entry["price_paise_per_gram"] == PRICE


def test_exact_half_boundary_through_the_api(make_client_fixture):
    # Rs 2000.00/g, Rs 10.10 in: exactly 50.5 units -> 51, never 50.
    with make_client_fixture(PRICE_STATIC_PAISE_PER_GRAM="200000") as client:
        resp = client.post("/v1/purchases", json={"user_id": "edge", "amount_paise": 1010})
        assert resp.status_code == 200, resp.text
        assert resp.json()["purchase"]["gold_units"] == 51


def test_gold_value_never_drifts_from_the_amount_paid(client):
    for i, amount in enumerate((1000, 33333, 50000, 70000, 99999, 1_000_000)):
        resp = client.post("/v1/purchases", json={"user_id": f"drift{i}", "amount_paise": amount})
        assert resp.status_code == 200, resp.text
        units = resp.json()["purchase"]["gold_units"]
        value_paise = Fraction(units * PRICE, GOLD_UNITS_PER_GRAM)
        assert abs(value_paise - amount) <= Fraction(PRICE, GOLD_UNITS_PER_GRAM) / 2


def test_rupee_amount_with_paise_survives_the_round_trip(client):
    resp = client.post("/v1/purchases", json={"user_id": "paise", "amount_rupees": "333.33"})
    assert resp.status_code == 200, resp.text
    purchase = resp.json()["purchase"]
    assert purchase["amount_paise"] == 33333
    assert purchase["gold_units"] == 281  # 33333*10000/1185000 = 281.29 -> 281
    assert purchase["balance"]["spent_paise"] == 33333


def test_three_purchases_sum_exactly(client):
    # Distinct Idempotency-Keys: three real charges (identical ones would dedupe,
    # which is covered in test_idempotency.py).
    total_units = 0
    for i in range(3):
        resp = client.post("/v1/purchases", json={"user_id": "sum", "amount_paise": 33333},
                           headers={"Idempotency-Key": f"sum-{i}"})
        assert resp.status_code == 200, resp.text
        total_units += resp.json()["purchase"]["gold_units"]
    portfolio = client.get("/v1/users/sum/portfolio").json()
    assert portfolio["gold_units"] == total_units
    assert portfolio["spent_paise"] == 99999
