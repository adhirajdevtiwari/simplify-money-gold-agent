"""SIP scheduling: month-end clamp, daily, weekly-from-yesterday, pause, cancel."""
from __future__ import annotations

from datetime import date, timedelta

from app.nlu import first_run_date, next_run_date


def _create(client, user="s", **body):
    payload = {"user_id": user, "amount_paise": 10000, "frequency": "daily"}
    payload.update(body)
    resp = client.post("/v1/sips", json=payload)
    assert resp.status_code == 200, resp.text
    return resp.json()["sip"]


def _run(client, as_of):
    resp = client.post(f"/v1/internal/run-due-sips?as_of={as_of}")
    assert resp.status_code == 200, resp.text
    return resp.json()["instalments"]


# --- pure scheduling rules -------------------------------------------------
def test_monthly_clamp_unit():
    assert first_run_date("monthly", date(2027, 1, 31), 31, None) == date(2027, 1, 31)
    assert next_run_date("monthly", date(2027, 1, 31), 31, None) == date(2027, 2, 28)
    assert next_run_date("monthly", date(2027, 2, 28), 31, None) == date(2027, 3, 31)
    assert next_run_date("monthly", date(2027, 3, 31), 31, None) == date(2027, 4, 30)
    # leap year
    assert next_run_date("monthly", date(2028, 1, 31), 31, None) == date(2028, 2, 29)
    # a SIP that starts mid-month still waits for the anchor day
    assert first_run_date("monthly", date(2027, 2, 1), 31, None) == date(2027, 2, 28)
    assert first_run_date("monthly", date(2027, 2, 28), 31, None) == date(2027, 2, 28)


def test_weekly_and_daily_units():
    assert first_run_date("daily", date(2027, 1, 1), None, None) == date(2027, 1, 1)
    assert next_run_date("daily", date(2027, 1, 1), None, None) == date(2027, 1, 2)
    # 2027-01-01 is a Friday (weekday 4); anchor Monday (0) -> 2027-01-04
    assert first_run_date("weekly", date(2027, 1, 1), None, 0) == date(2027, 1, 4)
    assert next_run_date("weekly", date(2027, 1, 4), None, 0) == date(2027, 1, 11)


# --- through the API -------------------------------------------------------
def test_monthly_on_the_31st_settles_on_the_last_day_of_shorter_months(client):
    sip = _create(client, frequency="monthly", anchor_day=31, start_date="2027-01-31")
    assert sip["next_run_date"] == "2027-01-31"

    instalments = _run(client, "2027-03-31")
    assert [i["scheduled_for"] for i in instalments] == ["2027-01-31", "2027-02-28", "2027-03-31"]
    assert all(i["status"] == "settled" for i in instalments)

    ledger = client.get("/v1/users/s/ledger").json()
    assert ledger["count"] == 3
    assert ledger["balance"]["spent_paise"] == 30000
    assert client.get("/v1/sips?user_id=s").json()["sips"][0]["next_run_date"] == "2027-04-30"


def test_daily_sip_three_instalments(client):
    _create(client, frequency="daily", start_date="2027-01-01")
    instalments = _run(client, "2027-01-03")
    assert [i["scheduled_for"] for i in instalments] == ["2027-01-01", "2027-01-02", "2027-01-03"]
    assert client.get("/v1/users/s/ledger").json()["balance"]["entries"] == 3


def test_weekly_sip_starting_yesterday(client):
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    sip = _create(client, frequency="weekly", start_date=yesterday)
    assert sip["next_run_date"] == yesterday
    instalments = _run(client, date.today().isoformat())
    assert [i["scheduled_for"] for i in instalments] == [yesterday]
    assert instalments[0]["status"] == "settled"


def test_running_the_scheduler_twice_does_not_double_charge(client):
    _create(client, frequency="daily", start_date="2027-01-01")
    first = _run(client, "2027-01-03")
    second = _run(client, "2027-01-03")
    assert len(first) == 3
    assert second == []
    assert client.get("/v1/users/s/ledger").json()["count"] == 3


def test_pause_stops_instalments_and_resume_does_not_back_bill(client):
    sip = _create(client, frequency="daily", start_date=date.today().isoformat())
    paused = client.post(f"/v1/sips/{sip['id']}/pause").json()
    assert paused["sip"]["status"] == "paused"

    assert _run(client, (date.today() + timedelta(days=3)).isoformat()) == []
    assert client.get("/v1/users/s/ledger").json()["count"] == 0

    resumed = client.post(f"/v1/sips/{sip['id']}/resume").json()
    assert resumed["sip"]["status"] == "active"
    assert resumed["sip"]["next_run_date"] == date.today().isoformat()

    assert len(_run(client, date.today().isoformat())) == 1
    assert client.get("/v1/users/s/ledger").json()["count"] == 1


def test_pause_twice_is_idempotent(client):
    sip = _create(client)
    client.post(f"/v1/sips/{sip['id']}/pause")
    again = client.post(f"/v1/sips/{sip['id']}/pause").json()
    assert again["action"] == "already_paused"


def test_cancel_is_terminal(client):
    sip = _create(client, frequency="daily", start_date="2027-01-01")
    cancelled = client.post(f"/v1/sips/{sip['id']}/cancel").json()
    assert cancelled["sip"]["status"] == "cancelled"
    assert _run(client, "2027-01-10") == []
    assert client.post(f"/v1/sips/{sip['id']}/cancel").json()["action"] == "already_cancelled"
    assert client.get("/v1/users/s/ledger").json()["count"] == 0


def test_pause_and_cancel_through_chat(client):
    created = client.post("/v1/chat", json={"user_id": "sc", "message": "SIP of Rs 100 daily"}).json()
    assert created["action"]["type"] == "sip_create"
    paused = client.post("/v1/chat", json={"user_id": "sc", "message": "Pause my SIP"}).json()
    assert paused["action"]["state"] == "paused"
    resumed = client.post("/v1/chat", json={"user_id": "sc", "message": "resume my SIP"}).json()
    assert resumed["action"]["state"] == "resumed"
    cancelled = client.post("/v1/chat", json={"user_id": "sc", "message": "cancel my SIP"}).json()
    assert cancelled["action"]["state"] == "cancelled"


def test_pause_with_no_sip_says_so(client):
    resp = client.post("/v1/chat", json={"user_id": "none", "message": "Pause my SIP"}).json()
    assert resp["action"] is None
    assert "don't have an active SIP" in resp["reply"]
