"""document-service: upload, list, fetch and delete bank policy documents in
Azure Blob Storage (container `bank-policies`). ADMIN only.

Blob Storage is this service's data store. ai-assistant-service reads documents for
RAG ingestion through this service's internal API, so Blob access stays owned here.
"""
from __future__ import annotations

import base64
import hashlib
import logging
import os
import re
import time
from datetime import datetime, timezone
from typing import Optional

from azure.core.exceptions import AzureError, ResourceNotFoundError
from azure.storage.blob import BlobServiceClient, ContainerClient, ContentSettings
from fastapi import Depends, File, UploadFile
from fastapi.responses import Response

from .core import ApiError, CurrentUser, create_app, health_response, log_event, require_admin

CONNECTION_STRING = os.getenv("AZURE_STORAGE_CONNECTION_STRING", "")
CONTAINER = os.getenv("AZURE_STORAGE_CONTAINER", "bank-policies")
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_BYTES", str(10 * 1024 * 1024)))
ALLOWED_EXTENSIONS = {".pdf": "application/pdf",
                      ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                      ".txt": "text/plain; charset=utf-8",
                      ".md": "text/markdown; charset=utf-8"}

log = logging.getLogger("document")
_container: Optional[ContainerClient] = None
_health_cache: dict = {"at": 0.0, "value": "unknown"}


def container() -> ContainerClient:
    global _container
    if not CONNECTION_STRING or "<" in CONNECTION_STRING:
        raise ApiError(503, "BLOB_NOT_CONFIGURED", "AZURE_STORAGE_CONNECTION_STRING is not configured.")
    if _container is None:
        try:
            service = BlobServiceClient.from_connection_string(CONNECTION_STRING, connection_timeout=10,
                                                               read_timeout=60)
            client = service.get_container_client(CONTAINER)
            if not client.exists():
                client.create_container()
                log_event(log, "container_created", container=CONTAINER)
            _container = client
        except AzureError as exc:
            log_event(log, "blob_unavailable", logging.ERROR, error=str(exc)[:300])
            raise ApiError(503, "BLOB_UNAVAILABLE", "Azure Blob Storage is unavailable.")
    return _container


def safe_name(filename: str) -> str:
    base = os.path.basename(filename or "").strip().lower().replace(" ", "-")
    base = re.sub(r"[^a-z0-9._-]", "", base)
    stem, ext = os.path.splitext(base)
    if not stem or ext not in ALLOWED_EXTENSIONS:
        raise ApiError(400, "UNSUPPORTED_FILE", f"Allowed file types: {', '.join(sorted(ALLOWED_EXTENSIONS))}.")
    return base[:150]


def blob_info(b) -> dict:
    md5 = b.content_settings.content_md5 if b.content_settings else None
    return {"name": b.name, "blob_path": f"{CONTAINER}/{b.name}", "size_bytes": b.size, "etag": b.etag.strip('"'),
            "last_modified": b.last_modified.isoformat() if b.last_modified else None,
            "content_md5": base64.b64encode(md5).decode() if md5 else None,
            "content_type": b.content_settings.content_type if b.content_settings else None,
            "metadata": b.metadata or {}}


app = create_app("document-service", version="1.0.0")


@app.get("/health")
def health():
    if time.time() - _health_cache["at"] > 60:
        try:
            container()
            _health_cache["value"] = "up"
        except ApiError as exc:
            _health_cache["value"] = "not_configured" if exc.code == "BLOB_NOT_CONFIGURED" else "down"
        _health_cache["at"] = time.time()
    return health_response({"azure_blob_storage": _health_cache["value"], "container": CONTAINER})


@app.post("/documents", status_code=201)
def upload(file: UploadFile = File(...), admin: CurrentUser = Depends(require_admin)):
    # sync endpoint: blocking Azure SDK calls run in the thread pool, not on the event loop
    name = safe_name(file.filename or "")
    data = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise ApiError(413, "FILE_TOO_LARGE", f"Maximum upload size is {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.")
    if not data:
        raise ApiError(400, "EMPTY_FILE", "The uploaded file is empty.")
    sha256 = hashlib.sha256(data).hexdigest()
    now = datetime.now(timezone.utc).isoformat()
    client = container()
    try:
        blob = client.get_blob_client(name)
        existed = blob.exists()
        blob.upload_blob(data, overwrite=True,
                         content_settings=ContentSettings(content_type=ALLOWED_EXTENSIONS[os.path.splitext(name)[1]]),
                         metadata={"uploaded_by": admin.user_id, "uploaded_at": now, "sha256": sha256})
        props = blob.get_blob_properties()
    except AzureError as exc:
        log_event(log, "upload_failed", logging.ERROR, error=str(exc)[:300])
        raise ApiError(503, "BLOB_UNAVAILABLE", "Upload to Azure Blob Storage failed.")
    log_event(log, "document_uploaded", blob_path=f"{CONTAINER}/{name}", size=len(data), replaced=existed)
    return {"name": name, "blob_path": f"{CONTAINER}/{name}", "size_bytes": len(data), "sha256": sha256,
            "etag": props.etag.strip('"'), "uploaded_at": now, "replaced_existing": existed,
            "next_step": "POST /ai/ingest to (re)index this document for the AI Assistant"}


def _list() -> list[dict]:
    try:
        return [blob_info(b) for b in container().list_blobs(include=["metadata"])]
    except AzureError as exc:
        log_event(log, "list_failed", logging.ERROR, error=str(exc)[:300])
        raise ApiError(503, "BLOB_UNAVAILABLE", "Could not list Azure Blob Storage.")


def _download(name: str) -> tuple[bytes, str]:
    name = safe_name(name)
    try:
        downloader = container().get_blob_client(name).download_blob()
        return downloader.readall(), downloader.properties.content_settings.content_type or "application/octet-stream"
    except ResourceNotFoundError:
        raise ApiError(404, "DOCUMENT_NOT_FOUND", f"Document '{name}' not found.")
    except AzureError as exc:
        log_event(log, "download_failed", logging.ERROR, error=str(exc)[:300])
        raise ApiError(503, "BLOB_UNAVAILABLE", "Could not read from Azure Blob Storage.")


@app.get("/documents")
def list_documents(_: CurrentUser = Depends(require_admin)):
    items = _list()
    return {"container": CONTAINER, "count": len(items), "items": items}


@app.get("/documents/{name}")
def fetch_document(name: str, _: CurrentUser = Depends(require_admin)):
    data, content_type = _download(name)
    return Response(content=data, media_type=content_type,
                    headers={"Content-Disposition": f'attachment; filename="{safe_name(name)}"'})


@app.delete("/documents/{name}")
def delete_document(name: str, admin: CurrentUser = Depends(require_admin)):
    name = safe_name(name)
    try:
        container().get_blob_client(name).delete_blob()
    except ResourceNotFoundError:
        raise ApiError(404, "DOCUMENT_NOT_FOUND", f"Document '{name}' not found.")
    except AzureError:
        raise ApiError(503, "BLOB_UNAVAILABLE", "Could not delete from Azure Blob Storage.")
    log_event(log, "document_deleted", blob_path=f"{CONTAINER}/{name}", by=admin.user_id)
    return {"deleted": name, "next_step": "POST /ai/ingest removes its chunks from the vector database"}


# --------------------------------------------------------------------------- internal (ai-assistant ingestion)
@app.get("/internal/documents")
def internal_list():
    return {"container": CONTAINER, "items": _list()}


@app.get("/internal/documents/{name}/content")
def internal_content(name: str):
    data, content_type = _download(name)
    return Response(content=data, media_type=content_type)
