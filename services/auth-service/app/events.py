"""Publishes domain events to RabbitMQ (topic exchange `bank.events`)."""
from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from typing import Any, Optional

import pika

from .core import log_event

RABBITMQ_URL = os.getenv("RABBITMQ_URL", "amqp://guest:guest@rabbitmq:5672/%2F")
EXCHANGE = os.getenv("EVENTS_EXCHANGE", "bank.events")
# The notification queue is declared by producers too (idempotent), so events are
# retained by the broker even if notification-service has not started yet.
NOTIFICATION_QUEUE = os.getenv("NOTIFICATION_QUEUE", "notification-service.events")
NOTIFICATION_BINDINGS = ("transfer.completed", "user.login")

log = logging.getLogger("events")


class EventPublisher:
    def __init__(self) -> None:
        self._conn: Optional[pika.BlockingConnection] = None
        self._ch = None
        self._lock = threading.Lock()

    def _reset(self) -> None:
        try:
            if self._conn is not None and self._conn.is_open:
                self._conn.close()
        except Exception:  # noqa: BLE001
            pass
        self._conn, self._ch = None, None

    def _ensure(self) -> None:
        if self._conn is not None and self._conn.is_open and self._ch is not None and self._ch.is_open:
            return
        params = pika.URLParameters(RABBITMQ_URL)
        params.socket_timeout = 5
        params.blocked_connection_timeout = 5
        params.connection_attempts = 1
        params.heartbeat = 0  # publisher-only connection; reconnects on failure
        self._conn = pika.BlockingConnection(params)
        self._ch = self._conn.channel()
        self._ch.exchange_declare(exchange=EXCHANGE, exchange_type="topic", durable=True)
        self._ch.queue_declare(queue=NOTIFICATION_QUEUE, durable=True)
        for key in NOTIFICATION_BINDINGS:
            self._ch.queue_bind(queue=NOTIFICATION_QUEUE, exchange=EXCHANGE, routing_key=key)
        self._ch.confirm_delivery()

    def publish(self, routing_key: str, payload: dict[str, Any], correlation_id: Optional[str] = None,
                message_id: Optional[str] = None) -> bool:
        body = json.dumps(payload, default=str).encode()
        props = pika.BasicProperties(content_type="application/json", delivery_mode=2,
                                     message_id=message_id or str(uuid.uuid4()),
                                     correlation_id=correlation_id,
                                     headers={"x-correlation-id": correlation_id or "-"})
        with self._lock:
            for attempt in (1, 2):
                try:
                    self._ensure()
                    self._ch.basic_publish(exchange=EXCHANGE, routing_key=routing_key, body=body, properties=props)
                    log_event(log, "event_published", routing_key=routing_key, message_id=props.message_id)
                    return True
                except Exception as exc:  # noqa: BLE001
                    log_event(log, "event_publish_failed", logging.WARNING, routing_key=routing_key,
                              attempt=attempt, error=str(exc))
                    self._reset()
        return False

    def is_connected(self) -> bool:
        return self._conn is not None and self._conn.is_open


publisher = EventPublisher()
