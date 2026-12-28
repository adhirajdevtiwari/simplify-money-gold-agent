"""Gold price: fetched, cached, and deliberately degradable.

Design (documented in README + decision-log.md):

* The price is quoted in **paise per gram** as an integer.
* `live` provider: HTTP GET to PRICE_SOURCE_URL. Fresh cache (< TTL) is reused
  without a network call. On failure the last cached price is served with
  ``degraded = true`` and its real age.
* A degraded price may be *shown* to a user, but a purchase may only settle on
  a price no older than PRICE_MAX_STALENESS_SECONDS. Older than that we refuse
  the trade with 503 and say why. Refusing is the safe side of the trade: a
  stale price is a wrong price, and charging a wrong price is not recoverable
  by an apology.
* `static` provider: a constant, used for tests and for a fully offline demo.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import httpx

from . import config, logging_setup
from .money import MoneyError, parse_rupees_to_paise
from .timeutil import now, now_iso


class PriceUnavailable(RuntimeError):
    """No price at all: no live fetch and nothing cached."""


class PriceTooStale(RuntimeError):
    """A price exists but is too old to trade on."""

    def __init__(self, quote: "PriceQuote", max_age_seconds: int):
        self.quote = quote
        self.max_age_seconds = max_age_seconds
        super().__init__(
            f"price is {quote.age_seconds}s old; trading limit is {max_age_seconds}s"
        )


@dataclass
class PriceQuote:
    price_paise_per_gram: int
    source: str          # live | cache | static
    degraded: bool
    fetched_at: str
    age_seconds: int

    def as_dict(self) -> dict:
        return {
            "price_paise_per_gram": self.price_paise_per_gram,
            "price_rupees_per_gram": _rupees(self.price_paise_per_gram),
            "source": self.source,
            "degraded": self.degraded,
            "fetched_at": self.fetched_at,
            "age_seconds": self.age_seconds,
        }


def _rupees(paise: int) -> str:
    from .money import format_inr

    return format_inr(paise)


def _age_seconds(fetched_at: str) -> int:
    try:
        then = datetime.fromisoformat(fetched_at)
    except ValueError:
        return 10**9
    delta = now() - then
    return max(0, int(delta.total_seconds()))


def _read_cache(conn) -> "PriceQuote | None":
    row = conn.execute(
        "SELECT price_paise_per_gram, source, fetched_at FROM price_cache WHERE id = 1"
    ).fetchone()
    if not row:
        return None
    return PriceQuote(
        price_paise_per_gram=int(row["price_paise_per_gram"]),
        source="cache",
        degraded=False,
        fetched_at=row["fetched_at"],
        age_seconds=_age_seconds(row["fetched_at"]),
    )


def _write_cache(conn, price_paise_per_gram: int, source: str, fetched_at: str) -> None:
    conn.execute(
        """INSERT INTO price_cache (id, price_paise_per_gram, source, fetched_at)
           VALUES (1, ?, ?, ?)
           ON CONFLICT(id) DO UPDATE SET
             price_paise_per_gram = excluded.price_paise_per_gram,
             source = excluded.source,
             fetched_at = excluded.fetched_at""",
        (price_paise_per_gram, source, fetched_at),
    )


def _fetch_live(url: str, timeout: float) -> int:
    resp = httpx.get(url, timeout=timeout)
    resp.raise_for_status()
    payload = resp.json()
    if "price_paise_per_gram" in payload:
        value = payload["price_paise_per_gram"]
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError("price_paise_per_gram must be a positive integer")
        return value
    if "price_rupees_per_gram" in payload:
        paise = parse_rupees_to_paise(str(payload["price_rupees_per_gram"]))
        if paise <= 0:
            raise ValueError("price must be positive")
        return paise
    raise ValueError("price payload has no price field")


def get_price(conn, *, request_id: str = "", force_refresh: bool = False) -> PriceQuote:
    """Return the current price, degrading to cache instead of failing."""
    settings = config.get()

    if settings.price_provider == "static":
        quote = PriceQuote(
            price_paise_per_gram=settings.price_static_paise_per_gram,
            source="static",
            degraded=False,
            fetched_at=now_iso(),
            age_seconds=0,
        )
        return quote

    cached = _read_cache(conn)
    # A TTL of 0 means "always go to the vendor" (used by the failure tests and
    # by anyone who wants a fresh price on every request).
    if (cached and settings.price_cache_ttl_seconds > 0
            and cached.age_seconds <= settings.price_cache_ttl_seconds and not force_refresh):
        return cached

    try:
        price = _fetch_live(settings.price_source_url, settings.price_timeout_seconds)
    except Exception as exc:  # noqa: BLE001 - any failure degrades the same way
        logging_setup.log_event(
            "price.degraded",
            level="warning",
            request_id=request_id,
            detail=f"live fetch failed: {type(exc).__name__}",
            price_source=settings.price_source_url,
            age_seconds=cached.age_seconds if cached else None,
        )
        if cached is None:
            raise PriceUnavailable("no live price and no cached price") from exc
        cached.degraded = True
        return cached

    fetched_at = now_iso()
    _write_cache(conn, price, settings.price_source_url, fetched_at)
    quote = PriceQuote(
        price_paise_per_gram=price,
        source="live",
        degraded=False,
        fetched_at=fetched_at,
        age_seconds=0,
    )
    logging_setup.log_event(
        "price.fetched",
        request_id=request_id,
        price_paise_per_gram=price,
        price_source=settings.price_source_url,
        price_degraded=False,
    )
    return quote


def require_tradable(quote: PriceQuote, *, request_id: str = "") -> None:
    """Refuse to trade on a price older than the staleness window."""
    settings = config.get()
    if quote.degraded and quote.age_seconds > settings.price_max_staleness_seconds:
        logging_setup.log_event(
            "price.stale_refused",
            level="warning",
            request_id=request_id,
            price_paise_per_gram=quote.price_paise_per_gram,
            age_seconds=quote.age_seconds,
            detail=f"max_staleness_seconds={settings.price_max_staleness_seconds}",
        )
        raise PriceTooStale(quote, settings.price_max_staleness_seconds)
