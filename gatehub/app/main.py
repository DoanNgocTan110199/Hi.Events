from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse
from pathlib import Path
from pydantic import BaseModel, Field

from .core import GateHubStore, verify_webhook_signature
from .pos import HttpHiEventsClient, PosStore

DATABASE_PATH = os.getenv("GATEHUB_DATABASE_PATH", "/data/gatehub.sqlite3")
API_KEY = os.getenv("GATEHUB_API_KEY", "")
WEBHOOK_SECRET = os.getenv("HI_EVENTS_WEBHOOK_SECRET", "")
HI_EVENTS_API_URL = os.getenv("HI_EVENTS_API_URL", "").rstrip("/")
HI_EVENTS_CHECK_IN_LIST_SHORT_ID = os.getenv("HI_EVENTS_CHECK_IN_LIST_SHORT_ID", "")

store = GateHubStore(
    DATABASE_PATH,
    credential_pepper=os.getenv("GATEHUB_CREDENTIAL_PEPPER", ""),
)
pos_store = PosStore(
    DATABASE_PATH,
    gatehub=store,
    hi_events=HttpHiEventsClient(HI_EVENTS_API_URL, os.getenv("HI_EVENTS_API_KEY", "")),
    local_tickets=os.getenv("POS_LOCAL_TICKETS", "false").lower() in {"1", "true", "yes"},
    venue_name=os.getenv("POS_VENUE_NAME", "GateHub POS"),
    currency=os.getenv("POS_CURRENCY", "VND"),
    printer_host=os.getenv("POS_PRINTER_HOST", ""),
    printer_port=int(os.getenv("POS_PRINTER_PORT", "9100")),
    terminal_id=os.getenv("POS_TERMINAL_ID", "pos-01"),
    terminal_name=os.getenv("POS_TERMINAL_NAME", "Quầy thu ngân"),
    default_event_id=int(os.getenv("POS_DEFAULT_EVENT_ID") or 0) or None,
)
app = FastAPI(title="GateHub POS", version="0.2.0")


class ScanRequest(BaseModel):
    credential: str = Field(min_length=1)
    credential_type: str = "qr"
    snapshot_ref: str | None = None


class ManualOpenRequest(BaseModel):
    operator: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    attendee_public_id: str | None = None
    snapshot_ref: str | None = None


def require_api_key(x_gatehub_key: str | None) -> None:
    if not API_KEY:
        raise HTTPException(status_code=503, detail="GATEHUB_API_KEY is not configured")
    if x_gatehub_key != API_KEY:
        raise HTTPException(status_code=401, detail="Invalid GateHub API key")


@app.get("/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "stats": store.stats()}


@app.post("/webhooks/hi-events")
async def hi_events_webhook(
    request: Request,
    signature: str | None = Header(default=None),
) -> dict[str, Any]:
    raw_body = await request.body()
    if not verify_webhook_signature(raw_body, signature, WEBHOOK_SECRET):
        raise HTTPException(status_code=401, detail="Invalid webhook signature")
    try:
        event = json.loads(raw_body.decode("utf-8"))
        return store.handle_webhook(event)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/v1/gates/{gate_id}/scan")
def scan(
    gate_id: str,
    body: ScanRequest,
    x_gatehub_key: str | None = Header(default=None),
) -> dict[str, Any]:
    require_api_key(x_gatehub_key)
    try:
        return store.scan(
            gate_id=gate_id,
            credential=body.credential,
            credential_type=body.credential_type,
            snapshot_ref=body.snapshot_ref,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/v1/gates/{gate_id}/manual-open")
def manual_open(
    gate_id: str,
    body: ManualOpenRequest,
    x_gatehub_key: str | None = Header(default=None),
) -> dict[str, Any]:
    require_api_key(x_gatehub_key)
    try:
        return store.manual_open(
            gate_id=gate_id,
            operator=body.operator,
            reason=body.reason,
            attendee_public_id=body.attendee_public_id,
            snapshot_ref=body.snapshot_ref,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/v1/passages")
def passages(
    limit: int = 100,
    x_gatehub_key: str | None = Header(default=None),
) -> dict[str, Any]:
    require_api_key(x_gatehub_key)
    return {"data": store.list_passages(limit)}


@app.get("/api/v1/invoice-requests")
def invoice_requests(
    limit: int = 100,
    x_gatehub_key: str | None = Header(default=None),
) -> dict[str, Any]:
    require_api_key(x_gatehub_key)
    return {"data": store.list_invoice_requests(limit)}


@app.post("/api/v1/sync/hi-events/check-ins")
def sync_check_ins(
    x_gatehub_key: str | None = Header(default=None),
) -> dict[str, Any]:
    require_api_key(x_gatehub_key)
    if not HI_EVENTS_API_URL or not HI_EVENTS_CHECK_IN_LIST_SHORT_ID:
        raise HTTPException(
            status_code=503,
            detail="HI_EVENTS_API_URL and HI_EVENTS_CHECK_IN_LIST_SHORT_ID are required",
        )

    sent = 0
    failed = 0
    for item in store.pending_outbox():
        public_id = item["attendee_public_id"]
        url = (
            f"{HI_EVENTS_API_URL}/public/check-in-lists/"
            f"{HI_EVENTS_CHECK_IN_LIST_SHORT_ID}/check-ins"
        )
        payload = json.dumps(
            {"attendees": [{"public_id": public_id, "action": "check-in"}]}
        ).encode()
        request = urllib.request.Request(
            url,
            data=payload,
            method="POST",
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                if response.status >= 300:
                    raise RuntimeError(f"Hi.Events returned HTTP {response.status}")
            store.mark_outbox_sent(item["id"])
            sent += 1
        except (OSError, RuntimeError, urllib.error.URLError) as exc:
            store.mark_outbox_failed(item["id"], str(exc))
            failed += 1
    return {"sent": sent, "failed": failed, "stats": store.stats()}


class PosOperatorRequest(BaseModel):
    code: str = Field(min_length=1)
    name: str = Field(min_length=1)
    pin: str = Field(min_length=4)


class PosLoginRequest(BaseModel):
    code: str = Field(min_length=1)
    pin: str = Field(min_length=1)


class PosShiftOpenRequest(BaseModel):
    terminal_id: str = "pos-01"
    opening_cash: float = 0


class PosShiftCloseRequest(BaseModel):
    counted_cash: float


class PosSaleItemRequest(BaseModel):
    product_id: int
    product_price_id: int | None = None
    title: str
    unit_price: float
    quantity: int


class PosSaleRequest(BaseModel):
    idempotency_key: str = Field(min_length=1)
    shift_id: str
    terminal_id: str = "pos-01"
    event_id: int
    buyer_name: str | None = None
    buyer_email: str | None = None
    payment_method: str
    tendered: float | None = None
    items: list[PosSaleItemRequest]


class PosVoidRequest(BaseModel):
    reason: str = Field(min_length=1)


class PosPrintRequest(BaseModel):
    printer_host: str | None = None
    printer_port: int | None = None
    open_cash_drawer: bool = False


def require_pos_operator(authorization: str | None) -> dict[str, Any]:
    token = authorization.removeprefix("Bearer ").strip() if authorization else None
    try:
        return pos_store.operator_for_token(token)
    except PermissionError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc


@app.get("/pos")
def pos_page() -> FileResponse:
    return FileResponse(Path(__file__).parent / "static" / "pos.html")


@app.post("/api/v1/pos/operators")
def create_pos_operator(
    body: PosOperatorRequest,
    x_gatehub_key: str | None = Header(default=None),
) -> dict[str, Any]:
    require_api_key(x_gatehub_key)
    try:
        return pos_store.create_operator(body.code, body.name, body.pin)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/v1/pos/login")
def pos_login(body: PosLoginRequest) -> dict[str, Any]:
    try:
        return pos_store.login(body.code, body.pin)
    except PermissionError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc


@app.get("/api/v1/pos/me")
def pos_me(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    return {"operator": require_pos_operator(authorization)}


@app.post("/api/v1/pos/shifts/open")
def pos_open_shift(
    body: PosShiftOpenRequest,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    operator = require_pos_operator(authorization)
    return pos_store.open_shift(operator["code"], body.terminal_id, body.opening_cash)


@app.post("/api/v1/pos/shifts/{shift_id}/close")
def pos_close_shift(
    shift_id: str,
    body: PosShiftCloseRequest,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    operator = require_pos_operator(authorization)
    try:
        return pos_store.close_shift(shift_id, operator["code"], body.counted_cash)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/v1/pos/config")
def pos_config(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    require_pos_operator(authorization)
    return pos_store.public_config()


@app.get("/api/v1/pos/events")
def pos_events(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    require_pos_operator(authorization)
    try:
        return {"data": pos_store.list_events()}
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/v1/pos/products")
def pos_products(
    event_id: int,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    require_pos_operator(authorization)
    try:
        return {"data": pos_store.list_products(event_id)}
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/api/v1/pos/sales")
def pos_create_sale(
    body: PosSaleRequest,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    operator = require_pos_operator(authorization)
    try:
        return pos_store.create_sale(
            operator_code=operator["code"],
            terminal_id=body.terminal_id,
            shift_id=body.shift_id,
            event_id=body.event_id,
            idempotency_key=body.idempotency_key,
            items=[item.model_dump() for item in body.items],
            payment_method=body.payment_method,
            buyer_name=body.buyer_name,
            buyer_email=body.buyer_email,
            tendered=body.tendered,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/v1/pos/sales")
def pos_list_sales(
    shift_id: str | None = None,
    limit: int = 50,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    require_pos_operator(authorization)
    return {"data": pos_store.list_sales(shift_id, limit)}


@app.post("/api/v1/pos/sales/{sale_id}/void")
def pos_void_sale(
    sale_id: str,
    body: PosVoidRequest,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    operator = require_pos_operator(authorization)
    try:
        return pos_store.void_sale(sale_id, operator["code"], body.reason)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/api/v1/pos/sales/{sale_id}/print")
def pos_print_sale(
    sale_id: str,
    body: PosPrintRequest,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    require_pos_operator(authorization)
    try:
        return pos_store.print_sale(
            sale_id,
            printer_host=body.printer_host,
            printer_port=body.printer_port,
            open_cash_drawer=body.open_cash_drawer,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
