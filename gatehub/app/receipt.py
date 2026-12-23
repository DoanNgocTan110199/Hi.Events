from __future__ import annotations

import socket
import unicodedata
from typing import Any


def money(value: float, currency: str = "VND") -> str:
    if currency.upper() == "VND":
        return f"{value:,.0f} VND".replace(",", ".")
    return f"{value:,.2f} {currency.upper()}"


def ascii_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in normalized if not unicodedata.combining(ch)).replace("đ", "d").replace("Đ", "D")


def receipt_text(sale: dict[str, Any], venue_name: str = "GateHub POS", width: int = 42) -> str:
    payment_label = {
        "CASH": "Tien mat",
        "TRANSFER": "Chuyen khoan",
        "CARD": "The",
        "COMP": "Ve moi",
    }.get(sale["payment_method"], sale["payment_method"])
    lines = [
        venue_name.center(width),
        "HOA DON BAN VE".center(width),
        "Cam on quy khach da den tham quan".center(width),
        "-" * width,
        f"Ma giao dich: {sale['id'][:8].upper()}",
        f"Thoi gian: {sale['created_at']}",
        f"Thu ngan: {sale['operator_code']}",
        f"Thanh toan: {payment_label}",
        "-" * width,
    ]
    for item in sale.get("items", []):
        title = ascii_text(str(item["title"]))
        lines.append(title[:width])
        left = f"  {item['quantity']} x {money(item['unit_price'], sale['currency'])}"
        right = money(item["line_total"], sale["currency"])
        lines.append(left.ljust(width - len(right)) + right)
    lines.extend(
        [
            "-" * width,
            f"TONG CONG: {money(sale['total'], sale['currency'])}".rjust(width),
        ]
    )
    if sale.get("tendered") is not None:
        lines.append(f"Khach dua: {money(sale['tendered'], sale['currency'])}".rjust(width))
        lines.append(f"Tien thua: {money(sale.get('change_due') or 0, sale['currency'])}".rjust(width))
    lines.extend(["=" * width, "QUET QR TAI CONG VAO:"])
    for ticket in sale.get("tickets", []):
        lines.append(f"- {ascii_text(str(ticket['title']))}: {ticket['attendee_public_id']}")
    lines.extend(["", "Hen gap lai quy khach".center(width), "Powered by Hi.Events".center(width), ""])
    return "\n".join(lines)


def _escpos_qr(data: str) -> bytes:
    payload = data.encode("utf-8")
    store_len = len(payload) + 3
    p_l = store_len % 256
    p_h = store_len // 256
    return b"".join(
        [
            b"\x1d(k\x04\x001A2\x00",
            b"\x1d(k\x03\x001C\x08",
            b"\x1d(k\x03\x001E1",
            b"\x1d(k" + bytes([p_l, p_h]) + b"1P0" + payload,
            b"\x1d(k\x03\x001Q0",
        ]
    )


def escpos_receipt(
    sale: dict[str, Any],
    venue_name: str = "GateHub POS",
    open_cash_drawer: bool = False,
) -> bytes:
    text = receipt_text(sale, venue_name=venue_name)
    chunks = [b"\x1b@", b"\x1ba\x01", b"\x1bE\x01"]
    chunks.append(ascii_text(venue_name).encode("ascii", "replace") + b"\n")
    chunks.extend([b"\x1bE\x00", b"\x1ba\x00"])
    body = "\n".join(text.splitlines()[1:])
    chunks.append(ascii_text(body).encode("ascii", "replace") + b"\n")
    for ticket in sale.get("tickets", []):
        chunks.append(b"\x1ba\x01")
        chunks.append(ascii_text(str(ticket["title"])).encode("ascii", "replace") + b"\n")
        chunks.append(_escpos_qr(str(ticket["attendee_public_id"])))
        chunks.append(b"\n" + str(ticket["attendee_public_id"]).encode() + b"\n\n")
    chunks.append(b"\x1ba\x00")
    if open_cash_drawer:
        chunks.append(b"\x1bp\x00\x19\xfa")
    chunks.append(b"\n\n\n\x1dV\x00")
    return b"".join(chunks)


def send_escpos(host: str, port: int, payload: bytes, timeout: float = 5.0) -> None:
    with socket.create_connection((host, port), timeout=timeout) as connection:
        connection.sendall(payload)
