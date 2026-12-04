"""transaction-service: deposit, withdraw, transfer, statement.

* Balances live in account-service; this service owns the transaction ledger.
* Every money movement carries a request_id (idempotency key). Replaying the same
  request_id returns the original result and never debits twice:
    - here, via the idempotency_records table;
    - in account-service, via balance_operations keyed by the same id.
* Transfer completion is published as an event through a transactional OUTBOX:
  the event row is written in the same DB transaction as the ledger rows and a
  background relay publishes it to RabbitMQ. The transfer API never waits for
  notification-service, and no event is lost if the broker is briefly down.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
import uuid
from datetime import date, datetime, time as dtime, timedelta, timezone
from decimal import Decimal
from typing import Optional

from fastapi import Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import JSON, BigInteger, DateTime, Numeric, String, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from .core import (ApiError, CurrentUser, correlation_id_var, create_app, current_user, get_correlation_id,
                   health_response, internal_request, log_event, raise_for_upstream)
from .db import Base, SessionLocal, db_healthy, get_db, init_db
from .events import publisher

ACCOUNT_SERVICE_URL = os.getenv("ACCOUNT_SERVICE_URL", "http://account-service:8000")
OUTBOX_POLL_SECONDS = float(os.getenv("OUTBOX_POLL_SECONDS", "2"))
CENT = Decimal("0.01")

log = logging.getLogger("transaction")


class LedgerEntry(Base):
    __tablename__ = "ledger_entries"
    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    transaction_id: Mapped[str] = mapped_column(String(36), unique=True, default=lambda: str(uuid.uuid4()))
    request_id: Mapped[str] = mapped_column(String(64), index=True)
    transfer_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    account_id: Mapped[str] = mapped_column(String(36), index=True)
    account_number: Mapped[str] = mapped_column(String(20))
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    type: Mapped[str] = mapped_column(String(20))          # DEPOSIT | WITHDRAWAL | TRANSFER_DEBIT | TRANSFER_CREDIT
    direction: Mapped[str] = mapped_column(String(6))      # CREDIT | DEBIT
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    balance_after: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    counterparty_account_number: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    description: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class IdempotencyRecord(Base):
    __tablename__ = "idempotency_records"
    request_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(36))
    kind: Mapped[str] = mapped_column(String(20))
    request_hash: Mapped[str] = mapped_column(String(64))
    response: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class OutboxEvent(Base):
    __tablename__ = "outbox_events"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    routing_key: Mapped[str] = mapped_column(String(100))
    payload: Mapped[dict] = mapped_column(JSON)
    correlation_id: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    attempts: Mapped[int] = mapped_column(default=0)


def money(v) -> str:
    return str(Decimal(v).quantize(CENT))


# --------------------------------------------------------------------------- outbox relay
_relay_state = {"running": False, "last_run": None, "pending": 0}


def relay_outbox_once() -> int:
    published = 0
    with SessionLocal() as db:
        pending = db.scalars(select(OutboxEvent).where(OutboxEvent.published_at.is_(None))
                             .order_by(OutboxEvent.created_at).limit(50)).all()
        _relay_state["pending"] = len(pending)
        for event in pending:
            token = correlation_id_var.set(event.correlation_id or "-")
            try:
                event.attempts += 1
                if publisher.publish(event.routing_key, event.payload, correlation_id=event.correlation_id,
                                     message_id=event.id):
                    event.published_at = datetime.now(timezone.utc)
                    published += 1
                db.commit()
            finally:
                correlation_id_var.reset(token)
            if event.published_at is None:
                break  # broker down: retry on the next poll, keep ordering
    return published


def relay_loop() -> None:
    _relay_state["running"] = True
    while True:
        try:
            relay_outbox_once()
            _relay_state["last_run"] = datetime.now(timezone.utc).isoformat()
        except Exception:  # noqa: BLE001
            log.exception("outbox_relay_error")
        time.sleep(OUTBOX_POLL_SECONDS)


app = create_app("transaction-service", version="1.0.0")


@app.on_event("startup")
def startup() -> None:
    init_db()
    threading.Thread(target=relay_loop, name="outbox-relay", daemon=True).start()


@app.get("/health")
def health():
    return health_response({"database": "up" if db_healthy() else "down",
                            "outbox_relay": "running" if _relay_state["running"] else "stopped",
                            "outbox_pending": _relay_state["pending"]}, critical=("database",))


# --------------------------------------------------------------------------- helpers
def get_account(ref: str) -> dict:
    resp = internal_request("GET", f"{ACCOUNT_SERVICE_URL}/internal/accounts/{ref}", service="account-service")
    raise_for_upstream(resp, "account-service")
    return resp.json()


def owned_account(ref: str, user: CurrentUser, allow_admin: bool = False) -> dict:
    account = get_account(ref)
    if account["user_id"] != user.user_id and not (allow_admin and user.is_admin):
        log_event(log, "account_access_denied", logging.WARNING, account_id=account["account_id"], caller=user.user_id)
        raise ApiError(403, "FORBIDDEN", "You can only operate on your own accounts.")
    return account


def request_hash(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def check_replay(db: Session, request_id: str, user: CurrentUser, rhash: str) -> Optional[dict]:
    rec = db.get(IdempotencyRecord, request_id)
    if not rec:
        return None
    if rec.user_id != user.user_id or rec.request_hash != rhash:
        raise ApiError(409, "IDEMPOTENCY_KEY_REUSED", "This request ID was already used for a different request.")
    log_event(log, "idempotent_replay", request_id=request_id, kind=rec.kind)
    return {**rec.response, "replayed": True}


def apply_balance_operation(request_id: str, op_type: str, account_id: str, amount: Decimal,
                            to_account_id: Optional[str] = None) -> dict:
    body = {"operation_id": request_id, "type": op_type, "account_id": account_id, "amount": money(amount)}
    if to_account_id:
        body["to_account_id"] = to_account_id
    resp = internal_request("POST", f"{ACCOUNT_SERVICE_URL}/internal/balance-operations", json=body,
                            service="account-service", timeout=10)
    raise_for_upstream(resp, "account-service")
    return resp.json()


def persist(db: Session, request_id: str, user: CurrentUser, kind: str, rhash: str, response: dict,
            entries: list[LedgerEntry], event: Optional[OutboxEvent] = None) -> dict:
    db.add(IdempotencyRecord(request_id=request_id, user_id=user.user_id, kind=kind, request_hash=rhash,
                             response=response))
    db.add_all(entries)
    if event is not None:
        db.add(event)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        replay = check_replay(db, request_id, user, rhash)
        if replay is None:
            raise
        return replay
    return {**response, "replayed": False}


# --------------------------------------------------------------------------- API
class CashRequest(BaseModel):
    account_id: str = Field(description="Account id or account number")
    amount: Decimal = Field(gt=0, le=Decimal("10000000"), decimal_places=2)
    request_id: Optional[str] = Field(default=None, min_length=8, max_length=64,
                                      description="Idempotency key; generated if omitted")
    description: str = Field(default="", max_length=200)


class TransferRequest(BaseModel):
    request_id: str = Field(min_length=8, max_length=64, description="Idempotency key (required)")
    from_account_id: str
    to_account_id: str = Field(description="Destination account id or account number")
    amount: Decimal = Field(gt=0, le=Decimal("10000000"), decimal_places=2)
    description: str = Field(default="", max_length=200)


def _cash(kind: str, req: CashRequest, user: CurrentUser, db: Session) -> dict:
    request_id = req.request_id or str(uuid.uuid4())
    rhash = request_hash({"kind": kind, "account": req.account_id, "amount": money(req.amount)})
    replay = check_replay(db, request_id, user, rhash)
    if replay:
        return replay
    account = owned_account(req.account_id, user)
    op = apply_balance_operation(request_id, kind, account["account_id"], req.amount)
    created = datetime.fromisoformat(op["applied_at"])
    entry = LedgerEntry(request_id=request_id, account_id=account["account_id"],
                        account_number=account["account_number"], user_id=user.user_id, type=kind,
                        direction="CREDIT" if kind == "DEPOSIT" else "DEBIT", amount=req.amount,
                        balance_after=Decimal(op["balance_after"]), description=req.description or kind.title(),
                        created_at=created)
    response = {"transaction_id": entry.transaction_id, "request_id": request_id, "type": kind,
                "status": "COMPLETED", "account_number": account["account_number"], "amount": money(req.amount),
                "currency": op["currency"], "balance_after": op["balance_after"], "created_at": op["applied_at"]}
    result = persist(db, request_id, user, kind, rhash, response, [entry])
    log_event(log, f"{kind.lower()}_completed", request_id=request_id, amount=money(req.amount))
    return result


@app.post("/transactions/deposit", status_code=201)
def deposit(req: CashRequest, user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    return _cash("DEPOSIT", req, user, db)


@app.post("/transactions/withdraw", status_code=201)
def withdraw(req: CashRequest, user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    return _cash("WITHDRAWAL", req, user, db)


@app.post("/transactions/transfer", status_code=201)
def transfer(req: TransferRequest, user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    rhash = request_hash({"kind": "TRANSFER", "from": req.from_account_id, "to": req.to_account_id,
                          "amount": money(req.amount)})
    replay = check_replay(db, req.request_id, user, rhash)
    if replay:
        return replay
    source = owned_account(req.from_account_id, user)
    dest = get_account(req.to_account_id)
    if dest["account_id"] == source["account_id"]:
        raise ApiError(400, "SAME_ACCOUNT", "Source and destination accounts must be different.")

    # One atomic, idempotent operation in account-service moves both balances.
    op = apply_balance_operation(req.request_id, "TRANSFER", source["account_id"], req.amount, dest["account_id"])
    created = datetime.fromisoformat(op["applied_at"])
    transfer_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"transfer:{req.request_id}"))
    desc = req.description or "Funds transfer"
    debit = LedgerEntry(request_id=req.request_id, transfer_id=transfer_id, account_id=source["account_id"],
                        account_number=source["account_number"], user_id=source["user_id"], type="TRANSFER_DEBIT",
                        direction="DEBIT", amount=req.amount, balance_after=Decimal(op["balance_after"]),
                        counterparty_account_number=dest["account_number"], description=desc, created_at=created)
    credit = LedgerEntry(request_id=req.request_id, transfer_id=transfer_id, account_id=dest["account_id"],
                         account_number=dest["account_number"], user_id=dest["user_id"], type="TRANSFER_CREDIT",
                         direction="CREDIT", amount=req.amount, balance_after=Decimal(op["to_balance_after"]),
                         counterparty_account_number=source["account_number"], description=desc, created_at=created)
    event_id = str(uuid.uuid4())
    event = OutboxEvent(id=event_id, routing_key="transfer.completed", correlation_id=get_correlation_id(), payload={
        "event_id": event_id, "event_type": "transfer.completed", "transfer_id": transfer_id,
        "request_id": req.request_id, "from_user_id": source["user_id"], "to_user_id": dest["user_id"],
        "from_account_number": source["account_number"], "to_account_number": dest["account_number"],
        "amount": money(req.amount), "currency": op["currency"], "occurred_at": op["applied_at"]})
    response = {"transfer_id": transfer_id, "request_id": req.request_id, "status": "COMPLETED",
                "from_account_number": source["account_number"], "to_account_number": dest["account_number"],
                "amount": money(req.amount), "currency": op["currency"], "from_balance_after": op["balance_after"],
                "created_at": op["applied_at"]}
    result = persist(db, req.request_id, user, "TRANSFER", rhash, response, [debit, credit], event)
    log_event(log, "transfer_completed", request_id=req.request_id, transfer_id=transfer_id,
              amount=money(req.amount), balance_op_replayed=op.get("replayed"))
    return result


def entry_dict(e: LedgerEntry) -> dict:
    return {"transaction_id": e.transaction_id, "date": e.created_at, "type": e.type, "direction": e.direction,
            "amount": money(e.amount), "running_balance": money(e.balance_after), "currency": e.currency,
            "counterparty_account_number": e.counterparty_account_number, "description": e.description,
            "request_id": e.request_id}


def query_entries(db: Session, account_id: str, start: Optional[date], end: Optional[date], limit: int):
    stmt = select(LedgerEntry).where(LedgerEntry.account_id == account_id)
    if start:
        stmt = stmt.where(LedgerEntry.created_at >= datetime.combine(start, dtime.min, tzinfo=timezone.utc))
    if end:
        stmt = stmt.where(LedgerEntry.created_at < datetime.combine(end + timedelta(days=1), dtime.min,
                                                                    tzinfo=timezone.utc))
    return db.scalars(stmt.order_by(LedgerEntry.created_at.desc(), LedgerEntry.seq.desc()).limit(limit)).all()


@app.get("/accounts/{account_id}/statement")
def get_statement(account_id: str,
                  from_date: Optional[date] = Query(default=None, alias="from"),
                  to_date: Optional[date] = Query(default=None, alias="to"),
                  limit: int = Query(default=200, ge=1, le=1000),
                  user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    if from_date and to_date and from_date > to_date:
        raise ApiError(400, "INVALID_DATE_RANGE", "'from' must be on or before 'to'.")
    account = owned_account(account_id, user, allow_admin=True)
    entries = query_entries(db, account["account_id"], from_date, to_date, limit)
    items = [entry_dict(e) for e in entries]  # newest first, each row carries its running balance
    opening = closing = None
    if entries:
        closing = money(entries[0].balance_after)
        oldest = entries[-1]
        signed = oldest.amount if oldest.direction == "CREDIT" else -oldest.amount
        opening = money(oldest.balance_after - signed)
    return {"account_id": account["account_id"], "account_number": account["account_number"],
            "currency": account["currency"], "from": from_date, "to": to_date, "opening_balance": opening,
            "closing_balance": closing, "current_balance": account["balance"], "count": len(items), "items": items}


# --------------------------------------------------------------------------- internal (used by ai-assistant tools)
@app.get("/internal/accounts/{account_id}/transactions")
def internal_recent(account_id: str, limit: int = Query(default=10, ge=1, le=50), db: Session = Depends(get_db)):
    """Ownership is validated by the caller (ai-assistant-service) before invoking this."""
    return {"items": [entry_dict(e) for e in query_entries(db, account_id, None, None, limit)]}
