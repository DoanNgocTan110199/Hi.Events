from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any


def request_json(
    base_url: str,
    path: str,
    api_key: str,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(
        f"{base_url.rstrip('/')}{path}",
        data=data,
        method="POST" if payload is not None else "GET",
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "X-GateHub-Key": api_key,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise SystemExit(f"GateHub returned HTTP {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise SystemExit(f"Cannot reach GateHub: {exc}") from exc


def main() -> int:
    parser = argparse.ArgumentParser(description="Simulate a tripod gate agent")
    parser.add_argument("--base-url", default=os.getenv("GATEHUB_URL", "http://localhost:8092"))
    parser.add_argument("--api-key", default=os.getenv("GATEHUB_API_KEY", ""))
    parser.add_argument("--gate", default="gate-01")
    subparsers = parser.add_subparsers(dest="command", required=True)

    scan = subparsers.add_parser("scan", help="Scan a QR/FaceID credential")
    scan.add_argument("credential")
    scan.add_argument("--type", default="qr", choices=["qr", "face", "card"])
    scan.add_argument("--snapshot-ref")

    manual = subparsers.add_parser("manual-open", help="Record a manual gate opening")
    manual.add_argument("--operator", required=True)
    manual.add_argument("--reason", required=True)
    manual.add_argument("--attendee-public-id")
    manual.add_argument("--snapshot-ref")

    subparsers.add_parser("passages", help="List recent passages")
    subparsers.add_parser("sync-check-ins", help="Send pending check-ins to Hi.Events")

    args = parser.parse_args()
    if args.command == "scan":
        result = request_json(
            args.base_url,
            f"/api/v1/gates/{args.gate}/scan",
            args.api_key,
            {
                "credential": args.credential,
                "credential_type": args.type,
                "snapshot_ref": args.snapshot_ref,
            },
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if result.get("decision") == "ALLOW":
            print("TRIPOD: OPEN")
            return 0
        print("TRIPOD: KEEP CLOSED")
        return 2

    if args.command == "manual-open":
        result = request_json(
            args.base_url,
            f"/api/v1/gates/{args.gate}/manual-open",
            args.api_key,
            {
                "operator": args.operator,
                "reason": args.reason,
                "attendee_public_id": args.attendee_public_id,
                "snapshot_ref": args.snapshot_ref,
            },
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        print("TRIPOD: OPEN (MANUAL)")
        return 0

    if args.command == "passages":
        result = request_json(args.base_url, "/api/v1/passages", args.api_key)
    else:
        result = request_json(
            args.base_url, "/api/v1/sync/hi-events/check-ins", args.api_key, {}
        )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
