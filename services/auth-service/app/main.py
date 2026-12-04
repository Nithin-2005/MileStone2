"""auth-service: registration, login, JWT issue/validation, roles (CUSTOMER, ADMIN)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import secrets
import time
import uuid
from datetime import datetime, timezone

import jwt
from fastapi import BackgroundTasks, Depends, Request
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import DateTime, String, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from .core import ApiError, create_app, get_correlation_id, health_response, log_event
from .db import Base, SessionLocal, db_healthy, get_db, init_db
from .events import publisher

JWT_SECRET = os.environ["JWT_SECRET"]
JWT_ALGORITHM = "HS256"
JWT_ISSUER = "bank-auth-service"
JWT_TTL_SECONDS = int(os.getenv("JWT_TTL_SECONDS", "3600"))
PBKDF2_ITERATIONS = 210_000

log = logging.getLogger("auth")


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(200))
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(20), default="CUSTOMER")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


# --------------------------------------------------------------------------- password hashing (PBKDF2-SHA256)
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, iterations, salt_b64, digest_b64 = stored.split("$")
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), base64.b64decode(salt_b64), int(iterations))
        return hmac.compare_digest(digest, base64.b64decode(digest_b64))
    except Exception:  # noqa: BLE001
        return False


def issue_token(user: User) -> str:
    now = int(time.time())
    claims = {"sub": user.id, "email": user.email, "role": user.role, "iat": now, "exp": now + JWT_TTL_SECONDS,
              "iss": JWT_ISSUER, "jti": str(uuid.uuid4())}
    return jwt.encode(claims, JWT_SECRET, algorithm=JWT_ALGORITHM)


def decode_token(token: str) -> dict:
    try:
        return jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM], issuer=JWT_ISSUER,
                          options={"require": ["exp", "sub", "role"]})
    except jwt.ExpiredSignatureError:
        raise ApiError(401, "TOKEN_EXPIRED", "The access token has expired. Please log in again.")
    except jwt.PyJWTError:
        raise ApiError(401, "INVALID_TOKEN", "The access token is invalid.")


# --------------------------------------------------------------------------- app
app = create_app("auth-service", version="1.0.0")


def seed_admin() -> None:
    email, password = os.getenv("ADMIN_EMAIL"), os.getenv("ADMIN_PASSWORD")
    if not email or not password:
        log.warning("ADMIN_EMAIL/ADMIN_PASSWORD not set; no admin user seeded")
        return
    with SessionLocal() as db:
        if db.scalar(select(User).where(User.email == email.lower())):
            return
        db.add(User(email=email.lower(), full_name="Bank Administrator", password_hash=hash_password(password), role="ADMIN"))
        try:
            db.commit()
            log_event(log, "admin_seeded", email=email.lower())
        except IntegrityError:
            db.rollback()


@app.on_event("startup")
def startup() -> None:
    init_db()
    seed_admin()


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(min_length=2, max_length=200)


class LoginRequest(BaseModel):
    # plain string: deliverability rules belong to registration; the seeded admin may use
    # a special-use domain such as bank.local that strict email validation rejects
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=128)


@app.get("/health")
def health():
    return health_response({"database": "up" if db_healthy() else "down",
                            "message_broker": "connected" if publisher.is_connected() else "idle"},
                           critical=("database",))


@app.post("/auth/register", status_code=201)
def register(req: RegisterRequest, db: Session = Depends(get_db)):
    user = User(email=req.email.lower(), full_name=req.full_name.strip(), password_hash=hash_password(req.password),
                role="CUSTOMER")  # self-registration never grants ADMIN
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ApiError(409, "EMAIL_ALREADY_REGISTERED", "An account with this email already exists.")
    log_event(log, "user_registered", user_id=user.id)
    return {"user_id": user.id, "email": user.email, "full_name": user.full_name, "role": user.role}


def _publish_login(user_id: str, email: str, correlation_id: str) -> None:
    event_id = str(uuid.uuid4())
    publisher.publish("user.login", {"event_id": event_id, "event_type": "user.login", "user_id": user_id,
                                     "occurred_at": datetime.now(timezone.utc).isoformat()},
                      correlation_id=correlation_id, message_id=event_id)


@app.post("/auth/login")
def login(req: LoginRequest, background: BackgroundTasks, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == req.email.lower()))
    if not user or not verify_password(req.password, user.password_hash):
        log_event(log, "login_failed", logging.WARNING)
        raise ApiError(401, "INVALID_CREDENTIALS", "Email or password is incorrect.")
    user.last_login_at = datetime.now(timezone.utc)
    db.commit()
    token = issue_token(user)
    log_event(log, "login_succeeded", user_id=user.id, role=user.role)
    # login event is published after the response is sent: login never waits for the broker
    background.add_task(_publish_login, user.id, user.email, get_correlation_id())
    return {"access_token": token, "token_type": "Bearer", "expires_in": JWT_TTL_SECONDS,
            "user_id": user.id, "role": user.role}


def _bearer(request: Request) -> str:
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        raise ApiError(401, "UNAUTHORIZED", "Missing bearer token.")
    return header[7:].strip()


@app.get("/auth/validate")
def validate(request: Request):
    """Used by the API gateway to validate a JWT."""
    claims = decode_token(_bearer(request))
    return {"valid": True, "user_id": claims["sub"], "role": claims["role"], "email": claims.get("email"),
            "expires_at": claims["exp"]}


@app.get("/auth/me")
def me(request: Request, db: Session = Depends(get_db)):
    claims = decode_token(_bearer(request))
    user = db.get(User, claims["sub"])
    if not user:
        raise ApiError(404, "USER_NOT_FOUND", "User no longer exists.")
    return {"user_id": user.id, "email": user.email, "full_name": user.full_name, "role": user.role,
            "created_at": user.created_at, "last_login_at": user.last_login_at}
