#!/usr/bin/env python3
"""Exports evidence from the running system into docs/evidence/ (as ADMIN, via the gateway):
audit-log sample, token usage / cost summary, vector DB statistics, ingestion runs,
system health and the effective AI configuration.

    python scripts/export_evidence.py
Python standard library only. Audit rows contain masked text only.
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from smoke_test import read_env  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "evidence"
BASE = f"http://localhost:{read_env('GATEWAY_PORT') or 8080}"


def call(method: str, path: str, token: str | None = None, body: dict | None = None):
    req = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body else None)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as err:
        return json.loads(err.read() or b"null")


def main() -> int:
    login = call("POST", "/auth/login", body={"email": read_env("ADMIN_EMAIL") or "admin@bank.local",
                                              "password": read_env("ADMIN_PASSWORD")})
    token = (login or {}).get("access_token")
    if not token:
        print("admin login failed", login)
        return 1
    OUT.mkdir(parents=True, exist_ok=True)
    exports = {
        "audit-log-sample.json": "/ai/audit?limit=25",
        "token-usage-and-cost.json": "/ai/usage",
        "vector-db-stats.json": "/ai/vector-stats",
        "ingestion-runs.json": "/ai/ingestion-runs?limit=5",
        "ai-config.json": "/ai/config",
        "system-health.json": "/health/all",
        "prompt-templates.json": "/ai/prompts",
    }
    for name, path in exports.items():
        data = call("GET", path, token)
        (OUT / name).write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
        print(f"wrote docs/evidence/{name}")
    raw = (OUT / "audit-log-sample.json").read_text(encoding="utf-8")
    if "4111 1111 1111 1111" in raw or "4111111111111111" in raw:
        print("WARNING: unmasked card number found in audit sample")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
