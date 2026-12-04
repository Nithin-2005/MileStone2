"""ai-assistant-service: chat endpoint, RAG pipeline, prompt management, guardrails, audit log."""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional

from fastapi import Depends, Query
from pydantic import BaseModel, Field

from .assistant import Assistant, ChatRequest, ExplainRequest
from .audit import IngestionRun, query_audit, usage_summary
from .config import settings
from .core import ApiError, CurrentUser, create_app, current_user, get_correlation_id, health_response, log_event, \
    require_admin
from .db import SessionLocal, db_healthy, init_db
from .ingestion import run_ingestion
from .llm import AzureLLM, LLMError
from .prompts import PromptRegistry
from .vectorstore import VectorStore

log = logging.getLogger("ai")
app = create_app("ai-assistant-service", version="1.0.0")

llm = AzureLLM(settings)
store = VectorStore(settings.qdrant_url)
prompts = PromptRegistry(settings.prompts_dir)
assistant = Assistant(settings, llm, store, prompts)


@app.on_event("startup")
def startup() -> None:
    init_db()
    log_event(log, "ai_config", **settings.public_view())


@app.get("/health")
def health():
    return health_response({"audit_database": "up" if db_healthy() else "down",
                            "vector_db": "up" if store.healthy() else "down",
                            "azure_openai": "configured" if settings.azure_configured else "not_configured",
                            "prompt_templates": len(prompts.templates)},
                           critical=("audit_database", "vector_db"))


@app.post("/ai/chat")
def chat(req: ChatRequest, user: CurrentUser = Depends(current_user)):
    return assistant.chat(req, user)


@app.post("/ai/explain-transactions")
def explain(req: ExplainRequest, user: CurrentUser = Depends(current_user)):
    return assistant.explain(req, user)


class IngestRequest(BaseModel):
    document: Optional[str] = Field(default=None, description="Only (re)ingest this blob")
    force: bool = Field(default=False, description="Re-embed even if the blob is unchanged")
    collection: Optional[str] = Field(default=None, pattern=r"^[a-z0-9_]{3,60}$",
                                      description="Experiment collection (default: configured collection)")
    chunk_size_tokens: Optional[int] = Field(default=None, ge=100, le=2000)
    chunk_overlap_tokens: Optional[int] = Field(default=None, ge=0, le=500)


@app.post("/ai/ingest")
def ingest(req: IngestRequest = IngestRequest(), admin: CurrentUser = Depends(require_admin)):
    collection = req.collection or settings.qdrant_collection
    chunk_size = req.chunk_size_tokens or settings.chunk_size_tokens
    overlap = req.chunk_overlap_tokens if req.chunk_overlap_tokens is not None else settings.chunk_overlap_tokens
    if overlap >= chunk_size:
        raise ApiError(400, "INVALID_CHUNKING", "Overlap must be smaller than the chunk size.")
    started = datetime.now(timezone.utc)
    try:
        report = run_ingestion(settings, llm, store, collection=collection, chunk_size=chunk_size, overlap=overlap,
                               only=req.document, force=req.force)
    except LLMError as exc:
        raise ApiError(exc.status_code, exc.code, exc.message)
    with SessionLocal() as db:
        db.add(IngestionRun(started_at=started, finished_at=datetime.now(timezone.utc), triggered_by=admin.user_id,
                            correlation_id=get_correlation_id(), collection=collection, report=report))
        db.commit()
    return report


@app.get("/ai/vector-stats")
def vector_stats(collection: Optional[str] = None, _: CurrentUser = Depends(require_admin)):
    return store.stats(collection or settings.qdrant_collection)


@app.get("/ai/ingestion-runs")
def ingestion_runs(limit: int = Query(default=10, ge=1, le=100), _: CurrentUser = Depends(require_admin)):
    from sqlalchemy import select
    with SessionLocal() as db:
        runs = db.scalars(select(IngestionRun).order_by(IngestionRun.started_at.desc()).limit(limit)).all()
        return {"items": [{"id": r.id, "started_at": r.started_at, "finished_at": r.finished_at,
                           "collection": r.collection, "correlation_id": r.correlation_id, "report": r.report}
                          for r in runs]}


@app.get("/ai/audit")
def audit(limit: int = Query(default=50, ge=1, le=500), outcome: Optional[str] = None,
          user_id: Optional[str] = None, correlation_id: Optional[str] = None,
          _: CurrentUser = Depends(require_admin)):
    return {"items": query_audit(limit, outcome, user_id, correlation_id)}


@app.get("/ai/usage")
def usage(_: CurrentUser = Depends(require_admin)):
    return usage_summary(settings.public_view()["pricing_usd_per_1m_tokens"])


@app.get("/ai/config")
def config(_: CurrentUser = Depends(current_user)):
    return settings.public_view()


@app.get("/ai/prompts")
def list_prompts(_: CurrentUser = Depends(current_user)):
    return {"active": {"policy_qa": settings.rag_prompt, "transaction_explanation": settings.explain_prompt},
            "templates": prompts.catalogue()}


class JudgeRequest(BaseModel):
    question: str = Field(max_length=2000)
    answer: str = Field(max_length=8000)
    documents: list[str] = Field(default_factory=list, max_length=10)
    collection: Optional[str] = Field(default=None, pattern=r"^[a-z0-9_]{3,60}$")


@app.post("/ai/experiments/judge")
def judge(req: JudgeRequest, _: CurrentUser = Depends(require_admin)):
    """E5 helper: counts statements in an answer that the reference documents do not support."""
    try:
        return assistant.judge(req.question, req.answer, req.documents, req.collection)
    except LLMError as exc:
        raise ApiError(exc.status_code, exc.code, exc.message)
