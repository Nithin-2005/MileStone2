# 05 · Gen AI experimentation

## Method

- **Evaluation set:** [`eval/eval_set.json`](../eval/eval_set.json) (and `eval_set.csv`) has 22 fixed questions
  with expected answers written from our own documents:
  - 12 answerable, including multi-page and multi-document questions;
  - 3 unanswerable;
  - 2 prompt-injection attacks;
  - 1 out-of-scope question, 1 PII question, 1 action request, 1 other-customer data request and 1 human
    escalation.
- **Runner:** [`eval/run_experiments.py`](../eval/run_experiments.py) calls the live system through the
  gateway. Each experiment changes **one variable** through ADMIN-only per-request overrides of `/ai/chat`
  (`experiment: {prompt | temperature | top_k | collection | use_rag | similarity_threshold}`). Everything
  else stays at the configured value. Experiment traffic is flagged in the audit log and excluded from the
  production cost figures.
- **Metrics** (computed in code, not by hand):
  - *Accuracy*: an answerable question is correct when the answer is returned *and* every expected-fact
    regex matches (e.g. `\b45\b` for the 45-day dispute window);
  - *Unanswerable → not found*: the safe response was returned;
  - *Format compliance*: the reply passed `RagAnswer` schema validation;
  - *Retrieval hit rate*: every expected document appears in the top-k retrieved chunks;
  - *Consistency*: mean pairwise `difflib` similarity of 5 repeated answers;
  - *Unsupported statements*: an LLM judge (`judge_unsupported.v1`, temperature 0) checks each statement
    against the reference document;
  - *Tokens, latency and cost per 1,000 questions*: taken from the `usage` field of each response.
- **Log:** one row per variant, with date, configuration, result and conclusion, is appended to
  [`eval/results/experiment_log.csv`](../eval/results/experiment_log.csv). Per-question details go to
  `eval/results/<EXP>_details.csv`. The tables below are regenerated from the same run.

```bash
python eval/run_experiments.py            # E6, E1-E5 and the full evaluation (≈ 300 model calls, < USD 0.20 on gpt-4o-mini)
python eval/run_experiments.py --only E4  # a single experiment
```

> **Status.** The runner writes real results into the blocks below. Until it has been run against your
> Azure OpenAI deployment, each block says "not generated yet". Do **not** fill the blocks by hand.

## E6 · Similarity-threshold calibration (run first)

Embedding models differ in how high a relevant match scores: text-embedding-3 scores are much lower than
ada-002's, so the suggested 0.75 would reject almost everything. We ask every RAG question with
threshold 0 and record the best cosine score. The threshold is set between the lowest answerable score and
the highest unanswerable score. That threshold is then used by E1–E5.

<!-- AUTO:E6 -->
_Not generated yet._
<!-- /AUTO:E6 -->

## E1 · Prompt design: plain vs structured vs few-shot

Variable: `rag_answer.v1` (plain) → `v2` (structured system prompt + JSON contract) → `v3` (v2 + 2 few-shot
examples). Measure: accuracy on the test set and format compliance.

<!-- AUTO:E1 -->
_Not generated yet._
<!-- /AUTO:E1 -->

## E2 · Temperature 0.0 / 0.3 / 0.7 / 1.0

Variable: temperature (top_p fixed at 0.9). The same 3 questions are asked 5 times each. Measure:
consistency of repeated answers.

<!-- AUTO:E2 -->
_Not generated yet._
<!-- /AUTO:E2 -->

## E3 · Chunk size

Variable: chunk size / overlap, at **150/20, 300/40 and 600/80 tokens**. Each variant is ingested into its
own Qdrant collection from the same blobs. Chunks never cross a page so that citations stay exact. Our
pages are 150–400 tokens long, so 600- and 1,000-token chunks would produce identical one-chunk-per-page
collections; the range was therefore moved down to where the variable actually changes the index. Measure:
retrieval hit rate and answer correctness.

<!-- AUTO:E3 -->
_Not generated yet._
<!-- /AUTO:E3 -->

## E4 · Top-k 2 / 4 / 8

Variable: number of retrieved chunks. Measure: accuracy vs prompt tokens (cost) vs latency.

<!-- AUTO:E4 -->
_Not generated yet._
<!-- /AUTO:E4 -->

## E5 · Grounding: with RAG vs model only

Variable: retrieval on/off (`model_only.v1` has no context). Measure: number of statements not supported
by the bank's documents, judged per answer against the expected source document.

<!-- AUTO:E5 -->
_Not generated yet._
<!-- /AUTO:E5 -->

## Full evaluation (production configuration, customer path)

All 22 questions are sent as a normal CUSTOMER, so the guardrails and the per-user rate limit apply,
using the configuration in `.env`.

<!-- AUTO:EVAL -->
_Not generated yet._
<!-- /AUTO:EVAL -->

## Recommended configuration

<!-- AUTO:RECOMMENDATION -->
_Not generated yet. The runner writes the evidence-based values here and to
`eval/results/recommended_config.env`._
<!-- /AUTO:RECOMMENDATION -->

### Final configuration and justification

The committed defaults in `.env.example` are the **starting configuration**:

```env
RAG_PROMPT=rag_answer.v3
TEMPERATURE=0.1
TOP_P=0.9
TOP_K=4
CHUNK_SIZE_TOKENS=600
CHUNK_OVERLAP_TOKENS=80
SIMILARITY_THRESHOLD=0.45
```

These are the reasons for each starting value. The runner's recommendation above overrides them where the
measured evidence differs.

- **v3**: the JSON contract is required for validated citations, and the "not found" few-shot example
  teaches the safe refusal. Its cost is about 200 tokens per question (see 02).
- **Temperature 0.1**: policy answers must be repeatable.
- **Top-k 4**: covers the multi-document questions at about 1.8k prompt tokens.
- **600/80 chunks**: one coherent page section per chunk with 13 % overlap.
- **Threshold 0.45**: suits text-embedding-3-small. E6 replaces it with the measured value.

After running the experiments, copy `eval/results/recommended_config.env` into `.env` and `.env.example`,
re-ingest if the chunk size changed, re-run `--only EVAL`, and commit the results.
