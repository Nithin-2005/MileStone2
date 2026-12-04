"""account-service: open accounts, view balance, list accounts.

The account database is the single source of truth for balances. Balance changes
are applied through one internal endpoint that is atomic (one DB transaction with
row locks) and idempotent (keyed by operation_id).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal, Optional

from fastapi import Depends
from pydantic import BaseModel, Field
from sqlalchemy import JSON, DateTime, Numeric, String, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from .core import (ApiError, CurrentUser, create_app, current_user, health_response, internal_request, log_event,
                   raise_for_upstream)
from .db import Base, db_healthy, get_db, init_db

CUSTOMER_SERVICE_URL = os.getenv("CUSTOMER_SERVICE_URL", "http://customer-service:8000")
CURRENCY = "INR"
CENT = Decimal("0.01")

log = logging.getLogger("account")


class Account(Base):
    __tablename__ = "accounts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    account_number: Mapped[str] = mapped_column(String(20), unique=True, index=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    customer_id: Mapped[str] = mapped_column(String(36))
    account_type: Mapped[str] = mapped_column(String(20))
    currency: Mapped[str] = mapped_column(String(3), default=CURRENCY)
    balance: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0.00"))
    status: Mapped[str] = mapped_column(String(20), default="ACTIVE")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class BalanceOperation(Base):
    """Idempotency record: one row per applied balance operation."""
    __tablename__ = "balance_operations"
    operation_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    op_type: Mapped[str] = mapped_column(String(20))
    request_hash: Mapped[str] = mapped_column(String(64))
    result: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


def money(value: Decimal) -> str:
    return str(Decimal(value).quantize(CENT))


def to_dict(a: Account) -> dict:
    return {"account_id": a.id, "account_number": a.account_number, "account_type": a.account_type,
            "currency": a.currency, "balance": money(a.balance), "status": a.status, "created_at": a.created_at}


def new_account_number() -> str:
    # 11 digits starting with 3: cannot be confused with 10-digit phone numbers,
    # 12-digit Aadhaar IDs or 13-19 digit card numbers by the AI PII masker.
    return "3" + "".join(str(secrets.randbelow(10)) for _ in range(10))


def find_account(db: Session, id_or_number: str, lock: bool = False) -> Optional[Account]:
    stmt = select(Account).where(or_(Account.id == id_or_number, Account.account_number == id_or_number))
    if lock:
        stmt = stmt.with_for_update()
    return db.scalar(stmt)


app = create_app("account-service", version="1.0.0")


@app.on_event("startup")
def startup() -> None:
    init_db()


@app.get("/health")
def health():
    return health_response({"database": "up" if db_healthy() else "down"}, critical=("database",))


class OpenAccountRequest(BaseModel):
    account_type: Literal["SAVINGS", "CURRENT"]


@app.post("/accounts", status_code=201)
def open_account(req: OpenAccountRequest, user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    # synchronous REST call (with timeout) to the owner of customer data
    resp = internal_request("GET", f"{CUSTOMER_SERVICE_URL}/internal/customers/by-user/{user.user_id}",
                            service="customer-service")
    if resp.status_code == 404:
        raise ApiError(400, "PROFILE_REQUIRED", "Create your customer profile (POST /customers) before opening an account.")
    raise_for_upstream(resp, "customer-service")
    customer = resp.json()
    if customer.get("kyc_status") == "REJECTED":
        raise ApiError(403, "KYC_REJECTED", "Accounts cannot be opened while KYC is rejected.")

    for _ in range(5):
        account = Account(account_number=new_account_number(), user_id=user.user_id,
                          customer_id=customer["customer_id"], account_type=req.account_type,
                          balance=Decimal("0.00"))
        db.add(account)
        try:
            db.commit()
            log_event(log, "account_opened", account_id=account.id, account_type=account.account_type)
            return to_dict(account)
        except IntegrityError:
            db.rollback()  # account number collision: try another
    raise ApiError(500, "ACCOUNT_NUMBER_GENERATION_FAILED", "Could not allocate an account number.")


@app.get("/accounts")
def list_accounts(all: bool = False, user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    stmt = select(Account).order_by(Account.created_at)
    if not (all and user.is_admin):
        stmt = stmt.where(Account.user_id == user.user_id)
    return {"items": [to_dict(a) for a in db.scalars(stmt)]}


@app.get("/accounts/{account_id}")
def get_account(account_id: str, user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    account = find_account(db, account_id)
    if not account:
        raise ApiError(404, "ACCOUNT_NOT_FOUND", "Account not found.")
    if account.user_id != user.user_id and not user.is_admin:
        log_event(log, "account_access_denied", logging.WARNING, account_id=account.id, caller=user.user_id)
        raise ApiError(403, "FORBIDDEN", "You can only access your own accounts.")
    return to_dict(account)


# --------------------------------------------------------------------------- internal (service-to-service)
def internal_dict(a: Account) -> dict:
    return {**to_dict(a), "user_id": a.user_id, "customer_id": a.customer_id}


@app.get("/internal/accounts")
def internal_list(user_id: str, db: Session = Depends(get_db)):
    return {"items": [internal_dict(a) for a in db.scalars(select(Account).where(Account.user_id == user_id))]}


@app.get("/internal/accounts/{account_id}")
def internal_get(account_id: str, db: Session = Depends(get_db)):
    account = find_account(db, account_id)
    if not account:
        raise ApiError(404, "ACCOUNT_NOT_FOUND", "Account not found.")
    return internal_dict(account)


class OperationRequest(BaseModel):
    operation_id: str = Field(min_length=1, max_length=64)
    type: Literal["DEPOSIT", "WITHDRAWAL", "TRANSFER"]
    account_id: str
    to_account_id: Optional[str] = None
    amount: Decimal = Field(gt=0, max_digits=14, decimal_places=2)


@app.post("/internal/balance-operations")
def apply_operation(req: OperationRequest, db: Session = Depends(get_db)):
    """Apply a deposit, withdrawal or transfer atomically.

    * all affected rows are locked (SELECT ... FOR UPDATE, in a stable order to avoid deadlocks);
    * both legs of a transfer are committed in ONE database transaction;
    * operation_id is the idempotency key: replaying it returns the original result
      and never moves money twice.
    """
    request_hash = hashlib.sha256(json.dumps(req.model_dump(mode="json"), sort_keys=True).encode()).hexdigest()

    def replay(op: BalanceOperation) -> dict:
        if op.request_hash != request_hash:
            raise ApiError(409, "IDEMPOTENCY_KEY_REUSED",
                           "This request ID was already used for a different operation.")
        log_event(log, "operation_replayed", operation_id=op.operation_id)
        return {**op.result, "replayed": True}

    existing = db.get(BalanceOperation, req.operation_id)
    if existing:
        return replay(existing)

    ids = [req.account_id] + ([req.to_account_id] if req.type == "TRANSFER" else [])
    if req.type == "TRANSFER":
        if not req.to_account_id:
            raise ApiError(400, "DESTINATION_REQUIRED", "A transfer needs a destination account.")
        if req.to_account_id == req.account_id:
            raise ApiError(400, "SAME_ACCOUNT", "Source and destination accounts must be different.")
    rows = db.scalars(select(Account).where(Account.id.in_(ids)).order_by(Account.id).with_for_update()).all()
    accounts = {a.id: a for a in rows}
    for account_id in ids:
        if account_id not in accounts:
            raise ApiError(404, "ACCOUNT_NOT_FOUND", f"Account {account_id} not found.")
        if accounts[account_id].status != "ACTIVE":
            raise ApiError(409, "ACCOUNT_INACTIVE", "Account is not active.")

    now = datetime.now(timezone.utc)
    source = accounts[req.account_id]
    amount = req.amount.quantize(CENT)
    result: dict = {"operation_id": req.operation_id, "type": req.type, "amount": money(amount),
                    "currency": source.currency, "applied_at": now.isoformat()}
    if req.type == "DEPOSIT":
        source.balance = source.balance + amount
    else:
        if source.balance < amount:
            raise ApiError(422, "INSUFFICIENT_FUNDS",
                           f"Insufficient funds: available balance is {money(source.balance)} {source.currency}, "
                           f"requested {money(amount)} {source.currency}.")
        source.balance = source.balance - amount
    source.updated_at = now
    result["account_id"] = source.id
    result["account_number"] = source.account_number
    result["user_id"] = source.user_id
    result["balance_after"] = money(source.balance)
    if req.type == "TRANSFER":
        dest = accounts[req.to_account_id]
        dest.balance = dest.balance + amount
        dest.updated_at = now
        result.update({"to_account_id": dest.id, "to_account_number": dest.account_number,
                       "to_user_id": dest.user_id, "to_balance_after": money(dest.balance)})

    db.add(BalanceOperation(operation_id=req.operation_id, op_type=req.type, request_hash=request_hash, result=result))
    try:
        db.commit()
    except IntegrityError:
        # a concurrent request with the same operation_id won the race; ours is rolled back
        db.rollback()
        return replay(db.get(BalanceOperation, req.operation_id))
    log_event(log, "operation_applied", operation_id=req.operation_id, type=req.type, amount=money(amount))
    return {**result, "replayed": False}
