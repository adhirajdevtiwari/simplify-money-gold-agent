"""Runtime configuration.

Every knob is an environment variable, and every default is chosen so that
`docker compose up` (or `uvicorn app.main:app`) boots a working system with no
setup at all. `reload()` re-reads the environment; the tests use it.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _env(name: str, default: str) -> str:
    v = os.environ.get(name)
    return default if v is None or v == "" else v


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    v = _env(name, "true" if default else "false").strip().lower()
    return v in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    # --- identity / storage -------------------------------------------------
    app_name: str = "Simplify Money Gold API"
    app_tz: str = "Asia/Kolkata"
    db_path: str = str(BASE_DIR / "data" / "gold.db")
    log_path: str = str(BASE_DIR / "logs" / "app.jsonl")
    log_stdout: bool = True

    # --- money guardrails (hard rules, no model involved) -------------------
    # A single purchase: Rs 10 .. Rs 1,00,000. Below Rs 10 the gold quantity
    # rounds to a meaningless number; above Rs 1,00,000 a demo ledger should
    # not move that much value without KYC (see unfinished.md).
    min_purchase_paise: int = 1_000
    max_purchase_paise: int = 10_000_000
    # Everything a user spends in one IST day (purchases + SIP instalments).
    daily_user_cap_paise: int = 20_000_000
    # A SIP instalment: Rs 50 .. Rs 1,00,000.
    min_sip_paise: int = 5_000
    max_sip_paise: int = 10_000_000

    # --- conversation -------------------------------------------------------
    # A byte-identical repeat of the same purchase/SIP request inside this
    # window is treated as a duplicate and not charged again.
    dedupe_window_seconds: int = 300
    # How long an "I want to invest 5000" clarifying question stays answerable.
    pending_action_ttl_seconds: int = 900

    # --- gold price ---------------------------------------------------------
    # "live" = HTTP fetch from price_source_url (default: the bundled stub at
    # /dev/price, which behaves like a vendor). "static" = constant.
    price_provider: str = "live"
    price_source_url: str = "http://127.0.0.1:8000/dev/price"
    price_static_paise_per_gram: int = 1_185_000  # Rs 11,850.00 / gram
    price_cache_ttl_seconds: int = 60
    # Past this age a cached price may still be *shown*, but never *traded* on.
    price_max_staleness_seconds: int = 900
    price_timeout_seconds: float = 2.0

    # --- LLM ----------------------------------------------------------------
    # auto = use a provider when a key is configured, else the rule engine.
    llm_provider: str = "auto"  # auto | gemini | openai | openrouter | groq | none
    llm_api_key: str = ""
    llm_model: str = ""
    llm_base_url: str = ""
    llm_timeout_seconds: float = 8.0

    # --- SIP runner ---------------------------------------------------------
    # Background thread that settles due instalments. Tests drive the
    # /v1/internal/run-due-sips endpoint instead and switch this off.
    sip_runner_enabled: bool = True
    sip_runner_interval_seconds: int = 60

    # --- misc ---------------------------------------------------------------
    internal_token: str = ""

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            app_name=_env("APP_NAME", cls.app_name),
            app_tz=_env("APP_TZ", cls.app_tz),
            db_path=_env("DB_PATH", cls.db_path),
            log_path=_env("LOG_PATH", cls.log_path),
            log_stdout=_env_bool("LOG_STDOUT", cls.log_stdout),
            min_purchase_paise=_env_int("MIN_PURCHASE_PAISE", cls.min_purchase_paise),
            max_purchase_paise=_env_int("MAX_PURCHASE_PAISE", cls.max_purchase_paise),
            daily_user_cap_paise=_env_int("DAILY_USER_CAP_PAISE", cls.daily_user_cap_paise),
            min_sip_paise=_env_int("MIN_SIP_PAISE", cls.min_sip_paise),
            max_sip_paise=_env_int("MAX_SIP_PAISE", cls.max_sip_paise),
            dedupe_window_seconds=_env_int("DEDUPE_WINDOW_SECONDS", cls.dedupe_window_seconds),
            pending_action_ttl_seconds=_env_int("PENDING_ACTION_TTL_SECONDS", cls.pending_action_ttl_seconds),
            price_provider=_env("PRICE_PROVIDER", cls.price_provider).strip().lower(),
            price_source_url=_env("PRICE_SOURCE_URL", cls.price_source_url),
            price_static_paise_per_gram=_env_int("PRICE_STATIC_PAISE_PER_GRAM", cls.price_static_paise_per_gram),
            price_cache_ttl_seconds=_env_int("PRICE_CACHE_TTL_SECONDS", cls.price_cache_ttl_seconds),
            price_max_staleness_seconds=_env_int("PRICE_MAX_STALENESS_SECONDS", cls.price_max_staleness_seconds),
            price_timeout_seconds=_env_float("PRICE_TIMEOUT_SECONDS", cls.price_timeout_seconds),
            llm_provider=_env("LLM_PROVIDER", cls.llm_provider).strip().lower(),
            llm_api_key=_env("LLM_API_KEY", _env("GEMINI_API_KEY", _env("OPENAI_API_KEY", cls.llm_api_key))),
            llm_model=_env("LLM_MODEL", cls.llm_model),
            llm_base_url=_env("LLM_BASE_URL", cls.llm_base_url),
            llm_timeout_seconds=_env_float("LLM_TIMEOUT_SECONDS", cls.llm_timeout_seconds),
            sip_runner_enabled=_env_bool("SIP_RUNNER_ENABLED", cls.sip_runner_enabled),
            sip_runner_interval_seconds=_env_int("SIP_RUNNER_INTERVAL_SECONDS", cls.sip_runner_interval_seconds),
            internal_token=_env("INTERNAL_TOKEN", cls.internal_token),
        )


_SETTINGS = Settings.from_env()


def get() -> Settings:
    return _SETTINGS


def reload() -> Settings:
    global _SETTINGS
    _SETTINGS = Settings.from_env()
    return _SETTINGS
