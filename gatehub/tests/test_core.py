from __future__ import annotations

import hashlib
import hmac
import json
import threading
import unittest

from app.core import GateHubStore, verify_webhook_signature


def attendee_event(status: str = "ACTIVE") -> dict:
    return {
        "event_type": "attendee.created",
        "event_sent_at": "2026-12-23T08:40:00+07:00",
        "payload": {
            "id": 10,
            "order_id": 20,
            "event_id": 30,
            "product_id": 40,
            "status": status,
            "first_name": "Nguyen",
            "last_name": "Van A",
            "email": "a@example.com",
            "public_id": "attendee-public-id-001",
        },
    }


class GateHubStoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.store = GateHubStore(":memory:", credential_pepper="test-pepper")

    def tearDown(self) -> None:
        self.store.close()

    def test_webhook_signature(self) -> None:
        body = b'{"event_type":"attendee.created"}'
        signature = hmac.new(b"secret", body, hashlib.sha256).hexdigest()
        self.assertTrue(verify_webhook_signature(body, signature, "secret"))
        self.assertFalse(verify_webhook_signature(body, "bad", "secret"))

    def test_scan_allows_once_then_denies_duplicate(self) -> None:
        self.store.handle_webhook(attendee_event())

        first = self.store.scan("gate-01", "attendee-public-id-001", snapshot_ref="cam/gate-01/1.jpg")
        second = self.store.scan("gate-02", "https://tickets.example.com/attendee-public-id-001")

        self.assertEqual("ALLOW", first["decision"])
        self.assertEqual("DENY", second["decision"])
        self.assertEqual("ALREADY_REDEEMED", second["reason"])
        self.assertEqual("gate-01", second["attendee"]["redeemed_gate_id"])
        self.assertEqual(1, self.store.stats()["pending_check_in_sync"])
        self.assertEqual(2, len(self.store.list_passages()))

    def test_cancelled_and_unknown_credentials_are_denied(self) -> None:
        self.store.handle_webhook(attendee_event(status="CANCELLED"))

        cancelled = self.store.scan("gate-01", "attendee-public-id-001")
        unknown = self.store.scan("gate-01", "unknown")

        self.assertEqual("CREDENTIAL_CANCELLED", cancelled["reason"])
        self.assertEqual("UNKNOWN_CREDENTIAL", unknown["reason"])

    def test_concurrent_scans_only_allow_one_gate(self) -> None:
        self.store.handle_webhook(attendee_event())
        decisions: list[str] = []

        def scan(gate: str) -> None:
            decisions.append(self.store.scan(gate, "attendee-public-id-001")["decision"])

        threads = [threading.Thread(target=scan, args=(f"gate-{index:02d}",)) for index in range(10)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(1, decisions.count("ALLOW"))
        self.assertEqual(9, decisions.count("DENY"))

    def test_manual_open_requires_operator_and_reason(self) -> None:
        result = self.store.manual_open(
            "gate-01",
            operator="guard-01",
            reason="QR damaged",
            attendee_public_id="attendee-public-id-001",
        )
        self.assertEqual("ALLOW_MANUAL", result["decision"])
        with self.assertRaises(ValueError):
            self.store.manual_open("gate-01", operator="", reason="")

    def test_order_webhook_queues_invoice_once(self) -> None:
        order = {
            "event_type": "order.created",
            "payload": {
                "id": 20,
                "public_id": "order-public-id",
                "event_id": 30,
                "status": "COMPLETED",
                "attendees": [attendee_event()["payload"]],
            },
        }
        self.store.handle_webhook(order)
        self.store.handle_webhook(order)

        invoices = self.store.list_invoice_requests()
        self.assertEqual(1, len(invoices))
        self.assertEqual(20, invoices[0]["order_id"])
        self.assertEqual("PENDING", invoices[0]["status"])


if __name__ == "__main__":
    unittest.main()
