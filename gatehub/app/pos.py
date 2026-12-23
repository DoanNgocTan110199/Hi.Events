from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import threading
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol

from .core import GateHubStore, utc_now
from .receipt import escpos_receipt, receipt_text, send_escpos

PAYMENT_METHODS = {"CASH", "TRANSFER", "CARD", "COMP"}


class HiEventsClient(Protocol):
    def list_events(self) -> list[dict[str, Any]]: ...

    def public_config(self) -> dict[str, Any]:
        return {
            "venue_name": self.venue_name,
            "terminal_id": self.terminal_id,
            "terminal_name": self.terminal_name,
            "currency": self.currency,
            "local_tickets": self.local_tickets,
            "default_event_id": self.default_event_id,
            "printer_configured": bool(self.printer_host),
        }

    def list_events(self) -> list[dict[str, Any]]:
        if self.local_tickets:
            return [
                {
                    "id": self.default_event_id or 1,
                    "title": "Bán vé tại quầy",
                    "status": "LIVE",
                    "lifecycle_status": "ONGOING",
                    "start_date": None,
                    "currency": self.currency,
                }
            ]
        if self.hi_events is None:
            raise RuntimeError("Hi.Events POS client is not configured")
        events = []
        for event in self.hi_events.list_events():
            if event.get("status") == "ARCHIVED" or event.get("lifecycle_status") == "ENDED":
                continue
            events.append(
                {
                    "id": event["id"],
                    "title": event.get("title") or "Sự kiện chưa đặt tên",
                    "status": event.get("status"),
                    "lifecycle_status": event.get("lifecycle_status"),
                    "start_date": event.get("next_occurrence_start_date") or event.get("start_date"),
                    "currency": event.get("currency") or self.currency,
                }
            )
        events.sort(key=lambda item: (item["id"] != self.default_event_id, item["start_date"] or ""))
        return events

    def list_products(self, event_id: int) -> list[dict[str, Any]]: ...

    def create_attendee(self, event_id: int, payload: dict[str, Any]) -> dict[str, Any]: ...

    def cancel_attendee(self, event_id: int, attendee_id: int) -> None: ...


class HttpHiEventsClient:
    def __init__(self, api_url: str, api_key: str) -> None:
        self.api_url = api_url.rstrip("/")
        self.api_key = api_key

    def _request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        if not self.api_url or not self.api_key:
            raise RuntimeError("HI_EVENTS_API_URL and HI_EVENTS_API_KEY are required for POS")
        data = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(
            f"{self.api_url}{path}",
            data=data,
            method=method,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                body = response.read().decode("utf-8")
                return json.loads(body) if body else {}
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Hi.Events returned HTTP {exc.code}: {body[:300]}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Cannot reach Hi.Events API: {exc}") from exc

    def list_events(self) -> list[dict[str, Any]]:
        result = self._request("GET", "/events?per_page=100")
        data = result.get("data", result) if isinstance(result, dict) else result
        return data if isinstance(data, list) else []

    def public_config(self) -> dict[str, Any]:
        return {
            "venue_name": self.venue_name,
            "terminal_id": self.terminal_id,
            "terminal_name": self.terminal_name,
            "currency": self.currency,
            "local_tickets": self.local_tickets,
            "default_event_id": self.default_event_id,
            "printer_configured": bool(self.printer_host),
        }

    def list_events(self) -> list[dict[str, Any]]:
        if self.local_tickets:
            return [
                {
                    "id": self.default_event_id or 1,
                    "title": "Bán vé tại quầy",
                    "status": "LIVE",
                    "lifecycle_status": "ONGOING",
                    "start_date": None,
                    "currency": self.currency,
                }
            ]
        if self.hi_events is None:
            raise RuntimeError("Hi.Events POS client is not configured")
        events = []
        for event in self.hi_events.list_events():
            if event.get("status") == "ARCHIVED" or event.get("lifecycle_status") == "ENDED":
                continue
            events.append(
                {
                    "id": event["id"],
                    "title": event.get("title") or "Sự kiện chưa đặt tên",
                    "status": event.get("status"),
                    "lifecycle_status": event.get("lifecycle_status"),
                    "start_date": event.get("next_occurrence_start_date") or event.get("start_date"),
                    "currency": event.get("currency") or self.currency,
                }
            )
        events.sort(key=lambda item: (item["id"] != self.default_event_id, item["start_date"] or ""))
        return events

    def list_products(self, event_id: int) -> list[dict[str, Any]]:
        result = self._request("GET", f"/events/{event_id}/products")
        data = result.get("data", result) if isinstance(result, dict) else result
        return data if isinstance(data, list) else []

    def create_attendee(self, event_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        result = self._request("POST", f"/events/{event_id}/attendees", payload)
        data = result.get("data", result) if isinstance(result, dict) else {}
        if not isinstance(data, dict) or not data.get("public_id"):
            raise RuntimeError("Hi.Events did not return an attendee public_id")
        return data

    def cancel_attendee(self, event_id: int, attendee_id: int) -> None:
        self._request(
            "PATCH",
            f"/events/{event_id}/attendees/{attendee_id}",
            {"status": "CANCELLED"},
        )


def _pin_hash(pin: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", pin.encode(), salt.encode(), 120_000).hex()


class PosStore:
    def __init__(
        self,
        database_path: str | Path,
        gatehub: GateHubStore,
        hi_events: HiEventsClient | None = None,
        local_tickets: bool = False,
        venue_name: str = "GateHub POS",
        currency: str = "VND",
        printer_host: str = "",
        printer_port: int = 9100,
        terminal_id: str = "pos-01",
        terminal_name: str = "Quầy thu ngân",
        default_event_id: int | None = None,
    ) -> None:
        self.database_path = str(database_path)
        self.gatehub = gatehub
        self.hi_events = hi_events
        self.local_tickets = local_tickets
        self.venue_name = venue_name
        self.currency = currency
        self.printer_host = printer_host
        self.printer_port = printer_port
        self.terminal_id = terminal_id or "pos-01"
        self.terminal_name = terminal_name or "Quầy thu ngân"
        self.default_event_id = default_event_id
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
                CREATE TABLE IF NOT EXISTS pos_operators (
                    code TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    pin_salt TEXT NOT NULL,
                    pin_hash TEXT NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pos_sessions (
                    token_hash TEXT PRIMARY KEY,
                    operator_code TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pos_shifts (
                    id TEXT PRIMARY KEY,
                    operator_code TEXT NOT NULL,
                    terminal_id TEXT NOT NULL,
                    opening_cash REAL NOT NULL DEFAULT 0,
                    counted_cash REAL,
                    status TEXT NOT NULL DEFAULT 'OPEN',
                    opened_at TEXT NOT NULL,
                    closed_at TEXT
                );
                CREATE UNIQUE INDEX IF NOT EXISTS pos_one_open_shift
                    ON pos_shifts(operator_code, terminal_id) WHERE status = 'OPEN';
                CREATE TABLE IF NOT EXISTS pos_sales (
                    id TEXT PRIMARY KEY,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    shift_id TEXT NOT NULL,
                    operator_code TEXT NOT NULL,
                    terminal_id TEXT NOT NULL,
                    event_id INTEGER NOT NULL,
                    buyer_name TEXT,
                    buyer_email TEXT,
                    payment_method TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    total REAL NOT NULL,
                    tendered REAL,
                    change_due REAL,
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    void_reason TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pos_sale_items (
                    id TEXT PRIMARY KEY,
                    sale_id TEXT NOT NULL,
                    product_id INTEGER NOT NULL,
                    product_price_id INTEGER,
                    title TEXT NOT NULL,
                    unit_price REAL NOT NULL,
                    quantity INTEGER NOT NULL,
                    line_total REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pos_sale_tickets (
                    id TEXT PRIMARY KEY,
                    sale_id TEXT NOT NULL,
                    product_id INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    attendee_id INTEGER,
                    attendee_public_id TEXT NOT NULL UNIQUE,
                    order_id INTEGER,
                    status TEXT NOT NULL DEFAULT 'ACTIVE',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pos_print_jobs (
                    id TEXT PRIMARY KEY,
                    sale_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    target TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL
                );
                """
            )

    def create_operator(self, code: str, name: str, pin: str) -> dict[str, Any]:
        code = code.strip()
        if not code or not name.strip() or len(pin) < 4:
            raise ValueError("operator code, name and a PIN of at least 4 characters are required")
        salt = secrets.token_hex(16)
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO pos_operators(code, name, pin_salt, pin_hash, active, created_at)
                VALUES (?, ?, ?, ?, 1, ?)
                ON CONFLICT(code) DO UPDATE SET name = excluded.name,
                    pin_salt = excluded.pin_salt, pin_hash = excluded.pin_hash, active = 1
                """,
                (code, name.strip(), salt, _pin_hash(pin, salt), utc_now()),
            )
        return {"code": code, "name": name.strip()}

    def login(self, code: str, pin: str) -> dict[str, Any]:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM pos_operators WHERE code = ? AND active = 1", (code.strip(),)
            ).fetchone()
            if row is None or not hmac.compare_digest(_pin_hash(pin, row["pin_salt"]), row["pin_hash"]):
                raise PermissionError("Invalid operator code or PIN")
            token = secrets.token_urlsafe(32)
            expires = datetime.now(timezone.utc) + timedelta(hours=12)
            with self._connection:
                self._connection.execute(
                    "INSERT INTO pos_sessions(token_hash, operator_code, expires_at, created_at) VALUES (?, ?, ?, ?)",
                    (hashlib.sha256(token.encode()).hexdigest(), row["code"], expires.isoformat(), utc_now()),
                )
        return {
            "token": token,
            "operator": {"code": row["code"], "name": row["name"]},
            "expires_at": expires.isoformat(),
        }

    def operator_for_token(self, token: str | None) -> dict[str, Any]:
        if not token:
            raise PermissionError("POS login is required")
        with self._lock:
            row = self._connection.execute(
                """
                SELECT o.code, o.name, s.expires_at
                FROM pos_sessions s JOIN pos_operators o ON o.code = s.operator_code
                WHERE s.token_hash = ? AND o.active = 1
                """,
                (hashlib.sha256(token.encode()).hexdigest(),),
            ).fetchone()
        if row is None or datetime.fromisoformat(row["expires_at"]) <= datetime.now(timezone.utc):
            raise PermissionError("POS session is invalid or expired")
        return {"code": row["code"], "name": row["name"]}

    def open_shift(self, operator_code: str, terminal_id: str, opening_cash: float = 0) -> dict[str, Any]:
        terminal_id = terminal_id.strip() or "pos-01"
        with self._lock:
            existing = self._connection.execute(
                "SELECT * FROM pos_shifts WHERE operator_code = ? AND terminal_id = ? AND status = 'OPEN'",
                (operator_code, terminal_id),
            ).fetchone()
            if existing:
                return self.shift_summary(existing["id"])
            shift_id = str(uuid.uuid4())
            with self._connection:
                self._connection.execute(
                    """
                    INSERT INTO pos_shifts(id, operator_code, terminal_id, opening_cash, status, opened_at)
                    VALUES (?, ?, ?, ?, 'OPEN', ?)
                    """,
                    (shift_id, operator_code, terminal_id, opening_cash, utc_now()),
                )
        return self.shift_summary(shift_id)

    def close_shift(self, shift_id: str, operator_code: str, counted_cash: float) -> dict[str, Any]:
        with self._lock, self._connection:
            row = self._connection.execute(
                "SELECT * FROM pos_shifts WHERE id = ? AND operator_code = ? AND status = 'OPEN'",
                (shift_id, operator_code),
            ).fetchone()
            if row is None:
                raise ValueError("Open shift not found")
            pending = self._connection.execute(
                "SELECT COUNT(*) FROM pos_sales WHERE shift_id = ? AND status IN ('PENDING', 'PARTIAL')",
                (shift_id,),
            ).fetchone()[0]
            if pending:
                raise ValueError("Shift has pending or partial sales")
            self._connection.execute(
                "UPDATE pos_shifts SET status = 'CLOSED', counted_cash = ?, closed_at = ? WHERE id = ?",
                (counted_cash, utc_now(), shift_id),
            )
        return self.shift_summary(shift_id)

    def shift_summary(self, shift_id: str) -> dict[str, Any]:
        with self._lock:
            shift = self._connection.execute("SELECT * FROM pos_shifts WHERE id = ?", (shift_id,)).fetchone()
            if shift is None:
                raise ValueError("Shift not found")
            rows = self._connection.execute(
                """
                SELECT payment_method, status, COUNT(*) AS sales, COALESCE(SUM(total), 0) AS amount
                FROM pos_sales WHERE shift_id = ? GROUP BY payment_method, status
                """,
                (shift_id,),
            ).fetchall()
        totals: dict[str, float] = {}
        cash_sales = 0.0
        cash_voids = 0.0
        for row in rows:
            key = f"{row['payment_method']}_{row['status']}"
            totals[key] = float(row["amount"])
            if row["payment_method"] == "CASH" and row["status"] == "COMPLETED":
                cash_sales += float(row["amount"])
            if row["payment_method"] == "CASH" and row["status"] == "VOIDED":
                cash_voids += float(row["amount"])
        expected_cash = float(shift["opening_cash"]) + cash_sales
        result = dict(shift)
        result.update(
            {
                "totals": totals,
                "cash_sales": cash_sales,
                "cash_voided_sales": cash_voids,
                "expected_cash": expected_cash,
                "cash_difference": (
                    float(shift["counted_cash"]) - expected_cash
                    if shift["counted_cash"] is not None
                    else None
                ),
            }
        )
        return result

    def public_config(self) -> dict[str, Any]:
        return {
            "venue_name": self.venue_name,
            "terminal_id": self.terminal_id,
            "terminal_name": self.terminal_name,
            "currency": self.currency,
            "local_tickets": self.local_tickets,
            "default_event_id": self.default_event_id,
            "printer_configured": bool(self.printer_host),
        }

    def list_events(self) -> list[dict[str, Any]]:
        if self.local_tickets:
            return [
                {
                    "id": self.default_event_id or 1,
                    "title": "Bán vé tại quầy",
                    "status": "LIVE",
                    "lifecycle_status": "ONGOING",
                    "start_date": None,
                    "currency": self.currency,
                }
            ]
        if self.hi_events is None:
            raise RuntimeError("Hi.Events POS client is not configured")
        events = []
        for event in self.hi_events.list_events():
            if event.get("status") == "ARCHIVED" or event.get("lifecycle_status") == "ENDED":
                continue
            events.append(
                {
                    "id": event["id"],
                    "title": event.get("title") or "Sự kiện chưa đặt tên",
                    "status": event.get("status"),
                    "lifecycle_status": event.get("lifecycle_status"),
                    "start_date": event.get("next_occurrence_start_date") or event.get("start_date"),
                    "currency": event.get("currency") or self.currency,
                }
            )
        events.sort(key=lambda item: (item["id"] != self.default_event_id, item["start_date"] or ""))
        return events

    def list_products(self, event_id: int) -> list[dict[str, Any]]:
        if self.local_tickets:
            return []
        if self.hi_events is None:
            raise RuntimeError("Hi.Events POS client is not configured")
        products = []
        for product in self.hi_events.list_products(event_id):
            if product.get("product_type") not in {None, "TICKET"}:
                continue
            prices = product.get("prices") or []
            if prices:
                for price in prices:
                    if price.get("is_sold_out") or price.get("is_available") is False:
                        continue
                    label = price.get("label")
                    products.append(
                        {
                            "product_id": product["id"],
                            "product_price_id": price["id"],
                            "title": product["title"] + (f" - {label}" if label else ""),
                            "unit_price": float(price.get("price_including_taxes_and_fees") or price["price"]),
                        }
                    )
            elif product.get("price") is not None and not product.get("is_sold_out"):
                products.append(
                    {
                        "product_id": product["id"],
                        "product_price_id": None,
                        "title": product["title"],
                        "unit_price": float(product["price"]),
                    }
                )
        return products

    def create_sale(
        self,
        operator_code: str,
        terminal_id: str,
        shift_id: str,
        event_id: int,
        idempotency_key: str,
        items: list[dict[str, Any]],
        payment_method: str,
        buyer_name: str | None = None,
        buyer_email: str | None = None,
        tendered: float | None = None,
    ) -> dict[str, Any]:
        payment_method = payment_method.upper()
        if payment_method not in PAYMENT_METHODS:
            raise ValueError("Unsupported payment method")
        if not idempotency_key.strip() or not items:
            raise ValueError("idempotency_key and at least one item are required")
        normalized = []
        total = 0.0
        for item in items:
            quantity = int(item.get("quantity") or 0)
            unit_price = float(item.get("unit_price") or 0)
            if quantity <= 0 or quantity > 100 or unit_price < 0:
                raise ValueError("Each item needs quantity 1-100 and a non-negative unit_price")
            if payment_method == "COMP":
                unit_price = 0.0
            line_total = unit_price * quantity
            total += line_total
            normalized.append(
                {
                    "product_id": int(item["product_id"]),
                    "product_price_id": item.get("product_price_id"),
                    "title": str(item.get("title") or f"Ticket {item['product_id']}"),
                    "unit_price": unit_price,
                    "quantity": quantity,
                    "line_total": line_total,
                }
            )
        if payment_method == "CASH" and tendered is not None and tendered < total:
            raise ValueError("Tendered amount is less than the sale total")

        with self._lock:
            existing = self._connection.execute(
                "SELECT * FROM pos_sales WHERE idempotency_key = ?", (idempotency_key,)
            ).fetchone()
            if existing:
                sale_id = existing["id"]
                if existing["status"] == "COMPLETED":
                    return self.get_sale(sale_id)
            else:
                shift = self._connection.execute(
                    "SELECT * FROM pos_shifts WHERE id = ? AND operator_code = ? AND status = 'OPEN'",
                    (shift_id, operator_code),
                ).fetchone()
                if shift is None:
                    raise ValueError("Open shift not found")
                sale_id = str(uuid.uuid4())
                now = utc_now()
                with self._connection:
                    self._connection.execute(
                        """
                        INSERT INTO pos_sales (
                            id, idempotency_key, shift_id, operator_code, terminal_id, event_id,
                            buyer_name, buyer_email, payment_method, currency, total, tendered,
                            change_due, status, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?)
                        """,
                        (
                            sale_id,
                            idempotency_key,
                            shift_id,
                            operator_code,
                            terminal_id,
                            event_id,
                            buyer_name,
                            buyer_email,
                            payment_method,
                            self.currency,
                            total,
                            tendered,
                            (tendered - total if tendered is not None else None),
                            now,
                            now,
                        ),
                    )
                    for item in normalized:
                        self._connection.execute(
                            """
                            INSERT INTO pos_sale_items (
                                id, sale_id, product_id, product_price_id, title,
                                unit_price, quantity, line_total
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                str(uuid.uuid4()),
                                sale_id,
                                item["product_id"],
                                item["product_price_id"],
                                item["title"],
                                item["unit_price"],
                                item["quantity"],
                                item["line_total"],
                            ),
                        )

        try:
            self._issue_tickets(sale_id, event_id, normalized, buyer_name, buyer_email)
        except Exception:
            with self._lock, self._connection:
                created = self._connection.execute(
                    "SELECT COUNT(*) FROM pos_sale_tickets WHERE sale_id = ?", (sale_id,)
                ).fetchone()[0]
                self._connection.execute(
                    "UPDATE pos_sales SET status = ?, updated_at = ? WHERE id = ?",
                    ("PARTIAL" if created else "PENDING", utc_now(), sale_id),
                )
            raise

        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE pos_sales SET status = 'COMPLETED', updated_at = ? WHERE id = ?",
                (utc_now(), sale_id),
            )
        return self.get_sale(sale_id)

    def _issue_tickets(
        self,
        sale_id: str,
        event_id: int,
        items: list[dict[str, Any]],
        buyer_name: str | None,
        buyer_email: str | None,
    ) -> None:
        for item in items:
            with self._lock:
                existing = self._connection.execute(
                    "SELECT COUNT(*) FROM pos_sale_tickets WHERE sale_id = ? AND product_id = ?",
                    (sale_id, item["product_id"]),
                ).fetchone()[0]
            for _ in range(existing, item["quantity"]):
                if self.local_tickets:
                    public_id = f"pos-{uuid.uuid4()}"
                    attendee = {
                        "id": None,
                        "order_id": None,
                        "event_id": event_id,
                        "product_id": item["product_id"],
                        "status": "ACTIVE",
                        "first_name": buyer_name or "POS",
                        "last_name": "",
                        "email": buyer_email,
                        "public_id": public_id,
                    }
                else:
                    if self.hi_events is None:
                        raise RuntimeError("Hi.Events POS client is not configured")
                    first_name, _, last_name = (buyer_name or "POS Guest").partition(" ")
                    attendee = self.hi_events.create_attendee(
                        event_id,
                        {
                            "product_id": item["product_id"],
                            "product_price_id": item["product_price_id"],
                            "email": buyer_email or f"pos+{sale_id[:8]}@gatehub.local",
                            "first_name": first_name[:40],
                            "last_name": last_name[:40],
                            "amount_paid": item["unit_price"],
                            "send_confirmation_email": bool(buyer_email),
                            "locale": "vi",
                            "override_capacity": False,
                        },
                    )
                self.gatehub.handle_webhook(
                    {"event_type": "attendee.created", "payload": attendee}
                )
                with self._lock, self._connection:
                    self._connection.execute(
                        """
                        INSERT OR IGNORE INTO pos_sale_tickets (
                            id, sale_id, product_id, title, attendee_id,
                            attendee_public_id, order_id, status, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?)
                        """,
                        (
                            str(uuid.uuid4()),
                            sale_id,
                            item["product_id"],
                            item["title"],
                            attendee.get("id"),
                            attendee["public_id"],
                            attendee.get("order_id"),
                            utc_now(),
                        ),
                    )

    def get_sale(self, sale_id: str) -> dict[str, Any]:
        with self._lock:
            sale = self._connection.execute("SELECT * FROM pos_sales WHERE id = ?", (sale_id,)).fetchone()
            if sale is None:
                raise ValueError("Sale not found")
            items = self._connection.execute(
                "SELECT * FROM pos_sale_items WHERE sale_id = ? ORDER BY title", (sale_id,)
            ).fetchall()
            tickets = self._connection.execute(
                "SELECT * FROM pos_sale_tickets WHERE sale_id = ? ORDER BY created_at", (sale_id,)
            ).fetchall()
        result = dict(sale)
        result["items"] = [dict(item) for item in items]
        result["tickets"] = [dict(ticket) for ticket in tickets]
        result["receipt_text"] = receipt_text(result, venue_name=self.venue_name)
        return result

    def list_sales(self, shift_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        query = "SELECT id FROM pos_sales"
        params: list[Any] = []
        if shift_id:
            query += " WHERE shift_id = ?"
            params.append(shift_id)
        query += " ORDER BY created_at DESC LIMIT ?"
        params.append(max(1, min(limit, 200)))
        with self._lock:
            ids = [row[0] for row in self._connection.execute(query, params).fetchall()]
        return [self.get_sale(sale_id) for sale_id in ids]

    def void_sale(self, sale_id: str, operator_code: str, reason: str) -> dict[str, Any]:
        if not reason.strip():
            raise ValueError("Void reason is required")
        sale = self.get_sale(sale_id)
        if sale["status"] == "VOIDED":
            return sale
        if sale["status"] != "COMPLETED":
            raise ValueError("Only completed sales can be voided")
        for ticket in sale["tickets"]:
            if self.gatehub.credential_redeemed_at(ticket["attendee_public_id"]):
                raise ValueError("A ticket from this sale has already been redeemed")
        if not self.local_tickets:
            if self.hi_events is None:
                raise RuntimeError("Hi.Events POS client is not configured")
            for ticket in sale["tickets"]:
                if ticket["attendee_id"]:
                    self.hi_events.cancel_attendee(sale["event_id"], ticket["attendee_id"])
        for ticket in sale["tickets"]:
            self.gatehub.handle_webhook(
                {
                    "event_type": "attendee.cancelled",
                    "payload": {
                        "id": ticket["attendee_id"],
                        "order_id": ticket["order_id"],
                        "event_id": sale["event_id"],
                        "product_id": ticket["product_id"],
                        "status": "CANCELLED",
                        "first_name": sale.get("buyer_name") or "POS",
                        "last_name": "",
                        "email": sale.get("buyer_email"),
                        "public_id": ticket["attendee_public_id"],
                    },
                }
            )
        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE pos_sale_tickets SET status = 'CANCELLED' WHERE sale_id = ?", (sale_id,)
            )
            self._connection.execute(
                "UPDATE pos_sales SET status = 'VOIDED', void_reason = ?, updated_at = ? WHERE id = ?",
                (reason.strip(), utc_now(), sale_id),
            )
        return self.get_sale(sale_id)

    def print_sale(
        self,
        sale_id: str,
        printer_host: str | None = None,
        printer_port: int | None = None,
        open_cash_drawer: bool = False,
    ) -> dict[str, Any]:
        sale = self.get_sale(sale_id)
        host = printer_host or self.printer_host
        port = printer_port or self.printer_port
        job_id = str(uuid.uuid4())
        if not host:
            with self._lock, self._connection:
                self._connection.execute(
                    "INSERT INTO pos_print_jobs(id, sale_id, status, target, created_at) VALUES (?, ?, 'QUEUED', NULL, ?)",
                    (job_id, sale_id, utc_now()),
                )
            return {
                "print_job_id": job_id,
                "status": "QUEUED",
                "message": "No ESC/POS printer configured; use browser printing",
                "receipt_text": sale["receipt_text"],
            }
        try:
            send_escpos(
                host,
                port,
                escpos_receipt(sale, venue_name=self.venue_name, open_cash_drawer=open_cash_drawer),
            )
            status = "PRINTED"
            error = None
        except OSError as exc:
            status = "FAILED"
            error = str(exc)
        with self._lock, self._connection:
            self._connection.execute(
                "INSERT INTO pos_print_jobs(id, sale_id, status, target, error, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (job_id, sale_id, status, f"{host}:{port}", error, utc_now()),
            )
        return {
            "print_job_id": job_id,
            "status": status,
            "target": f"{host}:{port}",
            "error": error,
            "receipt_text": sale["receipt_text"],
        }
