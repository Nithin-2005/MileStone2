"""RAG ingestion: Azure Blob Storage (via document-service) -> extract -> chunk ->
embed (Azure OpenAI) -> Qdrant.

Re-ingestion is incremental and never duplicates chunks:
* point IDs are deterministic: uuid5(blob_path | content_hash | chunk_index);
* a blob whose content hash is unchanged is skipped;
* when a blob changes, the new version is upserted first and then the chunks of the
  old version (different content_hash) are deleted;
* chunks of blobs that no longer exist in the container are removed.
"""
from __future__ import annotations

import hashlib
import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

from qdrant_client.http import models as qm

from .chunking import chunk_pages, extract_pages
from .config import Settings
from .core import ApiError, internal_request, log_event, raise_for_upstream
from .llm import AzureLLM, LLMError, Usage
from .vectorstore import VectorStore

log = logging.getLogger("ingestion")


def list_blobs(s: Settings) -> list[dict]:
    resp = internal_request("GET", f"{s.document_service_url}/internal/documents", service="document-service",
                            timeout=30)
    raise_for_upstream(resp, "document-service")
    return resp.json()["items"]


def fetch_blob(s: Settings, name: str) -> bytes:
    resp = internal_request("GET", f"{s.document_service_url}/internal/documents/{name}/content",
                            service="document-service", timeout=60)
    raise_for_upstream(resp, "document-service")
    return resp.content


def run_ingestion(s: Settings, llm: AzureLLM, store: VectorStore, *, collection: str, chunk_size: int,
                  overlap: int, only: Optional[str] = None, force: bool = False) -> dict:
    started = datetime.now(timezone.utc)
    usage = Usage()
    report: dict = {"collection": collection, "chunk_size_tokens": chunk_size, "chunk_overlap_tokens": overlap,
                    "documents": [], "chunks_added": 0, "chunks_deleted": 0}
    blobs = list_blobs(s)
    if only:
        blobs = [b for b in blobs if b["name"] == only]
        if not blobs:
            raise ApiError(404, "DOCUMENT_NOT_FOUND", f"'{only}' is not in the Blob container.")
    present = set()
    for blob in blobs:
        name, blob_path = blob["name"], blob["blob_path"]
        present.add(blob_path)
        entry = {"document": name, "blob_path": blob_path}
        try:
            data = fetch_blob(s, name)
            content_hash = hashlib.sha256(data).hexdigest()
            indexed = store.indexed_hash(collection, blob_path)
            if indexed == content_hash and not force:
                entry.update(status="unchanged", chunks=store.count(collection, VectorStore._blob_filter(blob_path)))
                report["documents"].append(entry)
                log_event(log, "ingest_skip_unchanged", blob_path=blob_path)
                continue
            pages = extract_pages(name, data)
            chunks = chunk_pages(pages, chunk_size, overlap, s.embedding_tokenizer)
            if not chunks:
                entry.update(status="empty", chunks=0)
                report["documents"].append(entry)
                continue
            vectors = llm.embed([c.text for c in chunks], purpose="ingestion", usage=usage)
            store.ensure_collection(collection, len(vectors[0]))
            now = datetime.now(timezone.utc).isoformat()
            points = []
            for chunk, vector in zip(chunks, vectors):
                point_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{blob_path}|{content_hash}|{chunk.index}"))
                points.append(qm.PointStruct(id=point_id, vector=vector, payload={
                    "document": name, "blob_path": blob_path, "page": chunk.page,
                    "chunk_id": f"{name}#p{chunk.page}-c{chunk.index}", "chunk_index": chunk.index,
                    "text": chunk.text, "token_count": chunk.tokens, "content_hash": content_hash,
                    "etag": blob.get("etag"), "upload_date": blob.get("last_modified"),
                    "ingested_at": now, "chunk_size_tokens": chunk_size, "chunk_overlap_tokens": overlap}))
            store.upsert(collection, points)
            deleted = store.delete_blob(collection, blob_path, keep_hash=content_hash)
            entry.update(status="reindexed" if indexed else "ingested", pages=len(pages), chunks=len(points),
                         old_chunks_removed=deleted, tokens=sum(c.tokens for c in chunks))
            report["chunks_added"] += len(points)
            report["chunks_deleted"] += deleted
            log_event(log, "ingest_document", blob_path=blob_path, status=entry["status"], pages=len(pages),
                      chunks=len(points), old_chunks_removed=deleted, chunk_tokens=entry["tokens"])
        except ApiError:
            raise
        except LLMError as exc:
            if exc.code in ("AI_NOT_CONFIGURED", "AI_CONFIG_ERROR"):
                raise  # a configuration problem affects every document: stop with a clear error
            entry.update(status="failed", error=exc.message)
            log_event(log, "ingest_failed", logging.ERROR, blob_path=blob_path, error=exc.message)
        except Exception as exc:  # noqa: BLE001 - one bad file must not stop the run
            entry.update(status="failed", error=str(exc)[:300])
            log_event(log, "ingest_failed", logging.ERROR, blob_path=blob_path, error=str(exc)[:300])
        report["documents"].append(entry)

    if not only:  # remove chunks of blobs deleted from the container
        for stale in set(store.blob_paths(collection)) - present:
            removed = store.delete_blob(collection, stale)
            report["chunks_deleted"] += removed
            report["documents"].append({"blob_path": stale, "status": "removed", "old_chunks_removed": removed})
            log_event(log, "ingest_removed_stale", blob_path=stale, chunks=removed)

    report["total_points_in_collection"] = store.count(collection)
    report["embedding_usage"] = usage.as_dict(s)
    report["started_at"] = started.isoformat()
    report["duration_seconds"] = round((datetime.now(timezone.utc) - started).total_seconds(), 2)
    log_event(log, "ingest_completed", collection=collection, documents=len(report["documents"]),
              chunks_added=report["chunks_added"], chunks_deleted=report["chunks_deleted"],
              total_points=report["total_points_in_collection"], embedding_tokens=usage.embedding_tokens)
    return report
