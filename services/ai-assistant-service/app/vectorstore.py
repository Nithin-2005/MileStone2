"""Qdrant vector database wrapper (runs locally in a container)."""
from __future__ import annotations

import logging
from collections import Counter
from typing import Optional

from qdrant_client import QdrantClient
from qdrant_client.http import models as qm

log = logging.getLogger("vectorstore")


class VectorStore:
    def __init__(self, url: str):
        self.client = QdrantClient(url=url, timeout=30)

    def healthy(self) -> bool:
        try:
            self.client.get_collections()
            return True
        except Exception:  # noqa: BLE001
            return False

    def exists(self, collection: str) -> bool:
        try:
            return self.client.collection_exists(collection)
        except Exception:  # noqa: BLE001
            return False

    def ensure_collection(self, collection: str, dim: int) -> None:
        if self.exists(collection):
            return
        self.client.create_collection(collection, vectors_config=qm.VectorParams(size=dim, distance=qm.Distance.COSINE))
        for fieldname in ("blob_path", "document", "content_hash"):
            self.client.create_payload_index(collection, field_name=fieldname,
                                             field_schema=qm.PayloadSchemaType.KEYWORD)
        log.info("created collection %s (dim=%d, cosine)", collection, dim)

    @staticmethod
    def _blob_filter(blob_path: str, exclude_hash: Optional[str] = None) -> qm.Filter:
        must = [qm.FieldCondition(key="blob_path", match=qm.MatchValue(value=blob_path))]
        must_not = [qm.FieldCondition(key="content_hash", match=qm.MatchValue(value=exclude_hash))] if exclude_hash else None
        return qm.Filter(must=must, must_not=must_not)

    def indexed_hash(self, collection: str, blob_path: str) -> Optional[str]:
        """content hash of the currently indexed version of a blob (None if not indexed)."""
        if not self.exists(collection):
            return None
        points, _ = self.client.scroll(collection, scroll_filter=self._blob_filter(blob_path), limit=1,
                                       with_payload=["content_hash"], with_vectors=False)
        return points[0].payload.get("content_hash") if points else None

    def count(self, collection: str, flt: Optional[qm.Filter] = None) -> int:
        if not self.exists(collection):
            return 0
        return self.client.count(collection, count_filter=flt, exact=True).count

    def upsert(self, collection: str, points: list[qm.PointStruct]) -> None:
        for i in range(0, len(points), 64):
            self.client.upsert(collection, points=points[i:i + 64], wait=True)

    def delete_blob(self, collection: str, blob_path: str, keep_hash: Optional[str] = None) -> int:
        """Delete the chunks of a blob, optionally keeping the version with `keep_hash`."""
        flt = self._blob_filter(blob_path, exclude_hash=keep_hash)
        n = self.count(collection, flt)
        if n:
            self.client.delete(collection, points_selector=qm.FilterSelector(filter=flt), wait=True)
        return n

    def blob_paths(self, collection: str) -> Counter:
        counts: Counter = Counter()
        if not self.exists(collection):
            return counts
        offset = None
        while True:
            points, offset = self.client.scroll(collection, limit=256, offset=offset,
                                                with_payload=["blob_path"], with_vectors=False)
            counts.update(p.payload.get("blob_path") for p in points)
            if offset is None:
                break
        return counts

    def search(self, collection: str, vector: list[float], top_k: int) -> list[qm.ScoredPoint]:
        if not self.exists(collection):
            return []
        return self.client.query_points(collection, query=vector, limit=top_k, with_payload=True).points

    def chunks_for_documents(self, collection: str, documents: list[str], limit: int = 200) -> list[dict]:
        flt = qm.Filter(should=[qm.FieldCondition(key="document", match=qm.MatchValue(value=d)) for d in documents])
        points, _ = self.client.scroll(collection, scroll_filter=flt, limit=limit, with_payload=True,
                                       with_vectors=False)
        return sorted((p.payload for p in points), key=lambda p: (p["document"], p["page"], p["chunk_index"]))

    def stats(self, collection: str) -> dict:
        if not self.exists(collection):
            return {"collection": collection, "exists": False, "points": 0, "documents": []}
        info = self.client.get_collection(collection)
        per_blob = self.blob_paths(collection)
        params = info.config.params.vectors
        return {"collection": collection, "exists": True, "points": self.count(collection),
                "status": str(info.status), "vector_size": getattr(params, "size", None),
                "distance": str(getattr(params, "distance", "")),
                "documents": [{"blob_path": k, "chunks": v} for k, v in sorted(per_blob.items())]}
