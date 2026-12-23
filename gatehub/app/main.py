from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, Field

from .core import GateHubStore, verify_webhook_signature

DATABASE_PATH = os.getenv("GATEHUB_DATABASE_PATH", "/data/gatehub.sqlite3")
API_KEY = os.getenv("GATEHUB_API_KEY", "")
WEBHOOK_SECRET = os.getenv("HI_EVENTS_WEBHOOK_SECRET", "")
HI_EVENTS_API_URL = os.getenv("HI_EVENTS_API_URL", "").rstrip("/")
HI_EVENTS_CHECK_IN_LIST_SHORT_ID = os.getenv("HI_EVENTS_CHECK_IN_LIST_SHORT_ID", "")

store = GateHubStore(
    DATABASE_PATH,
    credential_pepper=os.getenv("GATEHUB_CREDENTIAL_PEPPER", ""),
)
app = FastAPI(title="GateHub POC", version="0.1.0")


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
