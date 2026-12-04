import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

# test environment: SQLite audit store, prompts from the repository (or the container mount)
os.environ.setdefault("DATABASE_URL", f"sqlite:///{tempfile.gettempdir()}/ai_assistant_test.db")
os.environ.setdefault("INTERNAL_SERVICE_TOKEN", "test-token")
_parents = Path(__file__).resolve().parents
_repo_prompts = _parents[3] / "prompts" if len(_parents) > 3 else None
PROMPTS_DIR = str(_repo_prompts) if _repo_prompts and _repo_prompts.exists() else "/app/prompts"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

from app.config import Settings  # noqa: E402


def make_settings(**overrides) -> Settings:
    base = dict(azure_endpoint="https://example.openai.azure.com/", azure_api_key="test-key",
                chat_deployment="chat-test", embedding_deployment="embed-test", prompts_dir=PROMPTS_DIR,
                llm_backoff_base_seconds=0.01, llm_backoff_max_seconds=5, llm_max_retries=3,
                similarity_threshold=0.5, top_k=4, ai_rate_limit_per_minute=10)
    base.update(overrides)
    return Settings(**base)


# --------------------------------------------------------------------------- fake Azure OpenAI client
def chat_response(content=None, finish="stop", tool_calls=None, pt=120, ct=30):
    message = SimpleNamespace(content=content, tool_calls=tool_calls)
    return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason=finish)],
                           usage=SimpleNamespace(prompt_tokens=pt, completion_tokens=ct, total_tokens=pt + ct))


def tool_call(call_id, name, arguments):
    return SimpleNamespace(id=call_id, type="function", function=SimpleNamespace(name=name, arguments=arguments))


class FakeCompletions:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeEmbeddings:
    def __init__(self):
        self.calls = []

    def create(self, model, input):  # noqa: A002 - mirrors the SDK signature
        self.calls.append(input)
        return SimpleNamespace(data=[SimpleNamespace(index=i, embedding=[0.1] * 8) for i in range(len(input))],
                               usage=SimpleNamespace(total_tokens=7 * len(input)))


class FakeClient:
    def __init__(self, chat_responses=()):
        self.completions = FakeCompletions(chat_responses)
        self.chat = SimpleNamespace(completions=self.completions)
        self.embeddings = FakeEmbeddings()


class FakeStore:
    """Returns fixed similarity hits."""

    def __init__(self, hits=()):
        self.hits = list(hits)

    def search(self, collection, vector, top_k):
        return [SimpleNamespace(score=score, payload=payload) for score, payload in self.hits][:top_k]


def hit(document="fees-and-charges.pdf", page=2, text="IMPS transfers cost Rs 5 per transaction.", idx=0):
    return {"document": document, "page": page, "blob_path": f"bank-policies/{document}",
            "chunk_id": f"{document}#p{page}-c{idx}", "chunk_index": idx, "text": text}


@pytest.fixture(scope="session", autouse=True)
def _db():
    from app.db import init_db
    init_db(retries=1)
    yield
