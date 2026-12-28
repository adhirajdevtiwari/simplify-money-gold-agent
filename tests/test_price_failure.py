"""The price source will be unreachable at some point. This is what happens."""
from __future__ import annotations

import json
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app import db
from app.timeutil import now


class _Vendor(BaseHTTPRequestHandler):
    fail = False
    price = 1_185_000

    def do_GET(self):  # noqa: N802
        if type(self).fail:
            self.send_response(503)
            self.end_headers()
            self.wfile.write(b"vendor is down")
            return
        body = json.dumps({"price_paise_per_gram": type(self).price}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # silence
        return


@pytest.fixture()
def vendor():
    _Vendor.fail = False
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Vendor)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        _Vendor.fail = False


def _url(server):
    return f"http://127.0.0.1:{server.server_address[1]}/price"


def _age_cache(hours: int):
    conn = db.connect()
    try:
        old = (now() - timedelta(hours=hours)).isoformat(timespec="milliseconds")
        conn.execute("UPDATE price_cache SET fetched_at = ? WHERE id = 1", (old,))
    finally:
        conn.close()


def test_live_price_is_used_when_the_vendor_answers(vendor, make_client_fixture):
    with make_client_fixture(PRICE_PROVIDER="live", PRICE_SOURCE_URL=_url(vendor),
                             PRICE_CACHE_TTL_SECONDS="0") as client:
        resp = client.post("/v1/purchases", json={"user_id": "p", "amount_paise": 50000})
        assert resp.status_code == 200, resp.text
        purchase = resp.json()["purchase"]
        assert purchase["price_source"] == "live"
        assert purchase["price_degraded"] is False


def test_vendor_down_with_a_fresh_cache_still_trades_but_flags_it(vendor, make_client_fixture):
    with make_client_fixture(PRICE_PROVIDER="live", PRICE_SOURCE_URL=_url(vendor),
                             PRICE_CACHE_TTL_SECONDS="0", PRICE_MAX_STALENESS_SECONDS="900") as client:
        assert client.post("/v1/purchases", json={"user_id": "p", "amount_paise": 50000}).status_code == 200
        _Vendor.fail = True
        resp = client.post("/v1/purchases", json={"user_id": "p", "amount_paise": 60000})
        assert resp.status_code == 200, resp.text
        purchase = resp.json()["purchase"]
        assert purchase["price_source"] == "cache"
        assert purchase["price_degraded"] is True
        assert "cached price" in resp.json()["message"]


def test_stale_cache_refuses_to_trade(vendor, make_client_fixture):
    with make_client_fixture(PRICE_PROVIDER="live", PRICE_SOURCE_URL=_url(vendor),
                             PRICE_CACHE_TTL_SECONDS="0", PRICE_MAX_STALENESS_SECONDS="900") as client:
        assert client.post("/v1/purchases", json={"user_id": "p", "amount_paise": 50000}).status_code == 200
        _age_cache(hours=2)
        _Vendor.fail = True

        resp = client.post("/v1/purchases", json={"user_id": "p", "amount_paise": 60000})
        assert resp.status_code == 503
        assert resp.json()["detail"]["error"] == "price_too_stale"
        # nothing was charged
        assert client.get("/v1/users/p/ledger").json()["count"] == 1

        # ... and the chat says the same thing, in words
        chat = client.post("/v1/chat", json={"user_id": "p", "message": "buy 600"}).json()
        assert chat["action"]["rejected"] is True
        assert "stale" in chat["reply"]
        assert client.get("/v1/users/p/ledger").json()["count"] == 1


def test_no_price_at_all_refuses_cleanly(vendor, make_client_fixture):
    _Vendor.fail = True
    with make_client_fixture(PRICE_PROVIDER="live", PRICE_SOURCE_URL=_url(vendor),
                             PRICE_CACHE_TTL_SECONDS="0") as client:
        resp = client.post("/v1/purchases", json={"user_id": "p", "amount_paise": 50000})
        assert resp.status_code == 503
        assert resp.json()["detail"]["error"] == "price_unavailable"
        assert client.get("/v1/users/p/ledger").json()["count"] == 0


def test_unreachable_host_is_treated_the_same_as_a_500(make_client_fixture):
    with make_client_fixture(PRICE_PROVIDER="live", PRICE_SOURCE_URL="http://127.0.0.1:9/nope",
                             PRICE_CACHE_TTL_SECONDS="0", PRICE_TIMEOUT_SECONDS="0.5") as client:
        resp = client.post("/v1/purchases", json={"user_id": "p", "amount_paise": 50000})
        assert resp.status_code == 503
        assert resp.json()["detail"]["error"] == "price_unavailable"


def test_sip_instalment_is_deferred_not_dropped_when_the_price_is_gone(vendor, make_client_fixture):
    with make_client_fixture(PRICE_PROVIDER="live", PRICE_SOURCE_URL=_url(vendor),
                             PRICE_CACHE_TTL_SECONDS="0") as client:
        sip = client.post("/v1/sips", json={"user_id": "p", "amount_paise": 10000,
                                            "frequency": "daily", "start_date": "2027-01-01"}).json()["sip"]
        _Vendor.fail = True
        results = client.post("/v1/internal/run-due-sips?as_of=2027-01-03").json()
        assert results["instalments"][0]["status"] == "deferred"
        assert client.get("/v1/users/p/ledger").json()["count"] == 0
        # the due date did not move: it will be retried
        assert client.get("/v1/sips?user_id=p").json()["sips"][0]["next_run_date"] == "2027-01-01"

        _Vendor.fail = False
        results = client.post("/v1/internal/run-due-sips?as_of=2027-01-03").json()
        assert [i["status"] for i in results["instalments"]] == ["settled", "settled", "settled"]
        assert client.get("/v1/users/p/ledger").json()["count"] == 3
        assert sip["id"]
