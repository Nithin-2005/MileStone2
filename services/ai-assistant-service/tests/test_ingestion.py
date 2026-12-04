"""Chunking, prompt templates and re-ingestion without duplicate chunks."""
from collections import Counter

import pytest

from app import ingestion
from app.chunking import chunk_pages, count_tokens, extract_pages
from app.llm import AzureLLM
from app.prompts import PromptRegistry, render

from conftest import PROMPTS_DIR, FakeClient, make_settings

TEXT = " ".join(f"Sentence number {i} explains a bank rule about fees and limits." for i in range(200))


def test_chunks_respect_size_and_overlap():
    chunks = chunk_pages([(1, TEXT)], chunk_size=120, overlap=30, encoding_name="cl100k_base")
    assert len(chunks) > 5
    assert all(c.tokens <= 120 for c in chunks)
    first_tail = chunks[0].text.split("\n")[-1]
    assert first_tail in chunks[1].text.split("\n")[:3]   # overlap: tail of chunk 0 repeated at start of chunk 1
    assert chunks[1].text.split("\n")[0] in chunks[0].text


def test_chunks_keep_page_numbers():
    chunks = chunk_pages([(1, "Page one text."), (2, "Page two text.")], 100, 10, "cl100k_base")
    assert [c.page for c in chunks] == [1, 2]


def test_txt_form_feed_marks_pages():
    pages = extract_pages("x.txt", "first page\fsecond page".encode())
    assert pages == [(1, "first page"), (2, "second page")]


def test_overlap_must_be_smaller_than_chunk():
    with pytest.raises(ValueError):
        chunk_pages([(1, TEXT)], 100, 100, "cl100k_base")


def test_prompt_templates_are_versioned_and_complete():
    reg = PromptRegistry(PROMPTS_DIR)
    v3 = reg.get("rag_answer.v3")
    assert v3.version == "3" and v3.json_mode and len(v3.few_shot) >= 2
    for required in ("ROLE", "TONE", "ALLOWED SCOPE", "GROUNDING RULE", "REFUSALS", "OUTPUT FORMAT",
                     "Answer ONLY from the CONTEXT"):
        assert required in v3.system
    assert {"rag_answer.v1", "rag_answer.v2", "explain_transactions.v1"} <= set(reg.templates)
    with pytest.raises(KeyError):
        render("{{missing}}", {})


def test_token_counting():
    assert count_tokens("hello world", "o200k_base") == 2


class MemoryStore:
    """In-memory stand-in for Qdrant implementing the methods ingestion uses."""

    def __init__(self):
        self.points = {}

    def indexed_hash(self, collection, blob_path):
        return next((p.payload["content_hash"] for p in self.points.values()
                     if p.payload["blob_path"] == blob_path), None)

    def count(self, collection, flt=None):
        if flt is None:
            return len(self.points)
        path = flt.must[0].match.value
        return sum(1 for p in self.points.values() if p.payload["blob_path"] == path)

    def ensure_collection(self, collection, dim):
        pass

    def upsert(self, collection, points):
        for p in points:
            self.points[p.id] = p

    def delete_blob(self, collection, blob_path, keep_hash=None):
        doomed = [k for k, p in self.points.items() if p.payload["blob_path"] == blob_path
                  and p.payload["content_hash"] != keep_hash]
        for k in doomed:
            del self.points[k]
        return len(doomed)

    def blob_paths(self, collection):
        return Counter(p.payload["blob_path"] for p in self.points.values())


def test_reingestion_never_duplicates(monkeypatch):
    blobs = {"fees.txt": ("Fee A is Rs 10. " * 300).encode(), "privacy.txt": ("Data kept 8 years. " * 200).encode()}
    monkeypatch.setattr(ingestion, "list_blobs", lambda s: [
        {"name": n, "blob_path": f"bank-policies/{n}", "etag": "e", "last_modified": "2026-12-04"} for n in blobs])
    monkeypatch.setattr(ingestion, "fetch_blob", lambda s, name: blobs[name])
    s = make_settings()
    llm = AzureLLM(s, client=FakeClient(), sleep=lambda _: None)
    store = MemoryStore()

    def run():
        return ingestion.run_ingestion(s, llm, store, collection="c", chunk_size=200, overlap=20)

    first = run()
    total = len(store.points)
    assert first["chunks_added"] == total > 0
    second = run()                                   # unchanged blobs: skipped, nothing added
    assert second["chunks_added"] == 0 and len(store.points) == total
    assert {d["status"] for d in second["documents"]} == {"unchanged"}

    blobs["fees.txt"] = ("Fee A is Rs 12 now. " * 100).encode()   # blob changed
    third = run()
    fees = [p for p in store.points.values() if p.payload["document"] == "fees.txt"]
    assert {p.payload["content_hash"] for p in fees} == {fees[0].payload["content_hash"]}  # only new version
    assert third["chunks_deleted"] > 0

    del blobs["privacy.txt"]                         # blob deleted from the container
    run()
    assert all(p.payload["document"] == "fees.txt" for p in store.points.values())
