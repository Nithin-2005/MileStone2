"""Cross-cutting concerns: JSON logging, correlation IDs, structured errors,
caller identity and resilient service-to-service HTTP.

Each microservice keeps its OWN copy of this module (no shared code library),
so services can evolve and be deployed independently.
"""
from __future__ import annotations

import contextvars
import hmac
import json
import logging
import os
import re
import sys
import time
import uuid
from typing import Any, Optional

import httpx
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

SERVICE_NAME = os.getenv("SERVICE_NAME", "service")
INTERNAL_TOKEN = os.getenv("INTERNAL_SERVICE_TOKEN", "")
HTTP_TIMEOUT_SECONDS = float(os.getenv("HTTP_TIMEOUT_SECONDS", "5"))

correlation_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("correlation_id", default="-")
_CID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,100}$")

logger = logging.getLogger(SERVICE_NAME)
access_logger = logging.getLogger(f"{SERVICE_NAME}.access")


def get_correlation_id() -> str:
    return correlation_id_var.get()


# --------------------------------------------------------------------------- logging
class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data: dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + f".{int(record.msecs):03d}Z",
            "level": record.levelname,
            "service": SERVICE_NAME,
            "correlation_id": correlation_id_var.get(),
            "logger": record.name,
            "message": record.getMessage(),
        }
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            data.update(fields)
        if record.exc_info:
            data["exception"] = self.formatException(record.exc_info)
        return json.dumps(data, default=str)


def setup_logging() -> None:
    root = logging.getLogger()
    root.handlers.clear()
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root.addHandler(handler)
    root.setLevel(os.getenv("LOG_LEVEL", "INFO"))
    logging.getLogger("uvicorn.access").disabled = True  # replaced by our access log with correlation id
    for name in ("uvicorn", "uvicorn.error"):
        lg = logging.getLogger(name)
        lg.handlers.clear()
        lg.propagate = True
    for noisy in ("pika", "httpx", "httpcore", "azure", "urllib3", "openai"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def log_event(lg: logging.Logger, message: str, level: int = logging.INFO, **fields: Any) -> None:
    lg.log(level, message, extra={"fields": fields})


# --------------------------------------------------------------------------- errors
class ApiError(Exception):
    """An error that is rendered as a structured JSON response."""

    def __init__(self, status_code: int, code: str, message: str, details: Any = None,
                 headers: Optional[dict[str, str]] = None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details
        self.headers = headers


def error_response(status_code: int, code: str, message: str, details: Any = None,
                   headers: Optional[dict[str, str]] = None) -> JSONResponse:
    body: dict[str, Any] = {"error": {"code": code, "message": message, "correlation_id": get_correlation_id()}}
    if details is not None:
        body["error"]["details"] = details
    return JSONResponse(status_code=status_code, content=body, headers=headers)


_HTTP_CODES = {400: "BAD_REQUEST", 401: "UNAUTHORIZED", 403: "FORBIDDEN", 404: "NOT_FOUND",
               405: "METHOD_NOT_ALLOWED", 409: "CONFLICT", 413: "PAYLOAD_TOO_LARGE", 429: "RATE_LIMITED"}


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError):
        return error_response(exc.status_code, exc.code, exc.message, exc.details, exc.headers)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException):
        return error_response(exc.status_code, _HTTP_CODES.get(exc.status_code, "HTTP_ERROR"), str(exc.detail))

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError):
        details = [{"field": ".".join(str(p) for p in e.get("loc", [])), "message": e.get("msg")} for e in exc.errors()]
        return error_response(422, "VALIDATION_ERROR", "Request validation failed.", details)


# --------------------------------------------------------------------------- middleware
class CorrelationMiddleware:
    """Pure ASGI middleware.

    * reads or creates the X-Correlation-ID and stores it in a context variable,
      so every log line written while serving the request carries it;
    * echoes the ID back in the response;
    * (backend services) rejects calls that do not carry the internal service token,
      so nothing can bypass the API gateway's authentication;
    * converts unexpected exceptions into a structured JSON 500.
    """

    def __init__(self, app, require_internal_token: bool = True, open_paths: tuple[str, ...] = ("/health",)):
        self.app = app
        self.require_internal_token = require_internal_token
        self.open_paths = open_paths

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        cid = headers.get("x-correlation-id", "")
        if not _CID_RE.match(cid):
            cid = str(uuid.uuid4())
        token = correlation_id_var.set(cid)
        path = scope.get("path", "")
        started = time.perf_counter()
        state = {"status": 500, "started": False}

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                state["status"] = message["status"]
                state["started"] = True
                message["headers"] = list(message.get("headers", [])) + [(b"x-correlation-id", cid.encode("latin-1"))]
            await send(message)

        try:
            if self.require_internal_token and not path.startswith(self.open_paths):
                supplied = headers.get("x-internal-token", "")
                if not INTERNAL_TOKEN or not hmac.compare_digest(supplied, INTERNAL_TOKEN):
                    resp = error_response(401, "UNTRUSTED_CALLER",
                                          "Requests must come through the API gateway or a trusted internal service.")
                    await resp(scope, receive, send_wrapper)
                    return
            await self.app(scope, receive, send_wrapper)
        except Exception:  # noqa: BLE001
            logger.exception("unhandled_error")
            if not state["started"]:
                resp = error_response(500, "INTERNAL_ERROR", "An unexpected error occurred.")
                await resp(scope, receive, send_wrapper)
        finally:
            if path != "/health":
                log_event(access_logger, "http_request", method=scope.get("method"), path=path,
                          status=state["status"], duration_ms=round((time.perf_counter() - started) * 1000, 1))
            correlation_id_var.reset(token)


def create_app(title: str, require_internal_token: bool = True, **kwargs) -> FastAPI:
    setup_logging()
    app = FastAPI(title=title, **kwargs)
    install_error_handlers(app)
    app.add_middleware(CorrelationMiddleware, require_internal_token=require_internal_token)
    return app


# --------------------------------------------------------------------------- caller identity
class CurrentUser(BaseModel):
    user_id: str
    role: str
    email: Optional[str] = None

    @property
    def is_admin(self) -> bool:
        return self.role == "ADMIN"


def current_user(request: Request) -> CurrentUser:
    """Identity is established by the API gateway after JWT validation and forwarded
    in trusted headers (only accepted together with the internal service token)."""
    uid = request.headers.get("x-user-id")
    role = request.headers.get("x-user-role")
    if not uid or not role:
        raise ApiError(401, "UNAUTHORIZED", "Authentication required.")
    return CurrentUser(user_id=uid, role=role, email=request.headers.get("x-user-email"))


def require_admin(user: CurrentUser = Depends(current_user)) -> CurrentUser:
    if not user.is_admin:
        raise ApiError(403, "FORBIDDEN", "This operation requires the ADMIN role.")
    return user


# --------------------------------------------------------------------------- service-to-service HTTP
def internal_request(method: str, url: str, *, service: str, timeout: Optional[float] = None,
                     **kwargs: Any) -> httpx.Response:
    """REST call to another service with a timeout, correlation-id propagation and
    clear error mapping (504 on timeout, 503 when unreachable)."""
    headers = {"X-Correlation-ID": get_correlation_id(), "X-Internal-Token": INTERNAL_TOKEN}
    headers.update(kwargs.pop("headers", None) or {})
    try:
        with httpx.Client(timeout=timeout or HTTP_TIMEOUT_SECONDS) as client:
            return client.request(method, url, headers=headers, **kwargs)
    except httpx.TimeoutException:
        log_event(logger, "upstream_timeout", logging.WARNING, upstream=service, url=url)
        raise ApiError(504, "UPSTREAM_TIMEOUT", f"{service} did not respond in time.")
    except httpx.HTTPError as exc:
        log_event(logger, "upstream_unavailable", logging.WARNING, upstream=service, url=url, error=str(exc))
        raise ApiError(503, "UPSTREAM_UNAVAILABLE", f"{service} is currently unavailable.")


def raise_for_upstream(resp: httpx.Response, service: str) -> None:
    """Propagate a downstream structured error unchanged (status, code, message)."""
    if resp.status_code < 400:
        return
    try:
        err = resp.json()["error"]
        raise ApiError(resp.status_code, err.get("code", "UPSTREAM_ERROR"), err.get("message", ""), err.get("details"))
    except (ValueError, KeyError, TypeError):
        raise ApiError(502, "BAD_UPSTREAM_RESPONSE", f"{service} returned an unexpected response ({resp.status_code}).")


def health_response(checks: dict[str, Any], critical: tuple[str, ...] = ()) -> JSONResponse:
    """Structured /health body. Returns 503 when a critical dependency is down."""
    ok = all(checks.get(name) in (True, "up") for name in critical)
    body = {"service": SERVICE_NAME, "status": "UP" if ok else "DOWN", "checks": checks,
            "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    return JSONResponse(status_code=200 if ok else 503, content=body)
