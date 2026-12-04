"""notification-service: consumes domain events (transfer completed, login) from
RabbitMQ and records notifications. It never blocks the services that emit events.

Delivery is at-least-once; duplicates are discarded with a unique (event_id, user_id)
constraint, so a redelivered event never creates a second notification.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from datetime import datetime, timezone

import pika
from fastapi import Depends
from sqlalchemy import JSON, DateTime, String, UniqueConstraint, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from .core import (CurrentUser, correlation_id_var, create_app, current_user, health_response, log_event)
from .db import Base, SessionLocal, db_healthy, get_db, init_db

RABBITMQ_URL = os.getenv("RABBITMQ_URL", "amqp://guest:guest@rabbitmq:5672/%2F")
EXCHANGE = os.getenv("EVENTS_EXCHANGE", "bank.events")
QUEUE = os.getenv("NOTIFICATION_QUEUE", "notification-service.events")
BINDINGS = ("transfer.completed", "user.login")
LOG_FILE = os.getenv("NOTIFICATION_LOG_FILE", "/data/notifications.log")

log = logging.getLogger("notification")


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (UniqueConstraint("event_id", "user_id", name="uq_event_user"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    event_id: Mapped[str] = mapped_column(String(64), index=True)
    event_type: Mapped[str] = mapped_column(String(50))
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    channel: Mapped[str] = mapped_column(String(20), default="IN_APP")
    title: Mapped[str] = mapped_column(String(200))
    message: Mapped[str] = mapped_column(String(1000))
    payload: Mapped[dict] = mapped_column(JSON)
    correlation_id: Mapped[str] = mapped_column(String(100), default="-")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


def mask_account(number: str | None) -> str:
    return f"XXXXXXX{number[-4:]}" if number else "-"


def build_notifications(event: dict) -> list[dict]:
    etype = event.get("event_type")
    if etype == "transfer.completed":
        amount = f"{event['amount']} {event.get('currency', 'INR')}"
        return [
            {"user_id": event["from_user_id"], "title": "Transfer sent",
             "message": f"{amount} was debited from account {mask_account(event['from_account_number'])} "
                        f"and sent to {mask_account(event['to_account_number'])}."},
            {"user_id": event["to_user_id"], "title": "Money received",
             "message": f"{amount} was credited to account {mask_account(event['to_account_number'])} "
                        f"from {mask_account(event['from_account_number'])}."},
        ]
    if etype == "user.login":
        return [{"user_id": event["user_id"], "title": "New login",
                 "message": f"A new login to your banking profile was recorded at {event.get('occurred_at')}."}]
    return []


def handle_event(event: dict, correlation_id: str) -> int:
    created = 0
    for n in build_notifications(event):
        with SessionLocal() as db:
            db.add(Notification(event_id=event["event_id"], event_type=event["event_type"], user_id=n["user_id"],
                                title=n["title"], message=n["message"], payload=event, correlation_id=correlation_id))
            try:
                db.commit()
                created += 1
            except IntegrityError:
                db.rollback()  # duplicate delivery of the same event: ignore (idempotent consumer)
                log_event(log, "duplicate_event_ignored", event_id=event["event_id"])
                continue
        try:
            with open(LOG_FILE, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"ts": datetime.now(timezone.utc).isoformat(), "event_id": event["event_id"],
                                     "user_id": n["user_id"], "title": n["title"], "correlation_id": correlation_id})
                         + "\n")
        except OSError:
            pass
    return created


# --------------------------------------------------------------------------- consumer
_consumer = {"connected": False, "consumed": 0, "last_error": None}


def on_message(ch, method, properties, body):
    headers = (properties.headers or {}) if properties else {}
    cid = headers.get("x-correlation-id") or (properties.correlation_id if properties else None) or str(uuid.uuid4())
    token = correlation_id_var.set(cid)
    try:
        event = json.loads(body)
        created = handle_event(event, cid)
        _consumer["consumed"] += 1
        log_event(log, "event_consumed", routing_key=method.routing_key, event_id=event.get("event_id"),
                  notifications_created=created)
        ch.basic_ack(delivery_tag=method.delivery_tag)
    except (ValueError, KeyError) as exc:
        log_event(log, "malformed_event_discarded", logging.ERROR, error=str(exc))
        ch.basic_ack(delivery_tag=method.delivery_tag)
    except Exception as exc:  # noqa: BLE001 - e.g. database down: requeue for a later retry
        log_event(log, "event_processing_failed", logging.ERROR, error=str(exc))
        time.sleep(2)
        ch.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
    finally:
        correlation_id_var.reset(token)


def consume_forever() -> None:
    while True:
        try:
            params = pika.URLParameters(RABBITMQ_URL)
            params.heartbeat = 30
            conn = pika.BlockingConnection(params)
            ch = conn.channel()
            ch.exchange_declare(exchange=EXCHANGE, exchange_type="topic", durable=True)
            ch.queue_declare(queue=QUEUE, durable=True)
            for key in BINDINGS:
                ch.queue_bind(queue=QUEUE, exchange=EXCHANGE, routing_key=key)
            ch.basic_qos(prefetch_count=10)
            ch.basic_consume(queue=QUEUE, on_message_callback=on_message)
            _consumer.update(connected=True, last_error=None)
            log_event(log, "consumer_started", queue=QUEUE, bindings=list(BINDINGS))
            ch.start_consuming()
        except Exception as exc:  # noqa: BLE001
            _consumer.update(connected=False, last_error=str(exc))
            log_event(log, "consumer_disconnected", logging.WARNING, error=str(exc))
            time.sleep(5)


app = create_app("notification-service", version="1.0.0")


@app.on_event("startup")
def startup() -> None:
    init_db()
    threading.Thread(target=consume_forever, name="event-consumer", daemon=True).start()


@app.get("/health")
def health():
    return health_response({"database": "up" if db_healthy() else "down",
                            "consumer": "connected" if _consumer["connected"] else "disconnected",
                            "events_consumed": _consumer["consumed"]}, critical=("database",))


def to_dict(n: Notification) -> dict:
    return {"notification_id": n.id, "event_id": n.event_id, "event_type": n.event_type, "title": n.title,
            "message": n.message, "channel": n.channel, "created_at": n.created_at, "correlation_id": n.correlation_id}


@app.get("/notifications")
def list_notifications(all: bool = False, limit: int = 50, user: CurrentUser = Depends(current_user),
                       db: Session = Depends(get_db)):
    stmt = select(Notification).order_by(Notification.created_at.desc()).limit(min(max(limit, 1), 200))
    if not (all and user.is_admin):
        stmt = stmt.where(Notification.user_id == user.user_id)
    return {"items": [to_dict(n) for n in db.scalars(stmt)]}
