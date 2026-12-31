#!/usr/bin/env python3
"""Simple read/load smoke test for a running AGROVA instance.

Example:
    python scripts/load_smoke.py --base-url http://127.0.0.1:8000 \
        --username demo --password agrova-demo-2026 --requests 100

The script logs in, then alternates a read-only dashboard call with field/list
calls. It reports requests, failures and requests/second. It is a smoke test,
not a formal load test.
"""
from __future__ import annotations

import argparse
import time
from urllib.parse import urljoin

import httpx


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--username", default="demo")
    parser.add_argument("--password", default="agrova-demo-2026")
    parser.add_argument("--requests", type=int, default=100)
    parser.add_argument("--timeout", type=float, default=10.0)
    args = parser.parse_args()

    with httpx.Client(base_url=args.base_url, timeout=args.timeout) as client:
        login = client.post("/api/auth/login", json={"username": args.username, "password": args.password})
        if login.status_code != 200:
            print(f"login failed: {login.status_code} {login.text[:300]}")
            return 2
        token = login.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        farms = client.get("/api/farms", headers=headers).json()
        if not farms:
            print("no farms; load smoke has nothing to read")
            return 2
        farm_id = farms[0]["id"]
        fields = client.get(f"/api/farms/{farm_id}/fields", headers=headers).json()
        field_id = fields[0]["id"] if fields else None

        start = time.perf_counter()
        failures = 0
        for i in range(args.requests):
            try:
                if i % 3 == 0 and field_id:
                    client.get(f"/api/fields/{field_id}/recommendations", headers=headers)
                elif i % 3 == 1:
                    client.get("/api/farms", headers=headers)
                else:
                    client.get("/api/health")
            except httpx.HTTPError:
                failures += 1
        elapsed = time.perf_counter() - start
        print(f"requests={args.requests} failures={failures} elapsed_s={elapsed:.2f} rps={args.requests / max(elapsed, 1e-9):.1f}")
        return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())