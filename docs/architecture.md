# Architecture: AI-enabled bank application on microservices

## 1. Overview

Tamarind Bay Bank's prototype has **eight independently deployable services**. Each service has its own
code base, its own container and its own data store. All of them sit behind a single API gateway.
Generative AI capabilities live in one service, `ai-assistant-service`, which uses:

- **Azure OpenAI** (one chat deployment and one embedding deployment);
- **Azure Blob Storage** for source documents, reached through `document-service`;
- **Qdrant** as the local vector database.

Everything runs locally with Docker Compose. Azure is used only for the model and the documents.

```mermaid
flowchart TB
  client["Client<br/>web UI at / · Postman · smoke test"] -->|HTTPS/JSON + JWT| gw[api-gateway<br/>routing · JWT check · rate limit · correlation id]
  gw -->|validate JWT| auth[auth-service]
  gw --> cust[customer-service]
  gw --> acct[account-service]
  gw --> txn[transaction-service]
  gw --> notif[notification-service]
  gw --> doc[document-service]
  gw --> ai[ai-assistant-service]
  auth --- authdb[(auth-db)]
  cust --- custdb[(customer-db)]
  acct --- acctdb[(account-db)]
  txn --- txndb[(transaction-db<br/>ledger + outbox)]
  notif --- notifdb[(notification-db)]
  ai --- aidb[(ai-audit-db)]
  ai --- qdrant[(Qdrant<br/>vectors + metadata)]
  doc --- blob[(Azure Blob Storage<br/>bank-policies)]
  acct -->|REST: profile exists?| cust
  txn -->|REST: owner, balance ops| acct
  ai -->|REST: list/read blobs| doc
  ai -->|REST: tools| acct
  ai -->|REST: tools| txn
  ai -->|chat + embeddings| aoai[[Azure OpenAI]]
  txn -- transfer.completed --> mq{{RabbitMQ<br/>topic exchange bank.events}}
  auth -- user.login --> mq
  mq --> notif
```

## 2. Service catalogue and data ownership

| Service | Responsibility | Own data store | Calls (sync REST) | Events |
|---|---|---|---|---|
| api-gateway | Single entry point, routing, JWT validation (via auth-service, 30 s cache), per-user/IP rate limit (120/min), strips spoofed identity headers, blocks `/internal/*`, correlation id, web UI | none | auth (validate), all services | – |
| auth-service | Register, login, JWT (HS256, 1 h) issue/validate, roles CUSTOMER/ADMIN, seeded admin | `auth-db`: users | – | publishes `user.login` |
| customer-service | Customer profile and KYC status | `customer-db`: customers | – | – |
| account-service | Open/list/view accounts; **single source of truth for balances**; atomic, idempotent balance operations | `account-db`: accounts, balance_operations | customer (profile exists) | – |
| transaction-service | Deposit, withdraw, transfer, statement; ledger with running balance; idempotency; outbox | `transaction-db`: ledger_entries, idempotency_records, outbox_events | account (owner, balance ops) | publishes `transfer.completed` |
| notification-service | Consumes events, records notifications (DB + file log) | `notification-db`: notifications; volume `/data/notifications.log` | – | consumes `transfer.completed`, `user.login` |
| document-service | Upload/list/fetch/delete policy documents (ADMIN) | **Azure Blob Storage**, container `bank-policies` | – | – |
| ai-assistant-service | Chat, RAG ingestion and query, prompt registry, guardrails, function calling, audit log | `ai-audit-db`: ai_audit_log, ingestion_runs; **Qdrant** collection `bank_policies` | document, account, transaction | – |

**No shared database.** Each PostgreSQL instance is a separate container with its own credentials and
volume, and it is reachable only by its own service. Data owned by another service is obtained **only
through that service's API**. For example, account-service asks customer-service whether a profile exists,
and the AI service reads blobs through document-service instead of holding Blob credentials. Sharing a
database would couple deployments and schemas, let one service bypass another's invariants (for example,
writing balances without the idempotency check), and turn one database outage into a system-wide outage.

## 3. Security model

1. The client logs in at `POST /auth/login` and receives a JWT containing `sub`, `role` and `exp`.
2. For every protected call, the gateway validates the token with `auth-service /auth/validate` (results
   are cached for up to 30 s), removes any client-supplied `X-User-*` header, and forwards `X-User-Id`,
   `X-User-Role`, `X-User-Email`, `X-Correlation-ID` and the **internal service token**.
3. Every backend service rejects any request (except `/health`) that lacks the internal service token, so
   nothing can bypass the gateway. Services check ownership themselves: a customer reading another customer's
   account gets **403** (B7). ADMIN-only operations use `require_admin`.
4. `/internal/*` endpoints are used only service-to-service; the gateway returns 404 for them.
5. Only the gateway port is published. The RabbitMQ and Qdrant consoles are bound to `127.0.0.1` for evidence
   screenshots only.

## 4. Core banking flows

### Transfer: atomic and idempotent (B4) with event-driven notification (B6)

```mermaid
sequenceDiagram
  participant C as Client
  participant G as api-gateway
  participant T as transaction-service
  participant A as account-service
  participant Q as RabbitMQ
  participant N as notification-service
  C->>G: POST /transactions/transfer {request_id, from, to, amount} + JWT
  G->>T: + X-User-Id, X-Correlation-ID, internal token
  T->>T: request_id already in idempotency_records? -> return stored result (replayed=true)
  T->>A: GET /internal/accounts/{from} (owner == caller? else 403)
  T->>A: GET /internal/accounts/{to}
  T->>A: POST /internal/balance-operations {operation_id=request_id, TRANSFER}
  A->>A: one DB transaction: SELECT … FOR UPDATE (ordered) · check funds · debit + credit · insert balance_operations row (PK = request_id)
  A-->>T: balances after (or stored result if replayed)
  T->>T: one DB transaction: idempotency record + 2 ledger rows (running balance) + outbox event
  T-->>C: 201 {transfer_id, from_balance_after, replayed:false}
  loop every 2 s (outbox relay)
    T->>Q: publish transfer.completed (persistent, publisher confirms)
  end
  Q->>N: deliver (at-least-once)
  N->>N: insert notification (unique event_id+user_id -> duplicates ignored), ack
```

- **Atomicity.** Both balances change in **one database transaction** inside account-service, which owns
  both rows. A failed transfer (for example, insufficient funds) changes nothing.
- **Idempotency.** It is enforced twice with the same key. transaction-service keeps idempotency records
  (the same id with a different payload gets 409), and account-service has a primary key on `operation_id`.
  If transaction-service crashes after the balance operation but before writing its ledger, the client
  retries with the same `request_id`. account-service then replays the stored result without moving money,
  and the ledger is written. Five concurrent duplicate requests produce exactly one debit (smoke test).
- **The notification never blocks the transfer.** The event is written to the outbox in the same commit as
  the ledger and published asynchronously.
  - *If notification-service is down*, events wait in the durable queue and are consumed when it returns.
  - *If RabbitMQ is down*, events wait in the outbox and the relay retries.
  - In the live trace, the transfer returned at 09:54:09.977 and the notification was recorded at
    09:54:10.745.

### Statement (B5)

`GET /accounts/{id}/statement?from=&to=` is routed by the gateway to transaction-service. Ownership is
checked through account-service. Rows come back newest first, and each carries `running_balance`, which is
the authoritative `balance_after` returned by account-service. The opening and closing balances of the range
are included.

## 5. Event flow

| Exchange | Type | Routing key | Producer | Queue (durable) | Consumer |
|---|---|---|---|---|---|
| `bank.events` | topic, durable | `transfer.completed` | transaction-service (outbox relay) | `notification-service.events` | notification-service |
| `bank.events` | topic, durable | `user.login` | auth-service (after the response) | `notification-service.events` | notification-service |

Messages are persistent JSON carrying `event_id` (also the AMQP `message_id`) and the `x-correlation-id`
header. Producers also declare the queue and its bindings, so no event is lost if the consumer has never
started. Consumption is at-least-once with an idempotent consumer. A malformed message is acknowledged and
logged; a database failure leads to a nack with requeue.

## 6. AI flows

### Chat (`POST /ai/chat`)

```mermaid
flowchart LR
  q[question] --> rl{per-user<br/>rate limit} -->|ok| sz{≤2000 chars<br/>≤512 tokens}
  sz --> pii[mask PII] --> inj{injection?}
  inj -->|yes| blocked[blocked + audit]
  inj -->|no| hum{asks for human?}
  hum -->|yes| esc[escalation ref + audit]
  hum -->|no| scope{scope check}
  scope -->|action / other customer / advice / off-topic| refuse[refusal + audit]
  scope -->|my transactions| explain[function-calling flow]
  scope -->|policy question| emb[embed question] --> search[Qdrant top-k] --> th{score ≥ threshold?}
  th -->|no| nf["not found (no model call)"]
  th -->|yes| ctx[context within token budget] --> llm[Azure OpenAI chat<br/>rag_answer.v3, JSON mode]
  llm --> val{schema valid?<br/>1 repair}
  val -->|no| esc
  val -->|yes| ground{citations ⊆ retrieved?}
  ground -->|no| nf
  ground -->|yes| conf{confidence ≥ 0.5?}
  conf -->|no| esc
  conf -->|yes| out[answer + citations + usage + disclaimer]
```

Every branch writes one audit record (see 06-governance).

### Ingestion (`POST /ai/ingest`, ADMIN)

For each blob listed by document-service: read the bytes, hash them, skip if unchanged, extract pages,
chunk them (sentence-aware, token-based, with overlap, never across pages), embed in batches, upsert with
deterministic IDs, then delete the old-version chunks. Chunks of blobs that were removed are deleted too.
The run report is stored in `ingestion_runs`. See 04-rag-evidence.

### Transaction explanation (function calling)

The model may call `list_my_accounts` and `get_recent_transactions(account_id, limit)`. The service executes
each call **as the authenticated user**: it checks ownership against account-service, fetches the ledger
from transaction-service, masks counterparties and returns minimal JSON. The model then writes the
explanation. Tool traces are returned and audited.

## 7. Cross-cutting concerns

- **Correlation IDs.** The gateway accepts or creates `X-Correlation-ID`. It is propagated on every REST call
  and in AMQP headers, logged on every JSON log line, echoed in responses and errors, and stored in
  notification and audit rows. This real trace of one transfer shows the same ID in four services:

  ```text
  api-gateway          http_request POST /transactions/transfer 201       cid=5f804005-…
  transaction-service  transfer_completed request_id=ba91d012-…          cid=5f804005-…
  account-service      GET /internal/accounts/… · operation_applied TRANSFER  cid=5f804005-…
  transaction-service  event_published transfer.completed                cid=5f804005-…
  notification-service event_consumed transfer.completed                 cid=5f804005-…
  ```
- **Structured errors.** Every error is `{"error": {"code", "message", "correlation_id", "details?"}}`. This
  covers validation (422), auth (401/403), business errors (`INSUFFICIENT_FUNDS` 422,
  `IDEMPOTENCY_KEY_REUSED` 409), upstream timeouts (504 `UPSTREAM_TIMEOUT`), unavailability (503) and
  unexpected exceptions (500).
- **Timeouts.** Service-to-service calls time out after 5 s (balance operations after 10 s); gateway → service
  after 15 s, and 300 s for AI ingestion; Azure OpenAI after 30 s with retries.
- **Health.** Every service exposes `/health` with dependency checks (database, broker, consumer, outbox,
  Blob, Qdrant, Azure configuration). It returns 503 when a critical dependency is down. `GET /health/all` on
  the gateway aggregates them all.

## 8. Deployment

`docker compose up -d --build` starts 16 containers: 8 services, 6 PostgreSQL databases, RabbitMQ and
Qdrant. Health checks with `depends_on: service_healthy` order the startup:

1. databases, RabbitMQ and Qdrant;
2. customer, auth, notification and document services;
3. account-service, then transaction-service;
4. ai-assistant-service;
5. the gateway.

Prompts are mounted read-only from `./prompts`. Data persists in named volumes, and `docker compose down -v`
resets everything.

**Moving to a managed environment.** The same images would run on Azure Container Apps or AKS.

- **Secrets:** move from `.env` to Azure Key Vault with managed identities. Use managed identity to access
  Azure OpenAI and Blob instead of keys.
- **Data:** each database becomes its own Azure Database for PostgreSQL (or a schema per service with
  separate credentials). RabbitMQ becomes Azure Service Bus, or stays as a managed RabbitMQ. Qdrant moves to
  Qdrant Cloud or Azure AI Search.
- **Scaling:** stateless services scale horizontally. The in-memory rate limiters and token cache move to
  Redis or API Management. The outbox relay needs leader election or `SKIP LOCKED`.
- **Monitoring:** JSON logs and correlation IDs feed Azure Monitor / Application Insights with OpenTelemetry
  traces. Add alerts on 5xx rate, outbox backlog, queue depth, AI token spend, `BLOCKED_INJECTION` spikes and
  PII-scan hits.
- **Edge:** add TLS everywhere, a WAF and API Management in front of the gateway.

## 9. Key design decisions

| Decision | Alternative | Why |
|---|---|---|
| Balances owned by account-service; transfer = one local DB transaction | Saga across account + transaction services | A transfer's two legs touch rows owned by one service, so a plain ACID transaction is simpler and safer than compensation logic |
| Transactional outbox | Publish directly after commit | No lost events when the broker is down; the API never waits for the broker |
| AI reads Blob via document-service | AI service holds Blob credentials | Keeps data ownership: one service owns the document store |
| Deterministic chunk IDs + content hash | Delete-all and re-ingest | Re-ingestion is idempotent and cheap: unchanged blobs cost no embedding tokens |
| Rule-based guardrails before the model | Rely on the system prompt | Deterministic, testable, zero cost, and blocked traffic never reaches the model |
| Python FastAPI everywhere | Mixed stack | One toolchain for a small team; services stay independent (own requirements, own image) |
