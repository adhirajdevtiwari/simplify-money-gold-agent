"""Nothing charges twice."""
from __future__ import annotations

import threading


def _ledger_count(client, user):
    return client.get(f"/v1/users/{user}/ledger").json()["count"]


def test_same_idempotency_key_charges_once(client):
    headers = {"Idempotency-Key": "abc-123"}
    first = client.post("/v1/purchases", json={"user_id": "i", "amount_paise": 50000}, headers=headers)
    second = client.post("/v1/purchases", json={"user_id": "i", "amount_paise": 50000}, headers=headers)
    assert first.status_code == second.status_code == 200
    assert first.json()["purchase"]["purchase_id"] == second.json()["purchase"]["purchase_id"]
    assert second.headers.get("Idempotent-Replay") == "true"
    assert _ledger_count(client, "i") == 1


def test_same_key_with_a_different_amount_is_a_conflict(client):
    headers = {"Idempotency-Key": "k1"}
    client.post("/v1/purchases", json={"user_id": "i2", "amount_paise": 50000}, headers=headers)
    resp = client.post("/v1/purchases", json={"user_id": "i2", "amount_paise": 60000}, headers=headers)
    assert resp.status_code == 409
    assert resp.json()["error"] == "idempotency_conflict"
    assert _ledger_count(client, "i2") == 1


def test_identical_chat_purchase_twice_charges_once(client):
    first = client.post("/v1/chat", json={"user_id": "c", "message": "buy 500"}).json()
    second = client.post("/v1/chat", json={"user_id": "c", "message": "buy 500"}).json()
    assert first["action"]["type"] == "purchase"
    assert second["replayed"] is True
    assert "haven't charged you twice" in second["reply"]
    assert _ledger_count(client, "c") == 1


def test_saying_again_does_charge_again(client):
    client.post("/v1/chat", json={"user_id": "c2", "message": "buy 500"})
    again = client.post("/v1/chat", json={"user_id": "c2", "message": "buy 500 again"}).json()
    assert again["replayed"] is False
    assert again["action"]["type"] == "purchase"
    assert _ledger_count(client, "c2") == 2


def test_same_sip_request_twice_creates_one_sip(client):
    first = client.post("/v1/chat", json={"user_id": "s", "message": "SIP of Rs 100 daily"}).json()
    second = client.post("/v1/chat", json={"user_id": "s", "message": "SIP of Rs 100 daily"}).json()
    assert first["action"]["created"] is True
    assert second["action"]["duplicate"] is True
    assert second["action"]["sip"]["id"] == first["action"]["sip"]["id"]
    assert len(client.get("/v1/sips?user_id=s").json()["sips"]) == 1


def test_sip_idempotency_key(client):
    headers = {"Idempotency-Key": "sip-k"}
    body = {"user_id": "s2", "amount_paise": 10000, "frequency": "daily"}
    first = client.post("/v1/sips", json=body, headers=headers)
    second = client.post("/v1/sips", json=body, headers=headers)
    assert first.json()["sip"]["id"] == second.json()["sip"]["id"]
    # either the key replays or the identical-active-SIP guard catches it; both
    # mean one SIP, which is the property that matters
    assert second.headers.get("Idempotent-Replay") == "true" or second.json()["duplicate"] is True
    assert len(client.get("/v1/sips?user_id=s2").json()["sips"]) == 1


def test_concurrent_double_submit_charges_once(client):
    """Six threads, one idempotency key, one charge.

    The guarantee is the transaction plus the unique index on
    ledger(user_id, idempotency_key); this test is here so a refactor that drops
    either of them fails loudly.
    """
    from app import db, purchases

    results = []
    errors = []

    def worker():
        conn = db.connect()
        try:
            results.append(purchases.settle(conn, user_id="conc", amount_paise=50000,
                                            request_id="thread", explicit_key="conc-1"))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            conn.close()

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, errors
    settled = [r for r in results if r.ok and not r.replayed]
    assert len(settled) == 1
    assert _ledger_count(client, "conc") == 1
