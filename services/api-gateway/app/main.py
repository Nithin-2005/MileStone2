"""api-gateway: the single entry point.

* routes requests to the owning microservice;
* validates the JWT with auth-service (results cached briefly) and forwards the
  caller identity in trusted headers together with the internal service token;
* strips any identity headers a client tries to inject;
* rate limits per user (or per IP for anonymous calls);
* creates/propagates the X-Correlation-ID;
* serves a small web UI at /.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import time
from collections import defaultdict, deque
from pathlib import Path

import httpx
from fastapi import Request
from fastapi.responses import FileResponse, JSONResponse, Response

from .core import INTERNAL_TOKEN, ApiError, create_app, get_correlation_id, log_event

SERVICES = {
    "auth": os.getenv("AUTH_SERVICE_URL", "http://auth-service:8000"),
    "customer": os.getenv("CUSTOMER_SERVICE_URL", "http://customer-service:8000"),
    "account": os.getenv("ACCOUNT_SERVICE_URL", "http://account-service:8000"),
    "transaction": os.getenv("TRANSACTION_SERVICE_URL", "http://transaction-service:8000"),
    "notification": os.getenv("NOTIFICATION_SERVICE_URL", "http://notification-service:8000"),
    "document": os.getenv("DOCUMENT_SERVICE_URL", "http://document-service:8000"),
    "ai": os.getenv("AI_SERVICE_URL", "http://ai-assistant-service:8000"),
}
ROUTES: list[tuple[re.Pattern, str]] = [
    (re.compile(r"^/auth(/|$)"), "auth"),
    (re.compile(r"^/customers(/|$)"), "customer"),
    (re.compile(r"^/accounts/[^/]+/statement/?$"), "transaction"),
    (re.compile(r"^/accounts(/|$)"), "account"),
    (re.compile(r"^/transactions(/|$)"), "transaction"),
    (re.compile(r"^/notifications(/|$)"), "notification"),
    (re.compile(r"^/documents(/|$)"), "document"),
    (re.compile(r"^/ai(/|$)"), "ai"),
]
PUBLIC_ENDPOINTS = {("POST", "/auth/register"), ("POST", "/auth/login")}
UPSTREAM_TIMEOUT = float(os.getenv("UPSTREAM_TIMEOUT_SECONDS", "15"))
AI_UPSTREAM_TIMEOUT = float(os.getenv("AI_UPSTREAM_TIMEOUT_SECONDS", "300"))
RATE_LIMIT_PER_MINUTE = int(os.getenv("GATEWAY_RATE_LIMIT_PER_MINUTE", "120"))
TOKEN_CACHE_SECONDS = 30
HOP_BY_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
              "transfer-encoding", "upgrade", "host", "content-length", "x-internal-token", "x-correlation-id"}
RESPONSE_HEADERS = {"content-type", "content-disposition", "retry-after", "x-ratelimit-remaining"}
STATIC_DIR = Path(__file__).parent / "static"

log = logging.getLogger("gateway")
app = create_app("api-gateway", require_internal_token=False, version="1.0.0", docs_url=None, redoc_url=None)
_client: httpx.AsyncClient | None = None
_token_cache: dict[str, tuple[float, dict]] = {}
_windows: dict[str, deque] = defaultdict(deque)


@app.on_event("startup")
async def startup() -> None:
    global _client
    _client = httpx.AsyncClient()


@app.on_event("shutdown")
async def shutdown() -> None:
    if _client:
        await _client.aclose()


def base_headers() -> dict[str, str]:
    return {"X-Correlation-ID": get_correlation_id(), "X-Internal-Token": INTERNAL_TOKEN}


# --------------------------------------------------------------------------- rate limiting
def check_rate_limit(key: str) -> int:
    now = time.monotonic()
    window = _windows[key]
    while window and now - window[0] > 60:
        window.popleft()
    if len(window) >= RATE_LIMIT_PER_MINUTE:
        retry = int(60 - (now - window[0])) + 1
        log_event(log, "rate_limited", logging.WARNING, key=key)
        raise ApiError(429, "RATE_LIMITED", f"Too many requests: limit is {RATE_LIMIT_PER_MINUTE} per minute.",
                       headers={"Retry-After": str(retry)})
    window.append(now)
    return RATE_LIMIT_PER_MINUTE - len(window)


# --------------------------------------------------------------------------- authentication
async def authenticate(request: Request) -> dict:
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer ") or not header[7:].strip():
        raise ApiError(401, "UNAUTHORIZED", "Missing or malformed Authorization header (expected 'Bearer <token>').")
    key = hashlib.sha256(header[7:].strip().encode()).hexdigest()
    cached = _token_cache.get(key)
    if cached and cached[0] > time.time():
        return cached[1]
    try:
        resp = await _client.get(f"{SERVICES['auth']}/auth/validate", timeout=5,
                                 headers={**base_headers(), "Authorization": header})
    except httpx.TimeoutException:
        raise ApiError(504, "UPSTREAM_TIMEOUT", "auth-service did not respond in time.")
    except httpx.HTTPError:
        raise ApiError(503, "UPSTREAM_UNAVAILABLE", "auth-service is unavailable.")
    if resp.status_code == 401:
        err = resp.json().get("error", {})
        raise ApiError(401, err.get("code", "UNAUTHORIZED"), err.get("message", "Invalid token."))
    if resp.status_code != 200:
        raise ApiError(502, "BAD_UPSTREAM_RESPONSE", "Token validation failed.")
    identity = resp.json()
    _token_cache[key] = (min(time.time() + TOKEN_CACHE_SECONDS, identity.get("expires_at", 0)), identity)
    if len(_token_cache) > 10_000:
        _token_cache.clear()
    return identity


# --------------------------------------------------------------------------- health & UI
@app.get("/health")
async def health():
    return {"service": "api-gateway", "status": "UP", "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}


@app.get("/health/all")
async def health_all():
    async def probe(name: str, url: str):
        try:
            r = await _client.get(f"{url}/health", timeout=5, headers=base_headers())
            return name, {"status": r.json().get("status", "UNKNOWN"), "checks": r.json().get("checks", {})}
        except Exception as exc:  # noqa: BLE001
            return name, {"status": "DOWN", "error": type(exc).__name__}

    results = dict(await asyncio.gather(*(probe(n, u) for n, u in SERVICES.items())))
    overall = "UP" if all(v["status"] == "UP" for v in results.values()) else "DEGRADED"
    return {"gateway": "UP", "overall": overall, "services": results}


@app.get("/", include_in_schema=False)
async def ui():
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


ASSETS = {"app.js": "application/javascript", "app.css": "text/css"}


@app.get("/assets/{name}", include_in_schema=False)
async def assets(name: str):
    if name not in ASSETS:
        raise ApiError(404, "NOT_FOUND", "Asset not found.")
    return FileResponse(STATIC_DIR / name, media_type=ASSETS[name], headers={"Cache-Control": "no-cache"})


# --------------------------------------------------------------------------- reverse proxy
@app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def proxy(path: str, request: Request):
    full_path = "/" + path
    if full_path.startswith("/internal") or "/internal/" in full_path:
        raise ApiError(404, "NOT_FOUND", "Route not found.")
    target = next((svc for pattern, svc in ROUTES if pattern.match(full_path)), None)
    if target is None:
        raise ApiError(404, "NOT_FOUND", f"No route for {full_path}.")

    headers = {k: v for k, v in request.headers.items()
               if k.lower() not in HOP_BY_HOP and not k.lower().startswith("x-user-")}
    headers.update(base_headers())
    if (request.method, full_path.rstrip("/")) in PUBLIC_ENDPOINTS:
        rate_key = f"ip:{request.client.host if request.client else 'unknown'}"
    else:
        identity = await authenticate(request)
        headers.update({"X-User-Id": identity["user_id"], "X-User-Role": identity["role"],
                        "X-User-Email": identity.get("email") or ""})
        rate_key = f"user:{identity['user_id']}"
    remaining = check_rate_limit(rate_key)

    timeout = AI_UPSTREAM_TIMEOUT if target == "ai" else UPSTREAM_TIMEOUT
    try:
        upstream = await _client.request(request.method, f"{SERVICES[target]}{full_path}",
                                         params=request.query_params, content=await request.body(),
                                         headers=headers, timeout=timeout)
    except httpx.TimeoutException:
        log_event(log, "upstream_timeout", logging.WARNING, upstream=target, path=full_path)
        raise ApiError(504, "UPSTREAM_TIMEOUT", f"{target}-service did not respond within {timeout:.0f}s.")
    except httpx.HTTPError:
        log_event(log, "upstream_unavailable", logging.WARNING, upstream=target, path=full_path)
        raise ApiError(503, "UPSTREAM_UNAVAILABLE", f"{target}-service is unavailable.")

    out_headers = {k: v for k, v in upstream.headers.items() if k.lower() in RESPONSE_HEADERS}
    out_headers["X-RateLimit-Remaining"] = str(remaining)
    return Response(content=upstream.content, status_code=upstream.status_code, headers=out_headers)
