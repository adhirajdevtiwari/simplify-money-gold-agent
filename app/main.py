"""HTTP surface.

One process, one SQLite file, no external services required. `docker compose up`
(or `uvicorn app.main:app`) is the whole install.
"""
from __future__ import annotations

import os
import threading
import uuid

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from . import chat as chat_mod
from . import config, db, guardrails, idem, ledger, logging_setup, replies, sips
from . import price as price_mod
from .money import MoneyError, format_inr, parse_rupees_to_paise, rupees_str
from .models import ChatRequest, PurchaseRequest, SipCreateRequest
from .purchases import settle
from .timeutil import now, now_iso, today

_runner_stop = threading.Event()


def get_conn():
    db.ensure_ready()
    conn = db.connect()
    try:
        yield conn
    finally:
        conn.close()


def _request_id(request: Request) -> str:
    incoming = request.headers.get("X-Request-Id")
    if incoming:
        return incoming[:64]
    return "req_" + uuid.uuid4().hex[:16]


def _resolve_amount(amount_paise, amount_rupees) -> int:
    if amount_paise is not None:
        return int(amount_paise)
    if amount_rupees is not None:
        try:
            return parse_rupees_to_paise(amount_rupees)
        except MoneyError as exc:
            raise HTTPException(status_code=422, detail=f"amount_rupees: {exc}") from exc
    raise HTTPException(status_code=422, detail="give amount_paise or amount_rupees")


def _sip_runner_loop(stop: threading.Event) -> None:
    interval = max(5, config.get().sip_runner_interval_seconds)
    while not stop.wait(interval):
        try:
            conn = db.connect()
            try:
                results = sips.run_due(conn, request_id="sip-runner")
            finally:
                conn.close()
            if results:
                logging_setup.log_event("sip.runner.tick", detail=f"settled_or_skipped={len(results)}")
        except Exception as exc:  # noqa: BLE001 - the runner must never kill the app
            logging_setup.log_event("sip.runner.error", level="error", detail=f"{type(exc).__name__}: {exc}")


def create_app() -> FastAPI:
    settings = config.get()
    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        description=(
            "Digital-gold conversation, one-time purchase and SIP backend. "
            "Money is integer paise, gold is integer 1/10000 gram. See README.md."
        ),
    )

    @app.on_event("startup")
    def _startup() -> None:
        db.init_db()
        logging_setup.configure()
        logging_setup.log_event(
            "app.started",
            detail=f"price_provider={settings.price_provider} llm={settings.llm_provider} "
                   f"db={settings.db_path}",
        )
        if settings.sip_runner_enabled:
            _runner_stop.clear()
            threading.Thread(target=_sip_runner_loop, args=(_runner_stop,), daemon=True).start()

    @app.on_event("shutdown")
    def _shutdown() -> None:
        _runner_stop.set()
        logging_setup.log_event("app.stopped")

    @app.exception_handler(idem.IdempotencyConflict)
    async def _idem_conflict(request: Request, exc: idem.IdempotencyConflict):
        logging_setup.log_event("idempotency.conflict", level="warning", request_id=_request_id(request),
                                outcome="rejected", detail=str(exc))
        return JSONResponse(status_code=409,
                            content={"error": "idempotency_conflict", "message": str(exc)})

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):  # pragma: no cover - safety net
        logging_setup.log_event("http.error", level="error", request_id=_request_id(request),
                                detail=f"{type(exc).__name__}: {exc}")
        return JSONResponse(status_code=500, content={"error": "internal_error", "message": str(exc)})

    # ------------------------------------------------------------------ meta
    @app.get("/", include_in_schema=False)
    def root():
        return {
            "service": settings.app_name,
            "docs": "/docs",
            "health": "/health",
            "try": "POST /v1/chat with {\"user_id\": \"user-1\", \"message\": \"buy 500\"}",
        }

    @app.get("/health")
    def health(conn=Depends(get_conn)):
        row = conn.execute("SELECT COUNT(*) AS n FROM ledger").fetchone()
        return {
            "status": "ok",
            "time": now_iso(),
            "tz": settings.app_tz,
            "price_provider": settings.price_provider,
            "llm_provider": llm_name(),
            "ledger_entries": int(row["n"]),
        }

    def llm_name() -> str:
        from . import llm

        return llm.build_provider().name

    # ------------------------------------------------------------------ price
    @app.get("/v1/price")
    def current_price(conn=Depends(get_conn), refresh: bool = Query(False)):
        try:
            quote = price_mod.get_price(conn, request_id="price-endpoint", force_refresh=refresh)
        except price_mod.PriceUnavailable:
            raise HTTPException(status_code=503, detail=replies.price_unavailable())
        return quote.as_dict()

    @app.get("/dev/price", include_in_schema=False)
    def dev_price(fail: int = Query(0, description="1 simulates the vendor being down")):
        """Stand-in for a gold price vendor.

        PRICE_SOURCE_URL points here by default so the whole system runs offline.
        Point it at a real vendor and nothing else changes. `?fail=1` (or
        DEV_PRICE_FAIL=1) simulates an outage, which is how the degraded path is
        exercised.
        """
        if fail or os.environ.get("DEV_PRICE_FAIL") == "1":
            raise HTTPException(status_code=503, detail="simulated vendor outage")
        price = settings.price_static_paise_per_gram
        return {
            "price_paise_per_gram": price,
            "price_rupees_per_gram": rupees_str(price),
            "currency": "INR",
            "unit": "gram",
            "as_of": now_iso(),
            "vendor": "dev-stub",
        }

    # ------------------------------------------------------------------ chat
    @app.post("/v1/chat")
    def chat(body: ChatRequest, request: Request, conn=Depends(get_conn),
             idempotency_key: str = Header(None, alias="Idempotency-Key")):
        rid = _request_id(request)
        result = chat_mod.handle(
            conn, user_id=body.user_id, message=body.message, request_id=rid,
            idempotency_key=idempotency_key or body.idempotency_key,
        )
        response = JSONResponse(result)
        if result.get("replayed"):
            response.headers["Idempotent-Replay"] = "true"
        return response

    # ------------------------------------------------------------------ purchases
    @app.post("/v1/purchases")
    def create_purchase(body: PurchaseRequest, request: Request, conn=Depends(get_conn),
                        idempotency_key: str = Header(None, alias="Idempotency-Key")):
        rid = _request_id(request)
        amount_paise = _resolve_amount(body.amount_paise, body.amount_rupees)
        check = guardrails.check_purchase_amount(amount_paise)
        if not check.ok:
            logging_setup.log_event("amount.invalid", level="warning", request_id=rid, user_id=body.user_id,
                                    amount_paise=amount_paise, detail=check.code, outcome="rejected")
            raise HTTPException(status_code=422, detail={"error": check.code, "message": check.message})
        outcome = settle(conn, user_id=body.user_id, amount_paise=amount_paise, request_id=rid,
                         explicit_key=idempotency_key or body.idempotency_key)
        if not outcome.ok:
            raise HTTPException(status_code=outcome.status_code, detail=outcome.body)
        response = JSONResponse({"ok": True, "purchase": outcome.body,
                                 "message": replies.purchase_done(
                                     outcome.body["amount_paise"], outcome.body["gold_units"],
                                     outcome.body["price_paise_per_gram"],
                                     outcome.body["balance"]["gold_units"],
                                     outcome.body["purchase_id"],
                                     degraded=outcome.body["price_degraded"])})
        if outcome.replayed:
            response.headers["Idempotent-Replay"] = "true"
        return response

    # ------------------------------------------------------------------ sips
    @app.post("/v1/sips")
    def create_sip(body: SipCreateRequest, request: Request, conn=Depends(get_conn),
                   idempotency_key: str = Header(None, alias="Idempotency-Key")):
        rid = _request_id(request)
        amount_paise = _resolve_amount(body.amount_paise, body.amount_rupees)
        check = guardrails.check_sip_amount(amount_paise)
        if not check.ok:
            raise HTTPException(status_code=422, detail={"error": check.code, "message": check.message})
        outcome = sips.create(conn, user_id=body.user_id, amount_paise=amount_paise,
                              frequency=body.frequency, anchor_day=body.anchor_day,
                              anchor_weekday=body.anchor_weekday, start_date=body.start_date,
                              request_id=rid, explicit_key=idempotency_key or body.idempotency_key)
        if not outcome.ok:
            raise HTTPException(status_code=outcome.status_code, detail=outcome.body)
        response = JSONResponse({"ok": True, **outcome.body})
        if outcome.replayed:
            response.headers["Idempotent-Replay"] = "true"
        return response

    @app.get("/v1/sips")
    def list_sips(user_id: str = Query(..., min_length=1), conn=Depends(get_conn)):
        items = sips.list_sips(conn, user_id)
        return {"user_id": user_id, "count": len(items), "sips": items}

    @app.post("/v1/sips/{sip_id}/{action}")
    def sip_action(sip_id: str, action: str, request: Request, conn=Depends(get_conn)):
        if action not in ("pause", "resume", "cancel"):
            raise HTTPException(status_code=422, detail="action must be pause, resume or cancel")
        row = sips.get(conn, sip_id)
        if row is None:
            raise HTTPException(status_code=404, detail={"error": "not_found", "message": f"no SIP {sip_id}"})
        outcome = sips.control(conn, user_id=row["user_id"], action=action, sip_id=sip_id,
                               request_id=_request_id(request))
        if not outcome.ok:
            raise HTTPException(status_code=outcome.status_code, detail=outcome.body)
        return {"ok": True, **outcome.body, "instalments": sips.instalments(conn, sip_id)}

    @app.post("/v1/internal/run-due-sips")
    def run_due_sips(request: Request, conn=Depends(get_conn),
                     as_of: "str | None" = Query(None, description="YYYY-MM-DD; defaults to today in IST"),
                     x_internal_token: str = Header(None, alias="X-Internal-Token")):
        """Settle every instalment due up to `as_of`.

        This is what the background runner calls every SIP_RUNNER_INTERVAL_SECONDS;
        it is exposed so a reviewer can move time forward deterministically.
        """
        if settings.internal_token and x_internal_token != settings.internal_token:
            raise HTTPException(status_code=401, detail="bad X-Internal-Token")
        rid = _request_id(request)
        cut_off = today()
        if as_of:
            from datetime import date

            try:
                cut_off = date.fromisoformat(as_of)
            except ValueError:
                raise HTTPException(status_code=422, detail="as_of must be YYYY-MM-DD")
        results = sips.run_due(conn, as_of=cut_off, request_id=rid)
        return {"ok": True, "as_of": cut_off.isoformat(), "count": len(results), "instalments": results}

    # ------------------------------------------------------------------ user views
    @app.get("/v1/users/{user_id}/portfolio")
    def portfolio(user_id: str, conn=Depends(get_conn)):
        bal = ledger.balance(conn, user_id)
        return {
            "user_id": user_id,
            "gold_units": bal["gold_units"],
            "gold_grams": f"{bal['gold_units'] // 10000}.{bal['gold_units'] % 10000:04d}",
            "spent_paise": bal["spent_paise"],
            "spent_rupees": format_inr(bal["spent_paise"]),
            "entries": bal["entries"],
            "sips": sips.list_sips(conn, user_id),
        }

    @app.get("/v1/users/{user_id}/ledger")
    def user_ledger(user_id: str, limit: int = Query(50, ge=1, le=500), conn=Depends(get_conn)):
        rows = ledger.entries(conn, user_id, limit)
        bal = ledger.balance(conn, user_id)
        return {"user_id": user_id, "balance": bal, "count": len(rows), "entries": rows}

    @app.get("/v1/users/{user_id}/journey")
    def journey(user_id: str, conn=Depends(get_conn)):
        """The same story tools/trace.py prints, but read from the database."""
        messages = conn.execute(
            "SELECT role, text, intent, created_at, request_id FROM messages WHERE user_id = ? ORDER BY id",
            (user_id,),
        ).fetchall()
        sip_rows = sips.list_sips(conn, user_id)
        instalment_map = {s["id"]: sips.instalments(conn, s["id"]) for s in sip_rows}
        return {
            "user_id": user_id,
            "balance": ledger.balance(conn, user_id),
            "ledger": ledger.entries(conn, user_id, 200),
            "messages": [dict(m) for m in messages],
            "sips": sip_rows,
            "instalments": instalment_map,
        }

    return app


app = create_app()
