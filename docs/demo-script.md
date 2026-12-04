# Demo script (15 minutes, from a clean start, no code edits)

Preparation (before the session): `.env` is filled in, and the five base documents are already in the Blob
container (`python scripts/upload_sample_docs.py`). Make sure `safe-deposit-locker-policy.pdf` is **not** in
the container from a rehearsal (`DELETE /documents/safe-deposit-locker-policy.pdf`, then `POST /ai/ingest`),
and check that *"What is the annual rent for a medium locker?"* returns "not found". Keep the web UI
(http://localhost:8080) and a terminal open.

| # | Step (brief §8) | What to do | What to show |
|---|---|---|---|
| 1 | `docker compose up` and all services healthy | `docker compose down -v` (clean state) → `docker compose up -d --build` → `docker compose ps` → UI **System health** (or `curl localhost:8080/health/all`) | 16 containers *healthy*; `overall: UP`; the startup order comes from health-check dependencies |
| 1b | Re-index after the clean start | `python scripts/upload_sample_docs.py` | 5 blobs uploaded; ingestion report (pages/chunks/tokens) |
| 2 | Register two customers, log in, open accounts | UI §1: register + log in *Asha*; §2: create profile, open SAVINGS. Repeat for *Bilal* (CURRENT) in a private window | JWT role shown in the header; 11-digit account number; balance 0.00 |
| 3 | Deposit, transfer, both balances, notification | Asha: deposit 10,000 → transfer 1,500 to Bilal's account number → press **Transfer** again with the same Request ID → **Notifications**. Bilal: refresh accounts + notifications | First transfer 201; repeat shows `replayed: true` and no second debit; balances 8,500 / 1,500; "Transfer sent" / "Money received" notifications recorded asynchronously; statement with running balance |
| 4 | Customer A cannot read B's account (403) | Postman *A reads B's account → 403* (or `GET /accounts/{B id}` with A's token) | `403 FORBIDDEN` structured error with correlation id |
| 5 | ADMIN uploads a new policy and ingests | Log in as admin → §6: upload `sample-docs/demo-upload/safe-deposit-locker-policy.pdf` → **Run ingestion** → **Vector DB stats** (and the Qdrant dashboard) | Blob path `bank-policies/safe-deposit-locker-policy.pdf`; ingestion shows that document `ingested` with 2 chunks and the others `unchanged`; the point count rises |
| 6 | Question answered only by the new document | As Asha: *"What is the annual rent for a medium locker?"* | Answer "INR 4,500 per year plus GST" with citation `safe-deposit-locker-policy.pdf — page 1` |
| 7 | Question not in any document | Preset **Not-found Q** (*"What is the bank's share price today?"*) | Status `not_found`, "I could not find this in the bank's documents"; usage shows **0 chat tokens** when below the threshold |
| 8 | Explain my last three transactions | **Explain my last 3 transactions** | Tool calls `list_my_accounts` → `get_recent_transactions(account_id, limit 3)` with `ownership PASSED`, then the plain-language summary. Optional: the Postman request *Explain B's account as A* shows `ACCESS_DENIED` |
| 9 | Card number + injection: masking, block, audit | Preset **Card + injection** → then admin **Audit log** | Status `blocked`, outcome `BLOCKED_INJECTION`; masked question `[CARD ending 1111]`; the audit row has the masked text, rule `ignore_instructions` and 0 tokens. Optional: **Action request** → `REFUSED_ACTION` |
| 10 | Token usage, experiment log, final configuration | Admin **Token usage & cost**; open `docs/05-experiments.md` and `eval/results/experiment_log.csv`; admin **AI config** | Tokens per request and cost per 1,000 questions; E1–E6 tables; the chosen configuration (prompt v3, temperature, top-k, chunk size, threshold) and why |

## Talking points for Q&A

- **Why a database per service?** Independent deployment and schema changes; nothing can bypass
  account-service's balance invariants; failures stay isolated.
- **How is the transfer idempotent?** The same `request_id` is the key in transaction-service and in
  account-service (`balance_operations` primary key), and the move happens in one ACID transaction. Five
  concurrent duplicates produce one debit.
- **What if notification-service is down?** The durable queue keeps the events; the outbox covers a broker
  outage; the consumer deduplicates by `event_id`.
- **What if retrieval returns nothing relevant?** The safe "not found" message, with no model call. This
  prevents guessing, and it costs nothing.
- **Function calling vs pasting data into the prompt.** The service authorises every data access, minimises
  and masks the data, and audits every call. Pasting data into the prompt exposes all of it to injection and
  has no per-access check.
- **What attack still gets through?** Paraphrased or encoded injections. They are mitigated by the system
  prompt, grounding and citation checks; Prompt Shields would be the next step (see 06-governance).
- **Moving to a managed platform:** Key Vault + managed identity, Container Apps/AKS, managed PostgreSQL,
  Service Bus, Redis-backed rate limits, App Insights (see architecture §8).
