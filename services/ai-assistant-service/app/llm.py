"""Azure OpenAI client wrapper: chat completions + embeddings.

* endpoint, key, API version and deployment names come from environment variables;
* every call logs prompt / completion / total tokens read from the API `usage` field;
* 429 (rate limit), timeouts, connection errors and 5xx are retried with exponential
  back-off and jitter (honouring Retry-After);
* content-filter results (prompt rejected with code `content_filter`, or a completion
  with finish_reason `content_filter`) raise ContentFilteredError, never retried.
"""
from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import openai

from .config import Settings
from .core import log_event

log = logging.getLogger("llm")


class LLMError(Exception):
    def __init__(self, status_code: int, code: str, message: str):
        super().__init__(message)
        self.status_code, self.code, self.message = status_code, code, message


class ContentFilteredError(LLMError):
    def __init__(self, where: str):
        super().__init__(200, "CONTENT_FILTERED", f"Azure OpenAI content filter triggered on the {where}.")
        self.where = where


class LLMUnavailableError(LLMError):
    pass


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    embedding_tokens: int = 0
    llm_calls: int = 0
    embedding_calls: int = 0

    def add_chat(self, prompt: int, completion: int, total: int) -> None:
        self.prompt_tokens += prompt
        self.completion_tokens += completion
        self.total_tokens += total
        self.llm_calls += 1

    def add_embedding(self, tokens: int) -> None:
        self.embedding_tokens += tokens
        self.embedding_calls += 1

    def cost_usd(self, s: Settings) -> float:
        return round(self.prompt_tokens / 1e6 * s.price_input_per_1m
                     + self.completion_tokens / 1e6 * s.price_output_per_1m
                     + self.embedding_tokens / 1e6 * s.price_embedding_per_1m, 8)

    def as_dict(self, s: Settings) -> dict:
        return {"prompt_tokens": self.prompt_tokens, "completion_tokens": self.completion_tokens,
                "total_tokens": self.total_tokens, "embedding_tokens": self.embedding_tokens,
                "llm_calls": self.llm_calls, "embedding_calls": self.embedding_calls,
                "estimated_cost_usd": self.cost_usd(s)}


@dataclass
class ChatResult:
    content: Optional[str]
    finish_reason: str
    tool_calls: list = field(default_factory=list)
    message: Any = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    latency_ms: float = 0.0
    attempts: int = 1


def is_content_filter_error(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    if code == "content_filter":
        return True
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        inner = body.get("innererror") or {}
        if body.get("code") == "content_filter" or inner.get("code") == "ResponsibleAIPolicyViolation":
            return True
    return "content_filter" in str(exc) or "ResponsibleAIPolicyViolation" in str(exc)


def retry_after_seconds(exc: Exception) -> Optional[float]:
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None) or {}
    try:
        if headers.get("retry-after-ms"):
            return float(headers["retry-after-ms"]) / 1000
        if headers.get("retry-after"):
            return float(headers["retry-after"])
    except (TypeError, ValueError):
        return None
    return None


class AzureLLM:
    def __init__(self, s: Settings, client: Any = None, sleep: Callable[[float], None] = time.sleep):
        self.s = s
        self._client = client
        self._embed_client = None
        self._sleep = sleep

    @property
    def client(self):
        if self._client is None:
            if not self.s.azure_configured:
                raise LLMError(503, "AI_NOT_CONFIGURED",
                               "Azure OpenAI is not configured (set AZURE_OPENAI_* in .env).")
            self._client = openai.AzureOpenAI(azure_endpoint=self.s.azure_endpoint, api_key=self.s.azure_api_key,
                                              api_version=self.s.azure_api_version, max_retries=0,
                                              timeout=self.s.llm_timeout_seconds)
        return self._client

    @property
    def embed_client(self):
        """Embeddings may live in a second Azure OpenAI resource (e.g. another region);
        falls back to the chat resource when AZURE_OPENAI_EMBEDDING_ENDPOINT is not set."""
        if not self.s.embedding_endpoint:
            return self.client
        if self._embed_client is None:
            self._embed_client = openai.AzureOpenAI(
                azure_endpoint=self.s.embedding_endpoint, api_key=self.s.embedding_api_key or self.s.azure_api_key,
                api_version=self.s.embedding_api_version or self.s.azure_api_version, max_retries=0,
                timeout=self.s.llm_timeout_seconds)
        return self._embed_client

    # ----------------------------------------------------------------- retry policy
    def _backoff(self, attempt: int) -> float:
        return min(self.s.llm_backoff_max_seconds,
                   self.s.llm_backoff_base_seconds * (2 ** (attempt - 1))) + random.uniform(0, 0.25)

    def _with_retry(self, fn: Callable[[], Any], purpose: str) -> tuple[Any, int]:
        attempt = 0
        while True:
            attempt += 1
            try:
                return fn(), attempt
            except openai.BadRequestError as exc:
                if is_content_filter_error(exc):
                    log_event(log, "content_filter_prompt", logging.WARNING, purpose=purpose)
                    raise ContentFilteredError("prompt")
                log_event(log, "llm_bad_request", logging.ERROR, purpose=purpose, error=str(exc)[:300])
                raise LLMError(502, "AI_BAD_REQUEST", "The AI service rejected the request.")
            except (openai.AuthenticationError, openai.PermissionDeniedError, openai.NotFoundError) as exc:
                log_event(log, "llm_config_error", logging.ERROR, purpose=purpose, error=str(exc)[:300])
                raise LLMError(502, "AI_CONFIG_ERROR",
                               "Azure OpenAI rejected the credentials or deployment name.")
            except openai.RateLimitError as exc:
                if attempt > self.s.llm_max_retries:
                    raise LLMUnavailableError(429, "AI_RATE_LIMITED",
                                              "The AI service is busy (rate limited). Please try again shortly.")
                delay = min(retry_after_seconds(exc) or self._backoff(attempt), self.s.llm_backoff_max_seconds)
                log_event(log, "llm_retry", logging.WARNING, purpose=purpose, reason="429_rate_limit",
                          attempt=attempt, delay_s=round(delay, 2))
                self._sleep(delay)
            except (openai.APITimeoutError, openai.APIConnectionError) as exc:
                if attempt > self.s.llm_max_retries:
                    timeout = isinstance(exc, openai.APITimeoutError)
                    raise LLMUnavailableError(504 if timeout else 503, "AI_TIMEOUT" if timeout else "AI_UNAVAILABLE",
                                              "The AI service did not respond in time. Please try again.")
                delay = self._backoff(attempt)
                log_event(log, "llm_retry", logging.WARNING, purpose=purpose, reason=type(exc).__name__,
                          attempt=attempt, delay_s=round(delay, 2))
                self._sleep(delay)
            except openai.InternalServerError as exc:
                if attempt > self.s.llm_max_retries:
                    raise LLMUnavailableError(503, "AI_UNAVAILABLE", "The AI service is temporarily unavailable.")
                delay = self._backoff(attempt)
                log_event(log, "llm_retry", logging.WARNING, purpose=purpose, reason=f"{exc.status_code}_server_error",
                          attempt=attempt, delay_s=round(delay, 2))
                self._sleep(delay)

    # ----------------------------------------------------------------- chat
    def chat(self, messages: list[dict], *, temperature: float, top_p: float, max_tokens: int, purpose: str,
             json_mode: bool = False, tools: Optional[list] = None, tool_choice: Any = None,
             usage: Optional[Usage] = None) -> ChatResult:
        kwargs: dict[str, Any] = {"model": self.s.chat_deployment, "messages": messages, "temperature": temperature,
                                  "top_p": top_p, "max_tokens": max_tokens}
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = tool_choice or "auto"
        started = time.perf_counter()
        resp, attempts = self._with_retry(lambda: self.client.chat.completions.create(**kwargs), purpose)
        latency = round((time.perf_counter() - started) * 1000, 1)
        u = getattr(resp, "usage", None)
        pt, ct, tt = (u.prompt_tokens, u.completion_tokens, u.total_tokens) if u else (0, 0, 0)
        if usage is not None:
            usage.add_chat(pt, ct, tt)
        if not resp.choices:
            raise ContentFilteredError("prompt")
        choice = resp.choices[0]
        log_event(log, "llm_call", purpose=purpose, deployment=self.s.chat_deployment, prompt_tokens=pt,
                  completion_tokens=ct, total_tokens=tt, finish_reason=choice.finish_reason, latency_ms=latency,
                  attempts=attempts, temperature=temperature, top_p=top_p, max_tokens=max_tokens)
        if choice.finish_reason == "content_filter":
            raise ContentFilteredError("response")
        return ChatResult(content=choice.message.content, finish_reason=choice.finish_reason,
                          tool_calls=list(choice.message.tool_calls or []), message=choice.message,
                          prompt_tokens=pt, completion_tokens=ct, total_tokens=tt, latency_ms=latency,
                          attempts=attempts)

    # ----------------------------------------------------------------- embeddings
    def embed(self, texts: list[str], *, purpose: str, usage: Optional[Usage] = None) -> list[list[float]]:
        vectors: list[list[float]] = []
        batch = max(1, self.s.embed_batch_size)
        for i in range(0, len(texts), batch):
            chunk = texts[i:i + batch]
            started = time.perf_counter()
            resp, attempts = self._with_retry(
                lambda: self.embed_client.embeddings.create(model=self.s.embedding_deployment, input=chunk), purpose)
            tokens = getattr(getattr(resp, "usage", None), "total_tokens", 0) or 0
            if usage is not None:
                usage.add_embedding(tokens)
            log_event(log, "embedding_call", purpose=purpose, deployment=self.s.embedding_deployment,
                      inputs=len(chunk), total_tokens=tokens, attempts=attempts,
                      latency_ms=round((time.perf_counter() - started) * 1000, 1))
            vectors.extend(d.embedding for d in sorted(resp.data, key=lambda d: d.index))
        return vectors
