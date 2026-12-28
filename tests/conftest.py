"""Test fixtures: a fresh SQLite file, a fresh log file, a static price.

Every test gets its own database, so "no double charge" assertions can count
ledger rows without interference.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import config, db, logging_setup  # noqa: E402


def _reset(monkeypatch, tmp_path, **env):
    base = {
        "DB_PATH": str(tmp_path / "test.db"),
        "LOG_PATH": str(tmp_path / "app.jsonl"),
        "PRICE_PROVIDER": "static",
        "PRICE_STATIC_PAISE_PER_GRAM": "1185000",
        "SIP_RUNNER_ENABLED": "false",
        "LOG_STDOUT": "false",
        "LLM_PROVIDER": "none",
        "DEDUPE_WINDOW_SECONDS": "300",
        "MIN_PURCHASE_PAISE": "1000",
        "MAX_PURCHASE_PAISE": "10000000",
        "DAILY_USER_CAP_PAISE": "20000000",
    }
    base.update({k: str(v) for k, v in env.items()})
    for key, value in base.items():
        monkeypatch.setenv(key, value)
    config.reload()
    db.reset_for_tests()
    logging_setup.reset()


@pytest.fixture()
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    _reset(monkeypatch, tmp_path)
    from app.main import create_app

    app = create_app()
    with TestClient(app) as test_client:
        test_client.log_path = str(tmp_path / "app.jsonl")
        test_client.db_path = str(tmp_path / "test.db")
        yield test_client


@pytest.fixture()
def make_client_fixture(tmp_path, monkeypatch):
    """Build a client with different env (different price, live provider, ...)."""

    def _make(**env):
        return make_client(tmp_path, monkeypatch, **env)

    return _make


def make_client(tmp_path, monkeypatch, **env):
    from fastapi.testclient import TestClient

    _reset(monkeypatch, tmp_path, **env)
    from app.main import create_app

    app = create_app()
    return TestClient(app)
