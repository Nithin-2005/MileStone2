"""Audit store (PostgreSQL owned by ai-assistant-service) + per-user rate limiter.

One audit row per AI request: timestamp, user, correlation id, prompt template and
version, model deployment, token counts, cost, retrieved sources, guardrail outcome.
Only MASKED text is ever stored.
"""
from __future__ import annotations

import logging
import threading
import time
import uuid
from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import JSON, Boolean, DateTime, Float, Integer, String, Text, case, func, select
from sqlalchemy.orm import Mapped, mapped_column

from .core import log_event
from .db import Base, SessionLocal

log = logging.getLogger("audit")


class AuditLog(Base):
    __tablename__ = "ai_audit_log"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True,
                                                default=lambda: datetime.now(timezone.utc))
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    user_role: Mapped[str] = mapped_column(String(20))
    correlation_id: Mapped[str] = mapped_column(String(100), index=True)
    endpoint: Mapped[str] = mapped_column(String(50))
    status: Mapped[str] = mapped_column(String(30))
    guardrail_outcome: Mapped[str] = mapped_column(String(40), index=True)
    guardrail_flags: Mapped[dict] = mapped_column(JSON, default=dict)
    prompt_template: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    prompt_version: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    model_deployment: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    embedding_deployment: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0)
    embedding_tokens: Mapped[int] = mapped_column(Integer, default=0)
    estimated_cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    retrieved_sources: Mapped[list] = mapped_column(JSON, default=list)
    top_similarity: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    tool_calls: Mapped[list] = mapped_column(JSON, default=list)
    confidence: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    escalated: Mapped[bool] = mapped_column(Boolean, default=False)
    experiment: Mapped[Optional[dict]] = mapped_column(JSON(none_as_null=True), nullable=True)
    masked_question: Mapped[str] = mapped_column(Text)
    answer_excerpt: Mapped[str] = mapped_column(Text, default="")
    latency_ms: Mapped[float] = mapped_column(Float, default=0.0)


class IngestionRun(Base):
    __tablename__ = "ingestion_runs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    triggered_by: Mapped[str] = mapped_column(String(36))
    correlation_id: Mapped[str] = mapped_column(String(100))
    collection: Mapped[str] = mapped_column(String(100))
    report: Mapped[dict] = mapped_column(JSON)


AUDIT_FIELDS = {c.name for c in AuditLog.__table__.columns} - {"id", "timestamp"}


def write_audit(record: dict[str, Any]) -> str:
    row = AuditLog(**{k: v for k, v in record.items() if k in AUDIT_FIELDS})
    try:
        with SessionLocal() as db:
            db.add(row)
            db.commit()
    except Exception:  # noqa: BLE001 - auditing must never break the user request, but must be visible
        log.exception("audit_write_failed")
    # mirrored to the structured log stream (only masked data)
    log_event(log, "ai_audit", audit_id=row.id, user_id=row.user_id, endpoint=row.endpoint,
              guardrail_outcome=row.guardrail_outcome, prompt=row.prompt_template,
              total_tokens=row.total_tokens, embedding_tokens=row.embedding_tokens, escalated=row.escalated)
    return row.id


def audit_dict(a: AuditLog) -> dict:
    return {c.name: getattr(a, c.name) for c in AuditLog.__table__.columns}


def query_audit(limit: int = 50, outcome: Optional[str] = None, user_id: Optional[str] = None,
                correlation_id: Optional[str] = None) -> list[dict]:
    stmt = select(AuditLog).order_by(AuditLog.timestamp.desc()).limit(limit)
    if outcome:
        stmt = stmt.where(AuditLog.guardrail_outcome == outcome)
    if user_id:
        stmt = stmt.where(AuditLog.user_id == user_id)
    if correlation_id:
        stmt = stmt.where(AuditLog.correlation_id == correlation_id)
    with SessionLocal() as db:
        return [audit_dict(a) for a in db.scalars(stmt)]


def usage_summary(price: dict) -> dict:
    """Token totals and cost per 1,000 questions, computed from the audit log."""
    with SessionLocal() as db:
        rows = db.execute(
            select(AuditLog.endpoint, func.count(), func.sum(AuditLog.prompt_tokens),
                   func.sum(AuditLog.completion_tokens), func.sum(AuditLog.total_tokens),
                   func.sum(AuditLog.embedding_tokens), func.sum(AuditLog.estimated_cost_usd),
                   func.sum(case((AuditLog.total_tokens > 0, 1), else_=0)))
            .where(AuditLog.experiment.is_(None))
            .group_by(AuditLog.endpoint)).all()
        outcomes = db.execute(select(AuditLog.guardrail_outcome, func.count())
                              .group_by(AuditLog.guardrail_outcome)).all()
    per_endpoint = {}
    for endpoint, n, pt, ct, tt, et, cost, model_calls in rows:
        n = n or 0
        cost = float(cost or 0)
        per_endpoint[endpoint] = {
            "requests": n, "requests_that_called_the_model": int(model_calls or 0),
            "prompt_tokens": int(pt or 0), "completion_tokens": int(ct or 0), "total_tokens": int(tt or 0),
            "embedding_tokens": int(et or 0), "total_cost_usd": round(cost, 6),
            "avg_prompt_tokens": round((pt or 0) / n, 1) if n else 0,
            "avg_completion_tokens": round((ct or 0) / n, 1) if n else 0,
            "estimated_cost_per_1000_questions_usd": round(cost / n * 1000, 4) if n else 0,
            "estimated_cost_per_1000_model_answered_questions_usd":
                round(cost / model_calls * 1000, 4) if model_calls else 0}
    return {"pricing_usd_per_1m_tokens": price, "per_endpoint": per_endpoint,
            "guardrail_outcomes": {o: c for o, c in outcomes}}


class RateLimiter:
    """Sliding-window limiter, per user."""

    def __init__(self, per_minute: int):
        self.per_minute = per_minute
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str) -> Optional[int]:
        """Return None if allowed, else seconds until the next slot."""
        now = time.monotonic()
        with self._lock:
            hits = self._hits[key]
            while hits and now - hits[0] > 60:
                hits.popleft()
            if len(hits) >= self.per_minute:
                return int(60 - (now - hits[0])) + 1
            hits.append(now)
            return None
