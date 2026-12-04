#!/usr/bin/env python3
"""Upload the bank policy documents to Azure Blob Storage THROUGH document-service
(as ADMIN, via the API gateway) and then run RAG ingestion.

    python scripts/upload_sample_docs.py                 # the 5 base documents + ingestion
    python scripts/upload_sample_docs.py sample-docs/demo-upload/safe-deposit-locker-policy.pdf
Python standard library only.
"""
from __future__ import annotations

import json
import mimetypes
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from smoke_test import read_env  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
BASE = f"http://localhost:{read_env('GATEWAY_PORT') or 8080}"


def request(method: str, path: str, token: str | None = None, body: bytes | None = None,
            content_type: str = "application/json"):
    req = urllib.request.Request(BASE + path, data=body, method=method)
    req.add_header("Content-Type", content_type)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=600) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read() or b"null")


def multipart(path: Path) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    head = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{path.name}\"\r\n"
            f"Content-Type: {ctype}\r\n\r\n").encode()
    return head + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode(), f"multipart/form-data; boundary={boundary}"


def main() -> int:
    files = [Path(a) for a in sys.argv[1:]] or sorted(p for p in (ROOT / "sample-docs").iterdir() if p.is_file())
    status, body = request("POST", "/auth/login", body=json.dumps(
        {"email": read_env("ADMIN_EMAIL") or "admin@bank.local", "password": read_env("ADMIN_PASSWORD")}).encode())
    if status != 200:
        print("admin login failed:", body)
        return 1
    token = body["access_token"]
    for f in files:
        data, ctype = multipart(f)
        status, body = request("POST", "/documents", token, data, ctype)
        print(f"upload {f.name}: {status} {body.get('blob_path', body)}")
        if status != 201:
            return 1
    status, report = request("POST", "/ai/ingest", token, b"{}")
    print("ingestion:", status)
    if status != 200:
        print(json.dumps(report, indent=2))
        return 1
    for d in report["documents"]:
        print(f"  {d.get('document', d.get('blob_path'))}: {d['status']} pages={d.get('pages', '-')} "
              f"chunks={d.get('chunks', '-')}" + (f" error={d['error']}" if d.get("error") else ""))
    print(f"chunks added {report['chunks_added']}, total in collection {report['total_points_in_collection']}, "
          f"embedding tokens {report['embedding_usage']['embedding_tokens']}")
    return 0 if status == 200 else 1


if __name__ == "__main__":
    sys.exit(main())
