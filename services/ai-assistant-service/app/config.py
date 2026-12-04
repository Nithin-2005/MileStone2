"""All AI behaviour is configured through environment variables (see .env.example).
Values here are defaults only; the committed final configuration lives in .env.example
and is justified in docs/05-experiments.md."""
from __future__ import annotations

import os
from dataclasses import dataclass


def _s(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _f(name: str, default: float) -> float:
    return float(os.getenv(name, str(default)))


def _i(name: str, default: int) -> int:
    return int(os.getenv(name, str(default)))


@dataclass(frozen=True)
class Settings:
    # Azure OpenAI (the only model provider)
    azure_endpoint: str = _s("AZURE_OPENAI_ENDPOINT")
    azure_api_key: str = _s("AZURE_OPENAI_API_KEY")
    azure_api_version: str = _s("AZURE_OPENAI_API_VERSION", "2024-10-21")
    chat_deployment: str = _s("AZURE_OPENAI_CHAT_DEPLOYMENT")
    embedding_deployment: str = _s("AZURE_OPENAI_EMBEDDING_DEPLOYMENT")
    # optional: embedding deployment in a SECOND Azure OpenAI resource (e.g. another region).
    # Empty = same resource as the chat deployment.
    embedding_endpoint: str = _s("AZURE_OPENAI_EMBEDDING_ENDPOINT")
    embedding_api_key: str = _s("AZURE_OPENAI_EMBEDDING_API_KEY")
    embedding_api_version: str = _s("AZURE_OPENAI_EMBEDDING_API_VERSION")

    # dependencies
    document_service_url: str = _s("DOCUMENT_SERVICE_URL", "http://document-service:8000")
    account_service_url: str = _s("ACCOUNT_SERVICE_URL", "http://account-service:8000")
    transaction_service_url: str = _s("TRANSACTION_SERVICE_URL", "http://transaction-service:8000")
    qdrant_url: str = _s("QDRANT_URL", "http://qdrant:6333")
    qdrant_collection: str = _s("QDRANT_COLLECTION", "bank_policies")
    blob_container: str = _s("AZURE_STORAGE_CONTAINER", "bank-policies")

    # RAG
    chunk_size_tokens: int = _i("CHUNK_SIZE_TOKENS", 600)
    chunk_overlap_tokens: int = _i("CHUNK_OVERLAP_TOKENS", 80)
    top_k: int = _i("TOP_K", 4)
    similarity_threshold: float = _f("SIMILARITY_THRESHOLD", 0.45)
    context_token_budget: int = _i("CONTEXT_TOKEN_BUDGET", 3000)
    embed_batch_size: int = _i("EMBED_BATCH_SIZE", 16)

    # generation: policy Q&A (RAG) — low temperature for factual, repeatable answers
    temperature: float = _f("TEMPERATURE", 0.1)
    top_p: float = _f("TOP_P", 0.9)
    max_output_tokens: int = _i("MAX_OUTPUT_TOKENS", 500)
    # generation: transaction explanation — slightly warmer for natural wording
    explain_temperature: float = _f("EXPLAIN_TEMPERATURE", 0.3)
    explain_top_p: float = _f("EXPLAIN_TOP_P", 0.9)
    explain_max_output_tokens: int = _i("EXPLAIN_MAX_OUTPUT_TOKENS", 600)

    # input limits (LLM fundamentals: protect the context window and cost)
    max_input_chars: int = _i("MAX_INPUT_CHARS", 2000)
    max_input_tokens: int = _i("MAX_INPUT_TOKENS", 512)
    chat_tokenizer: str = _s("CHAT_TOKENIZER", "o200k_base")
    embedding_tokenizer: str = _s("EMBEDDING_TOKENIZER", "cl100k_base")

    # prompts
    prompts_dir: str = _s("PROMPTS_DIR", "/app/prompts")
    rag_prompt: str = _s("RAG_PROMPT", "rag_answer.v3")
    explain_prompt: str = _s("EXPLAIN_PROMPT", "explain_transactions.v1")
    model_only_prompt: str = _s("MODEL_ONLY_PROMPT", "model_only.v1")
    judge_prompt: str = _s("JUDGE_PROMPT", "judge_unsupported.v1")

    # resilience
    llm_timeout_seconds: float = _f("LLM_TIMEOUT_SECONDS", 30)
    llm_max_retries: int = _i("LLM_MAX_RETRIES", 3)
    llm_backoff_base_seconds: float = _f("LLM_BACKOFF_BASE_SECONDS", 1.0)
    llm_backoff_max_seconds: float = _f("LLM_BACKOFF_MAX_SECONDS", 20.0)

    # governance
    ai_rate_limit_per_minute: int = _i("AI_RATE_LIMIT_PER_MINUTE", 10)
    escalation_confidence_threshold: float = _f("ESCALATION_CONFIDENCE_THRESHOLD", 0.5)

    # cost estimation (USD per 1M tokens) - set to the current Azure price of YOUR deployment
    price_input_per_1m: float = _f("PRICE_INPUT_PER_1M_TOKENS", 0.15)
    price_output_per_1m: float = _f("PRICE_OUTPUT_PER_1M_TOKENS", 0.60)
    price_embedding_per_1m: float = _f("PRICE_EMBEDDING_PER_1M_TOKENS", 0.02)

    @property
    def azure_configured(self) -> bool:
        values = (self.azure_endpoint, self.azure_api_key, self.chat_deployment, self.embedding_deployment)
        return all(v and "<" not in v for v in values)

    def public_view(self) -> dict:
        """Non-secret effective configuration (shown in the demo)."""
        return {
            "chat_deployment": self.chat_deployment, "embedding_deployment": self.embedding_deployment,
            "api_version": self.azure_api_version, "vector_db": "qdrant", "collection": self.qdrant_collection,
            "blob_container": self.blob_container,
            "rag": {"chunk_size_tokens": self.chunk_size_tokens, "chunk_overlap_tokens": self.chunk_overlap_tokens,
                    "top_k": self.top_k, "similarity_threshold": self.similarity_threshold,
                    "context_token_budget": self.context_token_budget},
            "generation": {
                "policy_qa": {"temperature": self.temperature, "top_p": self.top_p,
                              "max_tokens": self.max_output_tokens, "prompt": self.rag_prompt},
                "transaction_explanation": {"temperature": self.explain_temperature, "top_p": self.explain_top_p,
                                            "max_tokens": self.explain_max_output_tokens,
                                            "prompt": self.explain_prompt}},
            "limits": {"max_input_chars": self.max_input_chars, "max_input_tokens": self.max_input_tokens,
                       "ai_rate_limit_per_minute": self.ai_rate_limit_per_minute,
                       "escalation_confidence_threshold": self.escalation_confidence_threshold},
            "pricing_usd_per_1m_tokens": {"input": self.price_input_per_1m, "output": self.price_output_per_1m,
                                          "embedding": self.price_embedding_per_1m},
            "azure_openai_configured": self.azure_configured,
        }


settings = Settings()
