# Bank GenAI Capstone: AI-enabled bank on microservices

A retail-bank prototype for the fictional **Tamarind Bay Bank**. It has eight FastAPI microservices behind an
API gateway, one PostgreSQL database per service, RabbitMQ events and a **Generative-AI assistant**:

- RAG over policy documents stored in **Azure Blob Storage**, using **Azure OpenAI** and a local **Qdrant**
  vector database;
- function calling to explain a customer's own transactions;
- guardrails, an audit log and controlled experiments.

The whole system starts locally with one command.

| | |
|---|---|
| Architecture | [docs/architecture.md](docs/architecture.md) |
| Use cases · LLM fundamentals · Prompts | [01](docs/01-use-cases.md) · [02](docs/02-llm-fundamentals.md) · [03](docs/03-prompt-engineering.md) |
| RAG evidence · Experiments · Governance | [04](docs/04-rag-evidence.md) · [05](docs/05-experiments.md) · [06](docs/06-governance.md) |
| Demo script (section 8 of the brief) | [docs/demo-script.md](docs/demo-script.md) |
| API collection | [postman/bank-genai.postman_collection.json](postman/bank-genai.postman_collection.json) |

```
api-gateway :8080 ─┬─ auth-service ──────── auth-db            (users, JWT, roles)
                   ├─ customer-service ──── customer-db        (profile, KYC)
                   ├─ account-service ───── account-db         (accounts, balances, idempotent balance ops)
                   ├─ transaction-service ─ transaction-db     (ledger, statement, outbox) ──► RabbitMQ
                   ├─ notification-service  notification-db    ◄── transfer.completed, user.login
                   ├─ document-service ──── Azure Blob Storage (container bank-policies)
                   └─ ai-assistant-service ─ Qdrant + ai-audit-db + Azure OpenAI (chat + embeddings)
```

## 1. Prerequisites

- **Docker Desktop** (or Docker Engine) with Compose v2, and about 4 GB free RAM.
- **Python 3.9+** on the host, for the helper scripts (standard library only). Without Python, run them in
  a container: `docker run --rm --network host -v "$PWD":/w -w /w python:3.12-slim python scripts/<script>.py`.
- An **Azure subscription** with access to Azure OpenAI and a Storage account.

## 2. Azure setup (one time)

### 2.1 Azure OpenAI: a chat deployment and an embedding deployment

1. Azure portal → **Create a resource** → *Azure OpenAI* → choose a region that offers the models → create.
2. Open the resource → **Go to Azure AI Foundry portal** → **Deployments** → **Deploy model** →
   **Deploy base model**:
   - **Chat:** `gpt-4o-mini`, deployment type *Global Standard*. Name it e.g. `chat-gpt4o-mini`.
     Use a non-reasoning chat model: the service sets `temperature`, `top_p` and `max_tokens`.
   - **Embeddings:** `text-embedding-3-small`. Name it e.g. `embed-3-small`.
3. Resource → **Keys and Endpoint**: copy the **Endpoint** (`https://<resource>.openai.azure.com/`) and
   **Key 1**.
4. API version: `2024-10-21` (GA) works for chat, JSON mode, tools and embeddings.

Azure CLI equivalent:

```bash
az cognitiveservices account create -n <aoai-name> -g <rg> -l <region> --kind OpenAI --sku S0
az cognitiveservices account deployment create -n <aoai-name> -g <rg> --deployment-name chat-gpt4o-mini \
  --model-name gpt-4o-mini --model-version 2024-07-18 --model-format OpenAI --sku-name GlobalStandard --sku-capacity 50
az cognitiveservices account deployment create -n <aoai-name> -g <rg> --deployment-name embed-3-small \
  --model-name text-embedding-3-small --model-version 1 --model-format OpenAI --sku-name Standard --sku-capacity 50
az cognitiveservices account keys list -n <aoai-name> -g <rg>
```

The content filter is on by default (the *Default* policy). The service handles filtered prompts and
responses.

### 2.2 Azure Blob Storage: the `bank-policies` container

1. Azure portal → **Storage accounts** → **Create** (Standard, LRS is enough).
2. Storage account → **Data storage → Containers** → **+ Container** → name **`bank-policies`**, private
   access. document-service also creates the container automatically if it is missing.
3. Storage account → **Security + networking → Access keys** → copy a **Connection string**.

```bash
az storage account create -n <storagename> -g <rg> -l <region> --sku Standard_LRS
az storage container create --name bank-policies --account-name <storagename> --auth-mode login
az storage account show-connection-string -n <storagename> -g <rg> -o tsv
```

## 3. Configure

```bash
git clone <repo-url> bank-genai-capstone && cd bank-genai-capstone
python scripts/init_env.py        # creates .env with random JWT/DB/broker/admin secrets and prints the admin login
```

Edit `.env` and fill in the five `AZURE_OPENAI_*` values and `AZURE_STORAGE_CONNECTION_STRING`. If you
prefer, copy `.env.example` to `.env` and replace every `<placeholder>` by hand. `.env` is git-ignored;
never commit it.

If ports 8080, 15672 or 6333 are already in use, change `GATEWAY_PORT`, `RABBITMQ_MGMT_PORT` or `QDRANT_PORT`
in `.env`.

## 4. Start the whole system (one command)

```bash
docker compose up -d --build
```

The first build takes a few minutes. Compose waits for each database, RabbitMQ and Qdrant to be healthy
before starting the services that depend on them, and the gateway starts last. Check the result:

```bash
docker compose ps                         # all 16 containers "healthy"
curl http://localhost:8080/health/all     # {"overall": "UP", ...}
```

- Web UI: **http://localhost:8080/**
- RabbitMQ console: http://localhost:15672 (user/password from `.env`)
- Qdrant dashboard: http://localhost:6333/dashboard

## 5. Load the policy documents into Blob Storage and index them

```bash
python scripts/upload_sample_docs.py      # uploads the 5 documents through document-service, then POST /ai/ingest
```

The report lists, for each blob, the pages, chunks, tokens and status. Running it again uploads the same
bytes, and ingestion reports `unchanged` with `chunks_added: 0`.

## 6. Tests

```bash
python scripts/smoke_test.py              # end-to-end: B1-B7, events, correlation ids, guardrails, RAG (if Azure configured)
docker compose run --rm --no-deps -e DATABASE_URL=sqlite:////tmp/t.db ai-assistant-service python -m pytest -q tests
python eval/run_experiments.py            # experiments E1-E6 + full evaluation -> docs/05, eval/results/
python scripts/export_evidence.py         # audit sample, token usage/cost, vector stats -> docs/evidence/
```

The Postman collection can be run top to bottom: set the `adminPassword` collection variable first.

## 7. Using the API

All calls go through the gateway at `http://localhost:8080`, using `Authorization: Bearer <token>` from
`POST /auth/login`.

| Service | Endpoints |
|---|---|
| auth | `POST /auth/register`, `POST /auth/login`, `GET /auth/validate`, `GET /auth/me` |
| customer | `POST /customers`, `GET /customers/me`, `PUT /customers/me`, `GET /customers` (ADMIN), `PATCH /customers/{id}/kyc` (ADMIN) |
| account | `POST /accounts`, `GET /accounts`, `GET /accounts/{id or number}` |
| transaction | `POST /transactions/deposit`, `/withdraw`, `/transfer` (with `request_id`), `GET /accounts/{id}/statement?from=&to=` |
| notification | `GET /notifications` (`?all=true` for ADMIN) |
| document (ADMIN) | `POST /documents` (multipart), `GET /documents`, `GET /documents/{name}`, `DELETE /documents/{name}` |
| ai-assistant | `POST /ai/chat`, `POST /ai/explain-transactions`, `POST /ai/ingest` (ADMIN), `GET /ai/vector-stats`, `/ai/audit`, `/ai/usage`, `/ai/ingestion-runs` (ADMIN), `GET /ai/config`, `GET /ai/prompts`, `POST /ai/experiments/judge` (ADMIN) |
| all | `GET /health`; gateway `GET /health/all` |

## 8. Repository layout

```
docker-compose.yml  .env.example  README.md
services/<8 services>/      Dockerfile, requirements.txt, app/ (each service has its own code base)
prompts/                    versioned prompt templates + CHANGELOG
sample-docs/                bank policy documents (PDF, DOCX, TXT); demo-upload/ holds the live-demo document
eval/                       eval_set.json/.csv, run_experiments.py, results/
docs/                       01-06, architecture, demo script, evidence/
postman/                    API collection
scripts/                    init_env, upload_sample_docs, smoke_test, export_evidence, generate_sample_docs
```

## 9. Troubleshooting

| Symptom | Fix |
|---|---|
| `Set INTERNAL_SERVICE_TOKEN in .env` | Run `python scripts/init_env.py` (or copy `.env.example` to `.env` and fill it in) |
| `ports are not available` | Change `GATEWAY_PORT` / `RABBITMQ_MGMT_PORT` / `QDRANT_PORT` in `.env` |
| `/health/all` shows `azure_openai: not_configured` | Fill in all `AZURE_OPENAI_*` values and run `docker compose up -d` |
| `AI_CONFIG_ERROR` | Wrong key, endpoint or deployment name; check the deployment names in Azure AI Foundry |
| Every question returns "not found" | Run ingestion first (`/ai/vector-stats` shows the chunk count); calibrate `SIMILARITY_THRESHOLD` with `eval/run_experiments.py --only E6` |
| `BLOB_NOT_CONFIGURED` / `BLOB_UNAVAILABLE` | Check `AZURE_STORAGE_CONNECTION_STRING` and the storage account firewall |
| Start from a clean state | `docker compose down -v` (removes all data volumes), then `docker compose up -d --build` |

## Security notes

- No secrets in the repository: `.env` is ignored, and `.env.example` contains placeholders only.
- Only the gateway is exposed. Backend services reject requests without the internal service token.
- Self-registration always creates CUSTOMER users; the ADMIN user is seeded from `.env`.
