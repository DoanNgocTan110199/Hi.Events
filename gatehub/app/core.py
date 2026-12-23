from __future__ import annotations

import hashlib
import hmac
import json
import re
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def verify_webhook_signature(raw_body: bytes, signature: str | None, secret: str | None) -> bool:
    if not secret:
        return True
    if not signature:
        return False
    expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.strip().lower())


def extract_credential(value: str) -> str:
    credential = value.strip()
    if "://" in credential:
        credential = credential.rstrip("/").rsplit("/", 1)[-1]
    return credential.strip()


class GateHubStore:
    def __init__(self, database_path: str | Path, credential_pepper: str = "") -> None:
        self.database_path = str(database_path)
        self.credential_pepper = credential_pepper
        self._lock = threading.RLock()
        if self.database_path != ":memory:":
            Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(self.database_path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute("PRAGMA foreign_keys=ON")
        self._create_schema()

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def _create_schema(self) -> None:
        with self._lock, self._connection:
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS credentials (
                    attendee_public_id TEXT PRIMARY KEY,
                    credential_hash TEXT NOT NULL UNIQUE,
                    attendee_id INTEGER,
                    order_id INTEGER,
                    event_id INTEGER,
                    product_id INTEGER,
                    status TEXT NOT NULL,
                    first_name TEXT,
                    last_name TEXT,
                    email TEXT,
                    redeemed_at TEXT,
                    redeemed_gate_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS passages (
                    id TEXT PRIMARY KEY,
                    gate_id TEXT NOT NULL,
                    attendee_public_id TEXT,
                    credential_type TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    operator TEXT,
                    snapshot_ref TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sync_outbox (
                    id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    attendee_public_id TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(kind, attendee_public_id)
                );

                CREATE TABLE IF NOT EXISTS invoice_requests (
                    order_id INTEGER PRIMARY KEY,
                    order_public_id TEXT,
                    event_id INTEGER,
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS webhook_events (
                    id TEXT PRIMARY KEY,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    received_at TEXT NOT NULL
                );
                """
            )

    def credential_hash(self, credential: str) -> str:
        value = extract_credential(credential)
        return hashlib.sha256(f"{self.credential_pepper}:{value}".encode()).hexdigest()

    def handle_webhook(self, event: dict[str, Any]) -> dict[str, Any]:
        event_type = str(event.get("event_type") or "")
        payload = event.get("payload") or {}
        if not isinstance(payload, dict):
            raise ValueError("webhook payload must be an object")

        with self._lock, self._connection:
            self._connection.execute(
                "INSERT INTO webhook_events(id, event_type, payload_json, received_at) VALUES (?, ?, ?, ?)",
                (str(uuid.uuid4()), event_type, json.dumps(event, ensure_ascii=False), utc_now()),
            )

            if event_type.startswith("attendee."):
                self._upsert_attendee(payload)
                return {"accepted": True, "event_type": event_type, "attendees": 1}

            if event_type.startswith("order."):
                attendees = payload.get("attendees") or []
                count = 0
                if isinstance(attendees, list):
                    for attendee in attendees:
                        if isinstance(attendee, dict) and attendee.get("public_id"):
                            self._upsert_attendee(attendee)
                            count += 1
                if event_type in {"order.created", "order.marked_as_paid", "order.updated"}:
                    self._queue_invoice(payload)
                return {"accepted": True, "event_type": event_type, "attendees": count}

            return {"accepted": True, "event_type": event_type, "attendees": 0, "ignored": True}

    def _upsert_attendee(self, attendee: dict[str, Any]) -> None:
        public_id = str(attendee.get("public_id") or "").strip()
        if not public_id:
            raise ValueError("attendee.public_id is required")
        now = utc_now()
        self._connection.execute(
            """
            INSERT INTO credentials (
                attendee_public_id, credential_hash, attendee_id, order_id, event_id,
                product_id, status, first_name, last_name, email, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(attendee_public_id) DO UPDATE SET
                credential_hash = excluded.credential_hash,
                attendee_id = excluded.attendee_id,
                order_id = excluded.order_id,
                event_id = excluded.event_id,
                product_id = excluded.product_id,
                status = excluded.status,
                first_name = excluded.first_name,
                last_name = excluded.last_name,
                email = excluded.email,
                updated_at = excluded.updated_at
            """,
            (
                public_id,
                self.credential_hash(public_id),
                attendee.get("id"),
                attendee.get("order_id"),
                attendee.get("event_id"),
                attendee.get("product_id"),
                str(attendee.get("status") or "ACTIVE"),
                attendee.get("first_name"),
                attendee.get("last_name"),
                attendee.get("email"),
                now,
                now,
            ),
        )

    def _queue_invoice(self, order: dict[str, Any]) -> None:
        order_id = order.get("id")
        if not isinstance(order_id, int):
            return
        if str(order.get("status") or "") not in {"COMPLETED", "AWAITING_OFFLINE_PAYMENT"}:
            return
        now = utc_now()
        self._connection.execute(
            """
            INSERT INTO invoice_requests (
                order_id, order_public_id, event_id, status, payload_json, created_at, updated_at
            ) VALUES (?, ?, ?, 'PENDING', ?, ?, ?)
            ON CONFLICT(order_id) DO UPDATE SET
                order_public_id = excluded.order_public_id,
                event_id = excluded.event_id,
                payload_json = excluded.payload_json,
                updated_at = excluded.updated_at
            """,
            (
                order_id,
                order.get("public_id"),
                order.get("event_id"),
                json.dumps(order, ensure_ascii=False),
                now,
                now,
            ),
        )

    def scan(
        self,
        gate_id: str,
        credential: str,
        credential_type: str = "qr",
        snapshot_ref: str | None = None,
    ) -> dict[str, Any]:
        gate_id = gate_id.strip()
        if not gate_id:
            raise ValueError("gate_id is required")
        credential_value = extract_credential(credential)
        if not credential_value:
            raise ValueError("credential is required")

        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                row = self._connection.execute(
                    "SELECT * FROM credentials WHERE credential_hash = ?",
                    (self.credential_hash(credential_value),),
                ).fetchone()

                if row is None:
                    result = self._record_passage(
                        gate_id, None, credential_type, "DENY", "UNKNOWN_CREDENTIAL", None, snapshot_ref
                    )
                elif row["status"] != "ACTIVE":
                    result = self._record_passage(
                        gate_id,
                        row["attendee_public_id"],
                        credential_type,
                        "DENY",
                        f"CREDENTIAL_{row['status']}",
                        None,
                        snapshot_ref,
                        row,
                    )
                elif row["redeemed_at"]:
                    result = self._record_passage(
                        gate_id,
                        row["attendee_public_id"],
                        credential_type,
                        "DENY",
                        "ALREADY_REDEEMED",
                        None,
                        snapshot_ref,
                        row,
                    )
                else:
                    now = utc_now()
                    cursor = self._connection.execute(
                        """
                        UPDATE credentials
                        SET redeemed_at = ?, redeemed_gate_id = ?, updated_at = ?
                        WHERE attendee_public_id = ? AND redeemed_at IS NULL AND status = 'ACTIVE'
                        """,
                        (now, gate_id, now, row["attendee_public_id"]),
                    )
                    if cursor.rowcount != 1:
                        result = self._record_passage(
                            gate_id,
                            row["attendee_public_id"],
                            credential_type,
                            "DENY",
                            "ALREADY_REDEEMED",
                            None,
                            snapshot_ref,
                            row,
                        )
                    else:
                        result = self._record_passage(
                            gate_id,
                            row["attendee_public_id"],
                            credential_type,
                            "ALLOW",
                            "VALID_CREDENTIAL",
                            None,
                            snapshot_ref,
                            row,
                        )
                        self._queue_check_in_sync(row["attendee_public_id"], gate_id, result["passage_id"])
                self._connection.commit()
                return result
            except Exception:
                self._connection.rollback()
                raise

    def manual_open(
        self,
        gate_id: str,
        operator: str,
        reason: str,
        attendee_public_id: str | None = None,
        snapshot_ref: str | None = None,
    ) -> dict[str, Any]:
        if not gate_id.strip() or not operator.strip() or not reason.strip():
            raise ValueError("gate_id, operator and reason are required")
        with self._lock, self._connection:
            row = None
            if attendee_public_id:
                row = self._connection.execute(
                    "SELECT * FROM credentials WHERE attendee_public_id = ?",
                    (attendee_public_id,),
                ).fetchone()
            return self._record_passage(
                gate_id.strip(),
                attendee_public_id,
                "manual",
                "ALLOW_MANUAL",
                reason.strip(),
                operator.strip(),
                snapshot_ref,
                row,
            )

    def _record_passage(
        self,
        gate_id: str,
        attendee_public_id: str | None,
        credential_type: str,
        decision: str,
        reason: str,
        operator: str | None,
        snapshot_ref: str | None,
        credential_row: sqlite3.Row | None = None,
    ) -> dict[str, Any]:
        passage_id = str(uuid.uuid4())
        created_at = utc_now()
        self._connection.execute(
            """
            INSERT INTO passages (
                id, gate_id, attendee_public_id, credential_type, decision,
                reason, operator, snapshot_ref, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                passage_id,
                gate_id,
                attendee_public_id,
                credential_type,
                decision,
                reason,
                operator,
                snapshot_ref,
                created_at,
            ),
        )
        result: dict[str, Any] = {
            "passage_id": passage_id,
            "gate_id": gate_id,
            "decision": decision,
            "reason": reason,
            "credential_type": credential_type,
            "created_at": created_at,
        }
        if credential_row is not None:
            result["attendee"] = {
                "public_id": credential_row["attendee_public_id"],
                "first_name": credential_row["first_name"],
                "last_name": credential_row["last_name"],
                "status": credential_row["status"],
                "event_id": credential_row["event_id"],
                "product_id": credential_row["product_id"],
                "redeemed_at": credential_row["redeemed_at"],
                "redeemed_gate_id": credential_row["redeemed_gate_id"],
            }
        return result

    def _queue_check_in_sync(self, attendee_public_id: str, gate_id: str, passage_id: str) -> None:
        now = utc_now()
        payload = {
            "attendee_public_id": attendee_public_id,
            "gate_id": gate_id,
            "passage_id": passage_id,
        }
        self._connection.execute(
            """
            INSERT OR IGNORE INTO sync_outbox (
                id, kind, attendee_public_id, payload_json, status, created_at, updated_at
            ) VALUES (?, 'hi-events.check-in', ?, ?, 'PENDING', ?, ?)
            """,
            (str(uuid.uuid4()), attendee_public_id, json.dumps(payload), now, now),
        )

    def credential_redeemed_at(self, attendee_public_id: str) -> str | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT redeemed_at FROM credentials WHERE attendee_public_id = ?",
                (attendee_public_id,),
            ).fetchone()
        return row[0] if row else None

    def list_passages(self, limit: int = 100) -> list[dict[str, Any]]:
        limit = max(1, min(limit, 500))
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM passages ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(row) for row in rows]

    def list_invoice_requests(self, limit: int = 100) -> list[dict[str, Any]]:
        limit = max(1, min(limit, 500))
        with self._lock:
            rows = self._connection.execute(
                "SELECT order_id, order_public_id, event_id, status, created_at, updated_at "
                "FROM invoice_requests ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def pending_outbox(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM sync_outbox WHERE status = 'PENDING' ORDER BY created_at LIMIT ?",
                (max(1, min(limit, 500)),),
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["payload"] = json.loads(item.pop("payload_json"))
            result.append(item)
        return result

    def mark_outbox_sent(self, outbox_id: str) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE sync_outbox SET status = 'SENT', attempts = attempts + 1, "
                "last_error = NULL, updated_at = ? WHERE id = ?",
                (utc_now(), outbox_id),
            )

    def mark_outbox_failed(self, outbox_id: str, error: str) -> None:
        safe_error = re.sub(r"[\r\n]+", " ", error)[:500]
        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE sync_outbox SET attempts = attempts + 1, last_error = ?, updated_at = ? WHERE id = ?",
                (safe_error, utc_now(), outbox_id),
            )

    def stats(self) -> dict[str, int]:
        with self._lock:
            credentials = self._connection.execute("SELECT COUNT(*) FROM credentials").fetchone()[0]
            redeemed = self._connection.execute(
                "SELECT COUNT(*) FROM credentials WHERE redeemed_at IS NOT NULL"
            ).fetchone()[0]
            passages = self._connection.execute("SELECT COUNT(*) FROM passages").fetchone()[0]
            pending = self._connection.execute(
                "SELECT COUNT(*) FROM sync_outbox WHERE status = 'PENDING'"
            ).fetchone()[0]
            invoices = self._connection.execute(
                "SELECT COUNT(*) FROM invoice_requests WHERE status = 'PENDING'"
            ).fetchone()[0]
        return {
            "credentials": credentials,
            "redeemed": redeemed,
            "passages": passages,
            "pending_check_in_sync": pending,
            "pending_invoice_requests": invoices,
        }
