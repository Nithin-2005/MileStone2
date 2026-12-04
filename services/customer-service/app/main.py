"""customer-service: customer profile and KYC status."""
from __future__ import annotations

import logging
import uuid
from datetime import date, datetime, timezone
from typing import Literal, Optional

from fastapi import Depends
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import Date, DateTime, String, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from .core import ApiError, CurrentUser, create_app, current_user, health_response, log_event, require_admin
from .db import Base, db_healthy, get_db, init_db

log = logging.getLogger("customer")

KycStatus = Literal["PENDING", "VERIFIED", "REJECTED"]


class Customer(Base):
    __tablename__ = "customers"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id: Mapped[str] = mapped_column(String(36), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(200))
    email: Mapped[str] = mapped_column(String(255))
    phone: Mapped[str] = mapped_column(String(20))
    address: Mapped[str] = mapped_column(String(500), default="")
    date_of_birth: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    kyc_status: Mapped[str] = mapped_column(String(20), default="PENDING")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class CustomerCreate(BaseModel):
    full_name: str = Field(min_length=2, max_length=200)
    email: EmailStr
    phone: str = Field(pattern=r"^\+?[0-9 -]{7,20}$")
    address: str = Field(default="", max_length=500)
    date_of_birth: Optional[date] = None


class CustomerUpdate(BaseModel):
    full_name: Optional[str] = Field(default=None, min_length=2, max_length=200)
    phone: Optional[str] = Field(default=None, pattern=r"^\+?[0-9 -]{7,20}$")
    address: Optional[str] = Field(default=None, max_length=500)


class KycUpdate(BaseModel):
    kyc_status: KycStatus


def to_dict(c: Customer) -> dict:
    return {"customer_id": c.id, "user_id": c.user_id, "full_name": c.full_name, "email": c.email, "phone": c.phone,
            "address": c.address, "date_of_birth": c.date_of_birth, "kyc_status": c.kyc_status,
            "created_at": c.created_at, "updated_at": c.updated_at}


app = create_app("customer-service", version="1.0.0")


@app.on_event("startup")
def startup() -> None:
    init_db()


@app.get("/health")
def health():
    return health_response({"database": "up" if db_healthy() else "down"}, critical=("database",))


@app.post("/customers", status_code=201)
def create_profile(req: CustomerCreate, user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    customer = Customer(user_id=user.user_id, full_name=req.full_name.strip(), email=req.email.lower(),
                        phone=req.phone.strip(), address=req.address.strip(), date_of_birth=req.date_of_birth)
    db.add(customer)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ApiError(409, "PROFILE_EXISTS", "A customer profile already exists for this user.")
    log_event(log, "customer_created", customer_id=customer.id, user_id=user.user_id)
    return to_dict(customer)


def _own_profile(user: CurrentUser, db: Session) -> Customer:
    c = db.scalar(select(Customer).where(Customer.user_id == user.user_id))
    if not c:
        raise ApiError(404, "PROFILE_NOT_FOUND", "No customer profile yet. Create one with POST /customers.")
    return c


@app.get("/customers/me")
def get_me(user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    return to_dict(_own_profile(user, db))


@app.put("/customers/me")
def update_me(req: CustomerUpdate, user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    c = _own_profile(user, db)
    for field, value in req.model_dump(exclude_none=True).items():
        setattr(c, field, value.strip() if isinstance(value, str) else value)
    c.updated_at = datetime.now(timezone.utc)
    db.commit()
    return to_dict(c)


@app.get("/customers")
def list_customers(_: CurrentUser = Depends(require_admin), db: Session = Depends(get_db)):
    return {"items": [to_dict(c) for c in db.scalars(select(Customer).order_by(Customer.created_at.desc()))]}


@app.get("/customers/{customer_id}")
def get_customer(customer_id: str, user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    c = db.get(Customer, customer_id)
    if not c:
        raise ApiError(404, "CUSTOMER_NOT_FOUND", "Customer not found.")
    if c.user_id != user.user_id and not user.is_admin:
        raise ApiError(403, "FORBIDDEN", "You can only access your own customer profile.")
    return to_dict(c)


@app.patch("/customers/{customer_id}/kyc")
def update_kyc(customer_id: str, req: KycUpdate, admin: CurrentUser = Depends(require_admin),
               db: Session = Depends(get_db)):
    c = db.get(Customer, customer_id)
    if not c:
        raise ApiError(404, "CUSTOMER_NOT_FOUND", "Customer not found.")
    c.kyc_status = req.kyc_status
    c.updated_at = datetime.now(timezone.utc)
    db.commit()
    log_event(log, "kyc_updated", customer_id=c.id, kyc_status=c.kyc_status, by=admin.user_id)
    return to_dict(c)


# --------------------------------------------------------------------------- internal (service-to-service)
@app.get("/internal/customers/by-user/{user_id}")
def internal_by_user(user_id: str, db: Session = Depends(get_db)):
    c = db.scalar(select(Customer).where(Customer.user_id == user_id))
    if not c:
        raise ApiError(404, "PROFILE_NOT_FOUND", "No customer profile for this user.")
    return {"customer_id": c.id, "user_id": c.user_id, "kyc_status": c.kyc_status, "full_name": c.full_name}
