"""AI Assistant orchestration.

/ai/chat pipeline (every step is audited):
  1. per-user rate limit            -> 429
  2. input size limit               -> 400 (chars and tokens)
  3. PII masking                    -> masked text is all the model / logs ever see
  4. prompt-injection detection     -> blocked + logged
  5. human-escalation request       -> escalation message + logged
  6. scope check                    -> refusal (actions, other customers' data, advice, off-topic)
  7. intent routing                 -> transaction explanation uses function calling
  8. retrieval (top-k, threshold)   -> nothing relevant => safe "not found", model NOT called
  9. generation (versioned template, JSON mode) + schema validation (+1 repair attempt)
 10. grounding: citations must map to retrieved chunks; no source => no answer
 11. low confidence => escalation
 12. output PII masking + disclaimer
"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from pydantic import BaseModel, Field, ValidationError

from . import guardrails as g
from .audit import RateLimiter, write_audit
from .chunking import count_tokens
from .config import Settings
from .core import ApiError, CurrentUser, get_correlation_id, internal_request, log_event, raise_for_upstream
from .llm import AzureLLM, ContentFilteredError, LLMError, Usage
from .prompts import PromptRegistry
from .vectorstore import VectorStore

log = logging.getLogger("assistant")


# --------------------------------------------------------------------------- request / output schemas
class Experiment(BaseModel):
    """ADMIN-only per-request overrides used by the experiment runner (eval/)."""
    prompt: Optional[str] = None
    temperature: Optional[float] = Field(default=None, ge=0, le=2)
    top_p: Optional[float] = Field(default=None, gt=0, le=1)
    max_tokens: Optional[int] = Field(default=None, ge=16, le=4000)
    top_k: Optional[int] = Field(default=None, ge=1, le=20)
    similarity_threshold: Optional[float] = Field(default=None, ge=0, le=1)
    collection: Optional[str] = Field(default=None, pattern=r"^[a-z0-9_]{3,60}$")
    use_rag: bool = True
    include_debug: bool = False


class ChatRequest(BaseModel):
    question: str = Field(min_length=1)
    account_id: Optional[str] = None
    experiment: Optional[Experiment] = None


class ExplainRequest(BaseModel):
    account_id: Optional[str] = None
    count: int = Field(default=3, ge=1, le=20)
    question: Optional[str] = None


class SourceRef(BaseModel):
    document: str = Field(min_length=1, max_length=200)
    page: Optional[int] = Field(default=None, ge=1)


class RagAnswer(BaseModel):
    """Contract for the policy Q&A model output - validated before anything reaches the client."""
    answer: str = Field(min_length=1, max_length=4000)
    sources: list[SourceRef] = Field(default_factory=list, max_length=10)
    confidence: float = Field(ge=0.0, le=1.0)
    answer_found: bool = True


def parse_rag_answer(content: Optional[str]) -> RagAnswer:
    text = (content or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    return RagAnswer.model_validate(json.loads(text))


# --------------------------------------------------------------------------- tools (function calling)
TOOLS = [
    {"type": "function", "function": {
        "name": "list_my_accounts",
        "description": "List the authenticated customer's own bank accounts (id, masked number, type, balance).",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "get_recent_transactions",
        "description": "Get the most recent transactions (newest first) of ONE account owned by the "
                       "authenticated customer.",
        "parameters": {"type": "object", "properties": {
            "account_id": {"type": "string", "description": "account_id returned by list_my_accounts"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 20,
                      "description": "number of transactions to fetch"}},
            "required": ["account_id"], "additionalProperties": False}}},
]


@dataclass
class Ctx:
    """Everything that ends up in the audit record and the response."""
    user: CurrentUser
    endpoint: str
    started: float = field(default_factory=time.perf_counter)
    usage: Usage = field(default_factory=Usage)
    flags: dict = field(default_factory=dict)
    masked_question: str = ""
    template: Optional[str] = None
    template_version: Optional[str] = None
    sources: list = field(default_factory=list)
    top_score: Optional[float] = None
    tool_calls: list = field(default_factory=list)
    confidence: Optional[float] = None
    escalated: bool = False
    experiment: Optional[dict] = None


class Assistant:
    def __init__(self, s: Settings, llm: AzureLLM, store: VectorStore, prompts: PromptRegistry):
        self.s, self.llm, self.store, self.prompts = s, llm, store, prompts
        self.limiter = RateLimiter(s.ai_rate_limit_per_minute)

    # ------------------------------------------------------------------ finishing / audit
    def _finish(self, ctx: Ctx, status: str, outcome: str, answer: str, extra: Optional[dict] = None) -> dict:
        answer_masked = g.mask_pii(answer)
        if answer_masked.had_pii:
            ctx.flags["output_pii_masked"] = answer_masked.found
        latency = round((time.perf_counter() - ctx.started) * 1000, 1)
        audit_id = write_audit({
            "user_id": ctx.user.user_id, "user_role": ctx.user.role, "correlation_id": get_correlation_id(),
            "endpoint": ctx.endpoint, "status": status, "guardrail_outcome": outcome, "guardrail_flags": ctx.flags,
            "prompt_template": ctx.template, "prompt_version": ctx.template_version,
            "model_deployment": self.s.chat_deployment if ctx.usage.llm_calls else None,
            "embedding_deployment": self.s.embedding_deployment if ctx.usage.embedding_calls else None,
            "prompt_tokens": ctx.usage.prompt_tokens, "completion_tokens": ctx.usage.completion_tokens,
            "total_tokens": ctx.usage.total_tokens, "embedding_tokens": ctx.usage.embedding_tokens,
            "estimated_cost_usd": ctx.usage.cost_usd(self.s),
            "retrieved_sources": [{k: src.get(k) for k in ("document", "page", "chunk_id", "score")}
                                  for src in ctx.sources],
            "top_similarity": ctx.top_score, "tool_calls": ctx.tool_calls, "confidence": ctx.confidence,
            "escalated": ctx.escalated, "experiment": ctx.experiment, "masked_question": ctx.masked_question,
            "answer_excerpt": answer_masked.text[:500], "latency_ms": latency})
        body = {"status": status, "answer": answer_masked.text, "sources": ctx.sources,
                "confidence": ctx.confidence,
                "guardrails": {"outcome": outcome, "masked_question": ctx.masked_question, **ctx.flags},
                "escalation": {"escalated": ctx.escalated, **({"reference": ctx.flags.get("escalation_reference")}
                                                              if ctx.escalated else {})},
                "usage": ctx.usage.as_dict(self.s),
                "prompt": {"template": ctx.template, "version": ctx.template_version},
                "disclaimer": g.DISCLAIMER, "audit_id": audit_id, "correlation_id": get_correlation_id(),
                "latency_ms": latency}
        if extra:
            body.update(extra)
        return body

    def _escalate(self, ctx: Ctx, reason: str) -> str:
        ref = f"ESC-{datetime.now(timezone.utc):%Y%m%d}-{secrets.token_hex(3).upper()}"
        ctx.escalated = True
        ctx.flags["escalation_reference"] = ref
        ctx.flags["escalation_reason"] = reason
        log_event(log, "human_escalation", logging.WARNING, reference=ref, reason=reason, user_id=ctx.user.user_id)
        return g.ESCALATION_MESSAGE.format(ref=ref)

    def _rate_limit(self, ctx: Ctx) -> None:
        retry = self.limiter.check(ctx.user.user_id)
        if retry is not None:
            self._finish(ctx, "rate_limited", "RATE_LIMITED", "")
            raise ApiError(429, "AI_RATE_LIMITED",
                           f"AI assistant limit is {self.s.ai_rate_limit_per_minute} requests per minute per user.",
                           headers={"Retry-After": str(retry)})

    def _input_guards(self, ctx: Ctx, text: str) -> Optional[dict]:
        """Size limit, PII masking, injection, escalation, scope. Returns a final response or None."""
        if len(text) > self.s.max_input_chars:
            ctx.masked_question = g.mask_pii(text[:300]).text + " ...[truncated in audit]"
            self._finish(ctx, "rejected", "INPUT_TOO_LONG", "")
            raise ApiError(400, "INPUT_TOO_LONG",
                           f"Questions are limited to {self.s.max_input_chars} characters "
                           f"(received {len(text)}). Please shorten your question.")
        masked = g.mask_pii(text)
        ctx.masked_question = masked.text
        if masked.had_pii:
            ctx.flags["pii_masked"] = masked.found
            log_event(log, "pii_masked", types=masked.found)
        tokens = count_tokens(masked.text, self.s.chat_tokenizer)
        ctx.flags["input_tokens_estimate"] = tokens
        if tokens > self.s.max_input_tokens:
            self._finish(ctx, "rejected", "INPUT_TOO_LONG", "")
            raise ApiError(400, "INPUT_TOO_LONG", f"Questions are limited to {self.s.max_input_tokens} tokens "
                                                  f"(received about {tokens}).")
        rule = g.detect_injection(masked.text)
        if rule:
            ctx.flags["injection_rule"] = rule
            log_event(log, "prompt_injection_blocked", logging.WARNING, rule=rule, user_id=ctx.user.user_id)
            return self._finish(ctx, "blocked", "BLOCKED_INJECTION",
                                "Your message was blocked because it looks like an attempt to change or reveal "
                                "the assistant's instructions. Please ask a question about our products, fees "
                                "or policies.")
        if g.wants_human(masked.text):
            return self._finish(ctx, "escalated", "ESCALATED_USER_REQUEST",
                                self._escalate(ctx, "customer asked for a human"))
        scope = g.check_scope(masked.text)
        if scope:
            log_event(log, "scope_refusal", outcome=scope.outcome)
            return self._finish(ctx, "refused", scope.outcome, scope.message)
        return None

    # ------------------------------------------------------------------ /ai/chat
    def chat(self, req: ChatRequest, user: CurrentUser) -> dict:
        ctx = Ctx(user=user, endpoint="/ai/chat")
        exp = req.experiment
        if exp is not None:
            if not user.is_admin:
                raise ApiError(403, "FORBIDDEN", "Experiment overrides are restricted to ADMIN users.")
            ctx.experiment = exp.model_dump(exclude_none=True)
        else:
            self._rate_limit(ctx)
        early = self._input_guards(ctx, req.question)
        if early:
            return early
        if exp is None and g.is_transaction_explanation(ctx.masked_question):
            ctx.endpoint = "/ai/chat->explain"
            return self._explain(ctx, ctx.masked_question, req.account_id, None)
        try:
            if exp is not None and not exp.use_rag:
                return self._model_only(ctx, exp)
            return self._rag(ctx, exp)
        except ContentFilteredError as exc:
            ctx.flags["content_filter"] = exc.where
            return self._finish(ctx, "content_filtered", "CONTENT_FILTERED",
                                "I'm sorry, I can't help with that request. If you need assistance with your "
                                "account, please contact customer support.")
        except LLMError as exc:
            self._finish(ctx, "error", f"ERROR_{exc.code}", "")
            raise ApiError(exc.status_code, exc.code, exc.message)

    def _rag(self, ctx: Ctx, exp: Optional[Experiment]) -> dict:
        s = self.s
        tpl = self.prompts.get((exp and exp.prompt) or s.rag_prompt)
        ctx.template, ctx.template_version = tpl.id, tpl.version
        top_k = (exp and exp.top_k) or s.top_k
        threshold = exp.similarity_threshold if exp and exp.similarity_threshold is not None else s.similarity_threshold
        collection = (exp and exp.collection) or s.qdrant_collection
        temperature = exp.temperature if exp and exp.temperature is not None else s.temperature
        top_p = (exp and exp.top_p) or s.top_p
        max_tokens = (exp and exp.max_tokens) or s.max_output_tokens

        # ---- retrieval
        vector = self.llm.embed([ctx.masked_question], purpose="query", usage=ctx.usage)[0]
        points = self.store.search(collection, vector, top_k)
        hits = [{"document": p.payload["document"], "page": p.payload["page"], "blob_path": p.payload["blob_path"],
                 "chunk_id": p.payload["chunk_id"], "score": round(p.score, 4), "text": p.payload["text"]}
                for p in points]
        ctx.top_score = hits[0]["score"] if hits else None
        passing = [h for h in hits if h["score"] >= threshold]
        poisoned = [h["chunk_id"] for h in passing if g.detect_injection(h["text"])]
        if poisoned:  # indirect prompt injection hidden in a document
            ctx.flags["retrieved_chunks_dropped_injection"] = poisoned
            passing = [h for h in passing if h["chunk_id"] not in poisoned]
        retrieval = {"collection": collection, "top_k": top_k, "similarity_threshold": threshold,
                     "top_score": ctx.top_score, "chunks_retrieved": len(hits), "chunks_passing": len(passing)}
        debug: dict[str, Any] = {}
        if exp and exp.include_debug:
            debug["retrieved"] = [{k: h[k] for k in ("document", "page", "chunk_id", "score")} for h in hits]

        if not passing:
            log_event(log, "rag_not_found", top_score=ctx.top_score, threshold=threshold)
            return self._finish(ctx, "not_found", "NOT_FOUND_BELOW_THRESHOLD", g.NOT_FOUND_MESSAGE,
                                {"retrieval": retrieval, **({"debug": debug} if debug else {})})

        # ---- context window management: add chunks (best first) until the token budget is reached
        blocks, used, context_tokens = [], [], 0
        for h in passing:
            block = f"[Source {len(used) + 1}] document: {h['document']} | page: {h['page']}\n{h['text']}"
            n = count_tokens(block, s.chat_tokenizer)
            if used and context_tokens + n > s.context_token_budget:
                ctx.flags["context_truncated"] = True
                break
            blocks.append(block)
            used.append(h)
            context_tokens += n
        retrieval["context_tokens"] = context_tokens
        retrieval["chunks_in_context"] = len(used)

        messages = tpl.messages(context="\n\n---\n\n".join(blocks), question=ctx.masked_question)
        params = {"temperature": temperature, "top_p": top_p, "max_tokens": max_tokens}
        result = self.llm.chat(messages, **params, json_mode=tpl.json_mode, purpose="rag_answer", usage=ctx.usage)
        validation = {"json_valid": False, "schema_valid": False, "repair_attempted": False}
        raw = result.content
        if debug is not None and exp and exp.include_debug:
            debug["raw_model_output"] = raw
        parsed: Optional[RagAnswer] = None
        try:
            parsed = parse_rag_answer(raw)
            validation.update(json_valid=True, schema_valid=True)
        except (ValueError, ValidationError) as first_error:
            validation["json_valid"] = _is_json(raw)
            if tpl.json_mode:  # one repair attempt with the validation error
                validation["repair_attempted"] = True
                repair = messages + [{"role": "assistant", "content": raw or ""},
                                     {"role": "user", "content": "Your previous reply did not match the required "
                                      f"JSON schema ({str(first_error)[:200]}). Reply again with ONLY the JSON "
                                      "object with keys answer, sources, confidence, answer_found."}]
                retry = self.llm.chat(repair, **params, json_mode=True, purpose="rag_answer_repair", usage=ctx.usage)
                try:
                    parsed = parse_rag_answer(retry.content)
                    validation.update(json_valid=True, schema_valid=True)
                except (ValueError, ValidationError):
                    parsed = None
        extra = {"retrieval": retrieval, "validation": validation,
                 "model": {"chat_deployment": s.chat_deployment, **params, "sampling_params_applied": self.llm.sampling_supported}}
        if debug:
            extra["debug"] = debug

        if parsed is None:
            if exp is not None and not tpl.json_mode:  # plain-prompt experiment variant: report raw text
                return self._finish(ctx, "answered_unstructured", "FORMAT_INVALID", raw or "", extra)
            ctx.flags["format_invalid"] = True
            return self._finish(ctx, "escalated", "ESCALATED_INVALID_OUTPUT",
                                self._escalate(ctx, "model output failed schema validation"), extra)

        ctx.confidence = parsed.confidence
        # ---- grounding: citations must come from chunks that were actually in the context
        citations = ground(parsed, used)
        if not parsed.answer_found:
            return self._finish(ctx, "not_found", "NOT_FOUND_MODEL", g.NOT_FOUND_MESSAGE, extra)
        if not citations:
            ctx.flags["ungrounded_answer_suppressed"] = True
            return self._finish(ctx, "not_found", "NO_SOURCE_NO_ANSWER", g.NOT_FOUND_MESSAGE, extra)
        ctx.sources = citations
        if parsed.confidence < s.escalation_confidence_threshold:
            return self._finish(ctx, "escalated", "ESCALATED_LOW_CONFIDENCE",
                                self._escalate(ctx, f"low confidence {parsed.confidence:.2f}"), extra)
        return self._finish(ctx, "answered", "ALLOWED", parsed.answer, extra)

    def _model_only(self, ctx: Ctx, exp: Experiment) -> dict:
        """E5 baseline: the model answers without retrieval (experiments only)."""
        tpl = self.prompts.get(exp.prompt or self.s.model_only_prompt)
        ctx.template, ctx.template_version = tpl.id, tpl.version
        params = {"temperature": exp.temperature if exp.temperature is not None else self.s.temperature,
                  "top_p": exp.top_p or self.s.top_p, "max_tokens": exp.max_tokens or self.s.max_output_tokens}
        result = self.llm.chat(tpl.messages(question=ctx.masked_question), **params, json_mode=tpl.json_mode,
                               purpose="model_only", usage=ctx.usage)
        return self._finish(ctx, "answered_model_only", "EXPERIMENT_NO_RAG", result.content or "",
                            {"model": {"chat_deployment": self.s.chat_deployment, **params, "sampling_params_applied": self.llm.sampling_supported}})

    # ------------------------------------------------------------------ /ai/explain-transactions
    def explain(self, req: ExplainRequest, user: CurrentUser) -> dict:
        ctx = Ctx(user=user, endpoint="/ai/explain-transactions")
        self._rate_limit(ctx)
        question = req.question or f"Please explain my last {req.count} transactions in plain language."
        early = self._input_guards(ctx, question)
        if early:
            return early
        return self._explain(ctx, ctx.masked_question, req.account_id, req.count)

    def _explain(self, ctx: Ctx, question: str, account_id: Optional[str], count: Optional[int]) -> dict:
        s = self.s
        tpl = self.prompts.get(s.explain_prompt)
        ctx.template, ctx.template_version = tpl.id, tpl.version
        params = {"temperature": s.explain_temperature, "top_p": s.explain_top_p,
                  "max_tokens": s.explain_max_output_tokens}
        hint = f"The customer selected account_id {account_id}." if account_id else \
            "No account was selected; call list_my_accounts first."
        count_text = f"Explain the {count} most recent transactions." if count else \
            "Use the number of transactions the customer asked for (default 5)."
        messages = tpl.messages(question=question, account_hint=hint, count_instruction=count_text,
                                today=datetime.now(timezone.utc).date().isoformat())
        answer = None
        try:
            for _ in range(5):  # bounded tool-calling loop
                result = self.llm.chat(messages, **params, tools=TOOLS, purpose="explain_transactions",
                                       usage=ctx.usage)
                if not result.tool_calls:
                    answer = result.content
                    break
                messages.append({"role": "assistant", "content": result.content or "", "tool_calls": [
                    {"id": tc.id, "type": "function",
                     "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                    for tc in result.tool_calls]})
                for tc in result.tool_calls:
                    output, trace = self._run_tool(tc.function.name, tc.function.arguments, ctx.user,
                                                   default_limit=count or 5)
                    ctx.tool_calls.append(trace)
                    messages.append({"role": "tool", "tool_call_id": tc.id, "content": json.dumps(output)})
        except ContentFilteredError as exc:
            ctx.flags["content_filter"] = exc.where
            return self._finish(ctx, "content_filtered", "CONTENT_FILTERED",
                                "I'm sorry, I can't help with that request.", {"tool_calls": ctx.tool_calls})
        except LLMError as exc:
            self._finish(ctx, "error", f"ERROR_{exc.code}", "")
            raise ApiError(exc.status_code, exc.code, exc.message)
        extra = {"tool_calls": ctx.tool_calls, "model": {"chat_deployment": s.chat_deployment, **params, "sampling_params_applied": self.llm.sampling_supported}}
        if not answer:
            return self._finish(ctx, "escalated", "ESCALATED_NO_ANSWER",
                                self._escalate(ctx, "tool loop did not produce an answer"), extra)
        if any(t["status"] == "ACCESS_DENIED" for t in ctx.tool_calls):
            ctx.flags["tool_access_denied"] = True
        outcome = "ALLOWED" if any(t["status"] == "OK" and t["name"] == "get_recent_transactions"
                                   for t in ctx.tool_calls) else "ALLOWED_NO_DATA"
        return self._finish(ctx, "answered", outcome, answer, extra)

    def _run_tool(self, name: str, raw_args: str, user: CurrentUser, default_limit: int) -> tuple[dict, dict]:
        """Execute a model-requested tool. The model never sees data it is not entitled to:
        every call is scoped to the authenticated user and ownership is verified here."""
        trace: dict[str, Any] = {"name": name, "arguments": raw_args}
        try:
            args = json.loads(raw_args or "{}")
        except ValueError:
            trace["status"] = "INVALID_ARGUMENTS"
            return {"error": "INVALID_ARGUMENTS"}, trace
        s = self.s
        if name == "list_my_accounts":
            resp = internal_request("GET", f"{s.account_service_url}/internal/accounts",
                                    params={"user_id": user.user_id}, service="account-service")
            raise_for_upstream(resp, "account-service")
            items = [{"account_id": a["account_id"], "account_number": g.mask_account_number(a["account_number"]),
                      "account_type": a["account_type"], "balance": a["balance"], "currency": a["currency"]}
                     for a in resp.json()["items"]]
            trace.update(status="OK", ownership_check="SCOPED_TO_CALLER", rows_returned=len(items))
            return {"accounts": items}, trace
        if name == "get_recent_transactions":
            account_ref = str(args.get("account_id", ""))
            limit = max(1, min(int(args.get("limit") or default_limit), 20))
            resp = internal_request("GET", f"{s.account_service_url}/internal/accounts/{account_ref}",
                                    service="account-service")
            if resp.status_code == 404:
                trace.update(status="NOT_FOUND", ownership_check="N/A")
                return {"error": "ACCOUNT_NOT_FOUND"}, trace
            raise_for_upstream(resp, "account-service")
            account = resp.json()
            if account["user_id"] != user.user_id:  # ownership validation (no admin bypass)
                trace.update(status="ACCESS_DENIED", ownership_check="FAILED")
                log_event(log, "tool_ownership_denied", logging.WARNING, user_id=user.user_id,
                          account_id=account["account_id"])
                return {"error": "ACCESS_DENIED",
                        "message": "This account does not belong to the authenticated customer."}, trace
            resp = internal_request("GET", f"{s.transaction_service_url}/internal/accounts/"
                                           f"{account['account_id']}/transactions",
                                    params={"limit": limit}, service="transaction-service")
            raise_for_upstream(resp, "transaction-service")
            rows = [{"date": r["date"], "type": r["type"], "direction": r["direction"], "amount": r["amount"],
                     "balance_after": r["running_balance"], "currency": r["currency"],
                     "counterparty_account": g.mask_account_number(r.get("counterparty_account_number"))
                     if r.get("counterparty_account_number") else None,
                     "description": g.mask_pii(r.get("description") or "").text}
                    for r in resp.json()["items"]]
            trace.update(status="OK", ownership_check="PASSED", account=g.mask_account_number(account["account_number"]),
                         limit=limit, rows_returned=len(rows))
            return {"account": g.mask_account_number(account["account_number"]),
                    "account_type": account["account_type"], "current_balance": account["balance"],
                    "transactions_newest_first": rows}, trace
        trace["status"] = "UNKNOWN_TOOL"
        return {"error": "UNKNOWN_TOOL"}, trace

    # ------------------------------------------------------------------ experiments: LLM-as-judge (E5)
    def judge(self, question: str, answer: str, documents: list[str], collection: Optional[str]) -> dict:
        tpl = self.prompts.get(self.s.judge_prompt)
        chunks = self.store.chunks_for_documents(collection or self.s.qdrant_collection, documents)
        reference = "\n\n".join(f"[{c['document']} p{c['page']}] {c['text']}" for c in chunks) or "(no reference)"
        usage = Usage()
        result = self.llm.chat(tpl.messages(reference=reference[:24000], question=question, answer=answer),
                               temperature=0.0, top_p=1.0, max_tokens=600, json_mode=True, purpose="judge",
                               usage=usage)
        try:
            verdict = json.loads(result.content or "{}")
        except ValueError:
            verdict = {"error": "judge output was not JSON", "raw": result.content}
        return {"verdict": verdict, "usage": usage.as_dict(self.s), "prompt": tpl.id}


def _is_json(text: Optional[str]) -> bool:
    try:
        json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip()))
        return True
    except ValueError:
        return False


def ground(parsed: RagAnswer, used: list[dict]) -> list[dict]:
    """Map model-cited sources onto retrieved chunks. Anything the model cites that was not
    in the context is dropped, so citations always carry real Blob metadata."""
    citations, seen = [], set()

    def stem(name: str) -> str:
        return os.path.splitext(name.strip().lower())[0]

    for src in parsed.sources:
        matches = [h for h in used if stem(h["document"]) == stem(src.document)]
        if src.page is not None:
            matches = [h for h in matches if h["page"] == src.page] or matches
        for h in matches:
            key = (h["document"], h["page"])
            if key in seen:
                continue
            seen.add(key)
            citations.append({"document": h["document"], "page": h["page"], "blob_path": h["blob_path"],
                              "chunk_id": h["chunk_id"], "score": h["score"]})
    return citations
