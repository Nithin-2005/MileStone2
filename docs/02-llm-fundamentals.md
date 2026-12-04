# 02 · LLM fundamentals in practice

## Tokens, context window, hallucination and grounding

**Tokens.** A model reads and writes *tokens*: sub-word pieces, roughly 4 characters of English each.
"How many days do I have to dispute a card transaction?" is 12 tokens. Each Azure OpenAI deployment is
billed per input (prompt) token and per output (completion) token. Latency also grows with tokens, so token
counts are the unit of both cost and speed.

**Context window.** This is the maximum number of tokens (prompt + completion) the model can attend to in
one call. Everything the model "knows" about the request must fit in it: system prompt, few-shot examples,
retrieved chunks, the question and the answer. Overflowing it causes errors or silent truncation.
Approaching it raises cost, slows responses and can lower answer quality, because relevant facts get
buried among irrelevant ones.

**Hallucination.** An LLM generates the most plausible continuation; it does not look facts up. When it
lacks the fact, it can still produce a fluent, confident and wrong answer. In a bank this could be an
invented fee, an interest rate or a dispute deadline.

**Why grounding is required in a bank.** Answers about fees, rates, time limits and liability have
financial and regulatory consequences, and they change over time. Grounding (RAG) supplies the current
approved text in the prompt and constrains the model to it. The model must cite the document and page,
and must say "not found" when the context does not contain the answer. Our service enforces this in code,
not only in the prompt:

- no chunk above the similarity threshold → "not found" **without calling the model**;
- the model's cited sources must match chunks that were actually retrieved;
- no valid source → no answer.

Experiment E5 measures the difference between grounded and ungrounded answers.

## How the service handles tokens, limits and parameters

| Concern | Implementation | Where |
|---|---|---|
| Token accounting | `prompt_tokens`, `completion_tokens`, `total_tokens` are read from the API `usage` field of **every** chat call. Embedding tokens are read from every embedding call. Each call writes a structured `llm_call` / `embedding_call` log line. Totals are returned in every `/ai/chat` response (`usage`) and stored in the audit log | `app/llm.py`, `app/audit.py` |
| Cost | Per request: `prompt × input price + completion × output price + embedding × embedding price` (USD per 1M tokens, configurable). `GET /ai/usage` aggregates the audit log into **cost per 1,000 questions** | `Usage.cost_usd`, `usage_summary` |
| Maximum input size | Questions over **2,000 characters** (`MAX_INPUT_CHARS`) or **512 tokens** (`MAX_INPUT_TOKENS`, counted with `o200k_base`) are **rejected** with HTTP 400 `INPUT_TOO_LONG`. We reject rather than truncate: cutting a question can change its meaning (e.g. drop a "not"). A real customer question is far below 2,000 characters, and the cap also blocks prompt-stuffing attacks | `Assistant._input_guards` |
| Context budget | Retrieved chunks are added best-first until `CONTEXT_TOKEN_BUDGET` (3,000 tokens) is reached. With 600-token chunks and top-k = 4 the worst case is about 2,400 context + 600 template tokens, well within the window and cheap | `Assistant._rag` |
| Output size | `max_tokens` is capped per task, so cost and latency are bounded | `.env` |

### Generation parameters per task (all configurable through environment variables)

| Task | temperature | top_p | max_tokens | Why |
|---|---|---|---|---|
| Policy Q&A (`TEMPERATURE`, `TOP_P`, `MAX_OUTPUT_TOKENS`) | **0.1** | 0.9 | 500 | Factual, repeatable answers that quote numbers exactly. Low temperature keeps the same question giving the same answer (E2). 500 tokens is enough for a ≤120-word JSON answer, with headroom |
| Transaction explanation (`EXPLAIN_*`) | **0.3** | 0.9 | 600 | Facts come from tool data, so a little variety makes the wording natural without risk to the numbers. Longer output covers one bullet per transaction |
| Experiment judge (E5) | 0.0 | 1.0 | 600 | An evaluator must be deterministic |

We change temperature **or** top_p, not both: top_p stays at 0.9 and temperature is the tuned variable.
Reasoning-model deployments (o-series) do not accept these parameters; use a chat model such as
`gpt-4o-mini`.

## Cost estimate per 1,000 questions

**Pre-deployment estimate** (token counts measured with the real templates and real chunks, tokenizer
`o200k_base`; prices are the configured defaults for *gpt-4o-mini* at USD 0.15 / 1M input and
USD 0.60 / 1M output tokens, and *text-embedding-3-small* at USD 0.02 / 1M). **Confirm these prices on the
Azure OpenAI pricing page for your region and deployment type, and set them in `.env`.**

| Configuration | Prompt tokens / question | Completion (est.) | Cost / 1,000 questions |
|---|---|---|---|
| v3 prompt, top-k = 2 | ~1,165 | ~80 | ≈ USD 0.22 |
| **v3 prompt, top-k = 4 (default)** | **~1,835** | ~80 | **≈ USD 0.32** |
| v3 prompt, top-k = 8 | ~2,740 | ~80 | ≈ USD 0.46 |
| v1 plain prompt, top-k = 4 | ~1,228 | ~80 | ≈ USD 0.23 |

Questions blocked or refused by guardrails, and "not found" answers below the threshold, cost **zero** chat
tokens. The model is never called for them.

**Measured cost** (from the audit log of the live system, `GET /ai/usage`, written by
`scripts/export_evidence.py`):

<!-- AUTO:COST -->
_Generated by `scripts/export_evidence.py` on 2026-12-04 11:06 UTC from the audit log (experiment traffic excluded). Prices USD/1M tokens: {"input": 2.2, "output": 8.8, "embedding": 0.1}._

| Endpoint | Requests | Requests that called the model | Avg prompt tokens | Avg completion tokens | Embedding tokens | Total cost USD | Cost / 1,000 requests (incl. blocked) | Cost / 1,000 model-answered questions |
|---|---|---|---|---|---|---|---|---|
| `/ai/chat` | 138 | 11 | 136.1 | 4.9 | 121 | 0.027934 | 0.2024 | **2.5394** |
| `/ai/explain-transactions` | 4 | 3 | 1341.0 | 167.5 | 0 | 0.017697 | 4.4242 | **5.8989** |
<!-- /AUTO:COST -->

### How token logs changed design decisions

1. **Few-shot examples cost about 200 extra prompt tokens (~11 %) on every question.** We keep them only if
   E1 shows they improve accuracy or format compliance. The JSON-validation repair call doubles the cost of
   a question, so reducing invalid JSON matters for cost too.
2. **Top-k drives cost almost linearly.** Going from 4 to 8 chunks adds about 900 tokens (+50 %) per
   question. E4 picks the smallest k that keeps accuracy.
3. **Guardrails run before retrieval.** Injection, scope and threshold checks happen before the chat model
   is called, so abusive or unanswerable traffic costs nothing.
