from __future__ import annotations

import io
import json
import unittest
from unittest.mock import patch

from app.core import GateHubStore
from app.pos import HttpHiEventsClient, PosStore
from app.receipt import escpos_receipt


class FakeHiEvents:
    def __init__(self) -> None:
        self.next_id = 100
        self.cancelled: list[int] = []

    def list_events(self) -> list[dict]:
        return [
            {
                "id": 3,
                "title": "Vao cong khu du lich",
                "status": "LIVE",
                "lifecycle_status": "ONGOING",
                "start_date": "2026-12-23T01:00:00Z",
                "currency": "VND",
            },
            {
                "id": 4,
                "title": "Su kien da ket thuc",
                "status": "ARCHIVED",
                "lifecycle_status": "ENDED",
                "currency": "VND",
            },
        ]

    def list_products(self, event_id: int) -> list[dict]:
        return [
            {
                "id": 7,
                "title": "Ve vao cong",
                "product_type": "TICKET",
                "price": 100000,
                "prices": [],
            }
        ]

    def create_attendee(self, event_id: int, payload: dict) -> dict:
        self.next_id += 1
        return {
            "id": self.next_id,
            "order_id": 500 + self.next_id,
            "event_id": event_id,
            "product_id": payload["product_id"],
            "status": "ACTIVE",
            "first_name": payload["first_name"],
            "last_name": payload["last_name"],
            "email": payload["email"],
            "public_id": f"attendee-{self.next_id}",
        }

    def cancel_attendee(self, event_id: int, attendee_id: int) -> None:
        self.cancelled.append(attendee_id)


class PosStoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.gatehub = GateHubStore(":memory:", credential_pepper="pepper")
        self.hi_events = FakeHiEvents()
        self.pos = PosStore(
            ":memory:",
            gatehub=self.gatehub,
            hi_events=self.hi_events,
            venue_name="Cong A",
        )
        self.pos.create_operator("nv01", "Nhan vien 1", "1234")
        self.shift = self.pos.open_shift("nv01", "pos-01", opening_cash=500000)

    def tearDown(self) -> None:
        self.pos.close()
        self.gatehub.close()

    def sale(self, key: str = "sale-1") -> dict:
        return self.pos.create_sale(
            operator_code="nv01",
            terminal_id="pos-01",
            shift_id=self.shift["id"],
            event_id=3,
            idempotency_key=key,
            items=[
                {
                    "product_id": 7,
                    "product_price_id": None,
                    "title": "Ve vao cong",
                    "unit_price": 100000,
                    "quantity": 2,
                }
            ],
            payment_method="CASH",
            buyer_name="Nguyen Van A",
            tendered=250000,
        )

    def test_operator_login_and_product_catalog(self) -> None:
        login = self.pos.login("nv01", "1234")
        self.assertEqual("nv01", self.pos.operator_for_token(login["token"])["code"])
        with self.assertRaises(PermissionError):
            self.pos.login("nv01", "wrong")
        self.assertEqual(100000, self.pos.list_products(3)[0]["unit_price"])
        events = self.pos.list_events()
        self.assertEqual(["Vao cong khu du lich"], [event["title"] for event in events])
        self.assertEqual("Quầy thu ngân", self.pos.public_config()["terminal_name"])

    def test_sale_issues_gatehub_credentials_and_is_idempotent(self) -> None:
        sale = self.sale()
        repeated = self.sale()

        self.assertEqual(sale["id"], repeated["id"])
        self.assertEqual(2, len(sale["tickets"]))
        self.assertEqual(200000, sale["total"])
        self.assertEqual(50000, sale["change_due"])
        scan = self.gatehub.scan("gate-01", sale["tickets"][0]["attendee_public_id"])
        self.assertEqual("ALLOW", scan["decision"])
        self.assertIn("Powered by Hi.Events", sale["receipt_text"])

    def test_escpos_receipt_contains_qr_and_cut(self) -> None:
        sale = self.sale()
        payload = escpos_receipt(sale, venue_name="Cong A", open_cash_drawer=True)
        self.assertIn(sale["tickets"][0]["attendee_public_id"].encode(), payload)
        self.assertIn(b"\x1d(k", payload)
        self.assertTrue(payload.endswith(b"\x1dV\x00"))

    def test_void_cancels_tickets_and_shift_reconciles(self) -> None:
        sale = self.sale()
        voided = self.pos.void_sale(sale["id"], "nv01", "Khach doi y")
        self.assertEqual("VOIDED", voided["status"])
        self.assertEqual(2, len(self.hi_events.cancelled))
        scan = self.gatehub.scan("gate-01", sale["tickets"][0]["attendee_public_id"])
        self.assertEqual("DENY", scan["decision"])
        summary = self.pos.close_shift(self.shift["id"], "nv01", counted_cash=500000)
        self.assertEqual(500000, summary["expected_cash"])
        self.assertEqual(0, summary["cash_difference"])

    def test_redeemed_ticket_blocks_void(self) -> None:
        sale = self.sale()
        self.gatehub.scan("gate-01", sale["tickets"][0]["attendee_public_id"])
        with self.assertRaises(ValueError):
            self.pos.void_sale(sale["id"], "nv01", "Khach doi y")


if __name__ == "__main__":
    unittest.main()


class HttpHiEventsClientTest(unittest.TestCase):
    def test_list_events_uses_http_client_not_pos_store(self) -> None:
        payload = {"data": [{"id": 2, "title": "Test event"}]}

        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.close()

        with patch(
            "app.pos.urllib.request.urlopen",
            return_value=Response(json.dumps(payload).encode()),
        ):
            events = HttpHiEventsClient("http://all-in-one/api", "test-key").list_events()
        self.assertEqual([{"id": 2, "title": "Test event"}], events)

    def test_non_json_response_is_actionable_runtime_error(self) -> None:
        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.close()

        with patch(
            "app.pos.urllib.request.urlopen",
            return_value=Response(b"<html>not json</html>"),
        ):
            with self.assertRaisesRegex(RuntimeError, "did not return JSON"):
                HttpHiEventsClient("http://all-in-one", "test-key").list_events()
