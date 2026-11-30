# StockSense

**An AI-assisted inventory system for small shops, built on Google Cloud.**

Small shops receive supplier invoices (PDFs or photos) and type every item into their stock system by hand. With StockSense, the shop owner uploads an invoice, **Gemini reads it**, and **stock updates automatically**. Items that can't be matched are flagged for review.

> **Why this project exists:** It's a hands-on practice project to apply what I learned in Google Cloud's infrastructure courses: Cloud Run, Cloud SQL, private networking, IAM, Pub/Sub, CI/CD with GitHub Actions, and Workload Identity Federation. The app is intentionally small; the focus is a clean, secure, production-style cloud setup.

**Status:** Phases 1–4 of 6 complete (running in separate **dev** and **prod** projects). Next: alerts and observability, then Terraform.

**New: [StockSense Assistant](#stocksense-assistant-ai-agent)**, a LangGraph agent that answers stock questions and resolves invoice lines **only after the owner approves** (v1, running locally).

---

## How it works

1. The owner adds products, each with a **low-stock limit**
2. Sales reduce stock (`POST /stock/out`)
3. The owner requests a **signed URL** and uploads a supplier invoice **directly to Cloud Storage**
4. The upload publishes an event to **Pub/Sub**, which pushes it to the **worker**
5. The worker sends the invoice to **Gemini on Vertex AI**, which extracts items and quantities
6. Matched items **increase stock**; unknown items are marked **needs review**
7. The owner checks the result with `GET /invoices/{id}`

---

## Architecture

```mermaid
flowchart LR
    owner["Shop owner (Postman / API docs)"]

    subgraph gh["GitHub"]
        repo["Repository"]
        actions["GitHub Actions (CI/CD)"]
    end

    subgraph gcp["Google Cloud project (dev and prod)"]
        api["Cloud Run: api-service"]
        worker["Cloud Run: worker-service"]
        migrate["Cloud Run job: migrations"]
        bucket[("Cloud Storage: invoices")]
        pubsub["Pub/Sub: invoice-uploaded"]
        gemini["Vertex AI: Gemini"]
        secrets["Secret Manager"]
        ar["Artifact Registry"]

        subgraph vpc["Custom VPC"]
            sql[("Cloud SQL: PostgreSQL (private IP)")]
        end
    end

    owner -->|"HTTPS + API key"| api
    owner -->|"upload with signed URL"| bucket
    api -->|"signed URL"| owner
    api --> sql
    bucket -->|"object created"| pubsub
    pubsub -->|"authenticated push"| worker
    worker -->|"read invoice"| bucket
    worker -->|"extract items"| gemini
    worker -->|"update stock"| sql
    migrate --> sql
    api -.-> secrets
    worker -.-> secrets

    repo --> actions
    actions -->|"Workload Identity Federation (no keys)"| ar
    actions -->|"deploy"| api
    actions -->|"deploy"| worker
    actions -->|"run"| migrate
```

### CI/CD pipeline

```mermaid
flowchart LR
    pr["Pull request"] --> ci["CI: ruff lint, Alembic check, pytest with Postgres 16"]
    ci -->|"merge to main"| build["Build image (tagged with commit SHA)"]
    build --> push["Push to Artifact Registry"]
    push --> mig["Run migrations (Cloud Run job, inside the VPC)"]
    mig --> dev["Deploy to dev + smoke test"]
    dev --> approve{"Manual approval"}
    approve --> prod["Promote the SAME image to prod"]
```

---

## Google Cloud services

| Service | Used for |
|---|---|
| **Cloud Run** | `api-service` and `worker-service` (scale to zero) |
| **Cloud Run jobs** | Database migrations, run inside the VPC |
| **Cloud SQL (PostgreSQL)** | Main database, **private IP only** |
| **VPC** | Custom network, Private Services Access for Cloud SQL, Direct VPC egress from Cloud Run |
| **Cloud Storage** | Invoice files, uploaded directly with **signed URLs** |
| **Pub/Sub** | Bucket notifications, pushed to the worker with an authenticated push subscription |
| **Vertex AI (Gemini)** | Extracting items from invoices |
| **Secret Manager** | Database password and API key |
| **Artifact Registry** | Docker images, with a cleanup policy |
| **IAM + Workload Identity Federation** | Least-privilege service accounts; GitHub deploys with **no service account keys** |

---

## Security and IAM

- **One service account per component** (api, worker, CI/CD), each with only the roles it needs, granted on **specific resources** where possible
- **No service account key files anywhere**: Cloud Run uses attached service accounts, and GitHub Actions uses **Workload Identity Federation**
- WIF access is restricted by **numeric repository ID** (provider condition + IAM binding)
- **Separate dev and prod projects**, each with its own VPC, database, and service accounts
- A separate **developer account** tests least privilege: broad access in dev, **read-only in prod**, and no Gemini access in prod
- Pull-request CI runs **without any cloud credentials**
- `main` is protected: changes require a pull request with passing checks

---

## Key design decisions

| Decision | Why |
|---|---|
| **Two services (api + worker), not full microservices** | Split by workload: fast user requests vs slow background AI processing |
| **One shared database** | Simpler and cheaper at this scale (a deliberate trade-off) |
| **Cloud Run instead of GKE** | Scale to zero and far less to manage for two services |
| **Signed URL uploads** | Files go straight to Cloud Storage, not through the API |
| **Idempotent invoice processing** | Pub/Sub can deliver a message more than once; an invoice must never be counted twice |
| **Migrations as a Cloud Run job** | Runs inside the VPC, so the database never needs a public IP |
| **Build once, promote to prod** | Prod runs the exact image that was tested in dev |
| **Simple item matching (v1)** | The focus is cloud + CI/CD practice; unknown SKUs go to "needs review" |

**Deliberately not used:** Spanner, Bigtable, AlloyDB (built for much larger scale), Filestore (no shared file system needed), and organization policies/folders (require an organization domain).

## StockSense Assistant (AI agent)

A chat assistant for the shop owner, in its own service (`services/assistant`). It answers questions like *"What's running low?"* and fixes invoice lines that need review, but **every change waits for the owner's approval**.

```mermaid
flowchart LR
    start(("question")) --> llm["llm (Gemini)"]
    llm -->|"read calls"| read["read_tools"]
    llm -->|"any write call"| pause{{"PAUSE: owner approves, edits or rejects"}}
    pause --> write["write_tools"]
    llm -->|"no calls"| answer(("answer"))
    read --> llm
    write --> llm
```

- **An agent, not a workflow:** the model chooses which tools to call. The invoice worker stays a fixed workflow, because its steps never change.
- **Tools call the StockSense API**, never the database. Locking, the `stock_movements` audit trail and the `UNIQUE` guards apply to the agent too. No SQL is written by the model.
- **Reads run freely; writes pause.** The graph stops before `write_tools`. The owner can approve, edit the arguments (for example, a different SKU), or reject. A rejection becomes a tool result, so the model explains it and nothing changes.
- **Durable threads:** every step is a checkpoint in Postgres (`stocksense_assistant`, a separate database). A paused approval survives a restart, and two clicks on "approve" can't run a change twice (Postgres advisory lock per thread).
- **Streaming:** answers arrive token by token as Server-Sent Events.

| Tool | Kind | Calls |
|---|---|---|
| `list_low_stock` | read | `GET /products?low_stock=true` |
| `get_product` | read | `GET /products/{sku}` |
| `list_review_items` | read | `GET /invoices/review-items` |
| `get_invoice` | read | `GET /invoices/{id}` |
| `search_products` | read | the assistant's own `product_embeddings` table (pgvector) |
| `resolve_review_item` | **write (needs approval)** | `POST /invoices/{id}/items/{line_no}/resolve` |

### Product search (RAG with pgvector)

Suppliers rarely write a product the way the shop names it: *"Basmathi Rice 1kg"*, *"Red dhal 500g"*, *"Mysore parippu"*. Exact-SKU matching sends these lines to "needs review". `search_products` finds the product **by meaning**:

1. `make embed-sync` reads every product **through the API** and embeds its name with `gemini-embedding-2` (768 dimensions). Only new or renamed products are embedded again.
2. The vectors live in `product_embeddings` in the assistant's own database (pgvector, HNSW index, cosine distance). It is a search copy: the API still owns products and stock.
3. At search time the owner's or invoice's words are embedded and the 3 closest products are returned with a score.
4. **Code decides whether a match is clear** (score ≥ 0.74 and at least 0.05 ahead of the runner-up), not the model. The agent proposes a fix only when the owner asked for one **and** the match is clear; otherwise it shows the options and asks. Every proposal still waits for approval.

Measured with `make eval-retrieval` (28 labelled pairs: typos, other wording, Sinhala words and brands, owner words, an injected invoice line, no-match items):

| recall@1 | recall@3 | MRR | no-match items rejected | ambiguous items asked |
|---|---|---|---|---|
| 100% (23/23) | 100% | 1.00 | 4/5 | 2/2 |

The thresholds were **measured, not guessed**: unrelated shop items still score 0.6–0.72 with this model, so a guessed 0.65 let 4 of 5 no-match items through.

**Known limitation:** embeddings understand *what* a product is but barely notice its **size**. *"Coconut oil 750ml"* matches *Coconut oil 1L* at 0.86 as a clear match. The owner's approval catches it; a size check in code (meaning from embeddings, exact facts from rules) is the planned fix.

**Try it** (after `make up`; send `X-API-Key` = `ASSISTANT_API_KEY` from `.env`). Any new UUID is a new thread:

```bash
curl -N -X POST http://localhost:8002/threads/<uuid>/messages/stream -H "X-API-Key: <key>" -H "Content-Type: application/json" -d "{\"text\":\"What's running low?\"}"
```

```
event: tool_call
data: {"id": "...", "tool": "list_low_stock", "args": {}}

event: token
data: {"text": "Sugar 1kg is low"}

event: done
data: {"thread_id": "...", "status": "answered", "answer": "Sugar 1kg is low: ...", "proposals": []}
```

A change ends with `"status": "pending_approval"` and its proposals. Then call `POST /threads/<uuid>/approve` (optionally with `{"edits": [{"tool_call_id": "...", "args": {"sku": "..."}}]}`) or `POST /threads/<uuid>/reject` (optionally with `{"reason": "..."}`).

### Ask from Claude Desktop (MCP)

The same read tools are also an **MCP server**, so any MCP client (Claude Desktop, IDEs, other agents) can ask StockSense questions.

```mermaid
flowchart LR
    cd["Claude Desktop"] -->|"stdio: docker compose exec -T"| mcp["app.mcp_server (in the assistant container)"]
    mcp -->|"same read tools"| api["StockSense API"]
    mcp -->|"search_products"| vec[("product_embeddings")]
```

- **Read-only by construction:** only the read tools are registered. `resolve_review_item` doesn't exist on this server; stock changes go only through the assistant's approval flow. Tools also carry `readOnlyHint`, but that is a hint for the client, not the guarantee.
- **No copied code:** each MCP tool wraps the same function the agent uses, so the SKU check, list caps and compact JSON are identical. API errors come back with MCP's `isError` flag.
- **No secrets in the client config:** Claude Desktop only runs a `docker` command. The server runs inside the assistant container and uses its settings.
- **stdout is the protocol:** over stdio, every log line goes to stderr.

**Try it:** `make mcp-smoke` starts the server over stdio, lists its tools and calls `list_low_stock`. For Claude Desktop, open Settings → Developer → Edit Config, add the `stocksense` entry from [`services/assistant/examples/claude_desktop_config.example.json`](services/assistant/examples/claude_desktop_config.example.json) with your absolute path to `docker-compose.yml`, restart Claude Desktop, and ask *"What's running low?"*. The containers must be running (`make up`).

**Stack:** LangGraph 1.x, Gemini (`langchain-google-genai`, AI Studio key locally), `gemini-embedding-2` + pgvector, `PostgresSaver`, FastAPI SSE, LangSmith tracing. Tests use a scripted fake model, a fake API and real Postgres checkpoints, so they never call Gemini.

---

## Testing

- **pytest** with FastAPI's `TestClient`
- Tests run against a **real PostgreSQL 16** (service container in CI), using the project's real Alembic migrations
- **Gemini and Cloud Storage are mocked**, so tests are fast, free, and repeatable
- CI blocks merging and deployment when lint or tests fail

---

## Running locally

Requirements: Docker Desktop and `make`.

```bash
copy .env.example .env      # Windows CMD (macOS/Linux: cp .env.example .env)
make up                     # Postgres + api + worker + assistant
make migrate                # apply database migrations
```

- API docs: `http://localhost:8000/docs` (send the `X-API-Key` header from your `.env`)
- Assistant docs: `http://localhost:8002/docs` (needs `GOOGLE_API_KEY` in `.env`; its `X-API-Key` is `ASSISTANT_API_KEY`)
- Worker: `http://localhost:8001`. Locally there is no Pub/Sub, so you play Pub/Sub yourself by posting a sample message (see `services/worker/samples/` and `services/worker/scripts/send_push.py`)

Everything runs without Google Cloud locally:

| Variable | Local | Cloud Run |
|---|---|---|
| `STORAGE_BACKEND` | `fake` | `gcs` |
| `EXTRACTOR_BACKEND` | `fake` | `gemini` |

Tests and checks:

```bash
make test     # api + worker + assistant tests against a separate test database
make lint     # ruff
make check    # what CI runs: lint + tests
```

---

## API

All endpoints except health checks require the `X-API-Key` header.

| Service | Method | Path | Purpose |
|---|---|---|---|
| api | `POST` / `GET` | `/products` | Add and list products (`?low_stock=true` for low stock only) |
| api | `GET` | `/products/{sku}` | Get one product |
| api | `POST` | `/stock/out` | Record a sale |
| api | `POST` | `/invoices/upload-url` | Get a signed upload URL |
| api | `GET` | `/invoices`, `/invoices/{invoice_id}` | Invoice status and results |
| api | `GET` | `/invoices/review-items` | Invoice lines that need review, across invoices |
| api | `POST` | `/invoices/{invoice_id}/items/{line_no}/resolve` | Match a review line to a product (adds stock once) |
| api | `GET` | `/health`, `/health/ready` | Liveness and readiness |
| worker | `POST` | `/pubsub/invoice-uploaded` | Pub/Sub push endpoint |
| worker | `GET` | `/health` | Liveness |
| assistant | `POST` | `/threads` | New thread id |
| assistant | `POST` | `/threads/{id}/messages` | Ask (JSON reply) |
| assistant | `POST` | `/threads/{id}/messages/stream` | Ask (Server-Sent Events) |
| assistant | `GET` | `/threads/{id}` | Status and history |
| assistant | `POST` | `/threads/{id}/approve`, `/threads/{id}/reject` | Decide on a waiting change |

---

## Project structure

```
stocksense/
├── services/
│   ├── api/
│   │   ├── app/          main.py, routers/, services/, models, schemas, security, storage
│   │   ├── alembic/      database migrations
│   │   ├── tests/
│   │   └── Dockerfile
│   ├── worker/
│   │   ├── app/          routers/ (Pub/Sub push), extraction/ (Gemini + fake), services/
│   │   ├── samples/      sample invoices and Pub/Sub messages
│   │   ├── scripts/      local helpers (send a push, try an extraction)
│   │   ├── tests/
│   │   └── Dockerfile
│   └── assistant/
│       ├── app/          agent/ (graph, nodes, approval flow), tools/, routers/ (threads)
│       ├── db-init/      creates the stocksense_assistant database
│       ├── tests/
│       └── Dockerfile
├── ops/                  Cloud Storage lifecycle and Artifact Registry cleanup policies
├── .github/workflows/
│   ├── ci.yml            lint, migration check, tests
│   ├── deploy.yml        build, push, migrate, deploy to dev, promote to prod
│   └── wif-smoke-test.yml
├── docker-compose.yml
├── Makefile
└── .env.example
```

---

## Roadmap

- [x] **Phase 1:** Core API, Cloud SQL (private IP), first Cloud Run deploy
- [x] **Phase 2:** CI/CD with GitHub Actions and Workload Identity Federation (dev → prod)
- [x] **Phase 3:** Signed URL uploads, Pub/Sub, worker service
- [x] **Phase 4:** Invoice extraction with Gemini on Vertex AI
- [ ] **Phase 5:** Low-stock email alerts, monitoring, uptime checks, dashboards, bastion VM with IAP
- [ ] **Phase 6:** Terraform for core infrastructure

---

## Lessons learned

- **Workload Identity Federation has two gates**: the provider's attribute condition and the IAM binding. Binding on **numeric IDs** is more reliable than names
- GitHub changed its **OIDC subject format** for newer repositories, which broke a subject-based binding in prod; binding on `repository_id` was unaffected
- `alembic_version` makes migrations **safe to re-run**; destructive changes should follow **expand → contract**
- Some `gcloud` flags exist only in **beta**
- The API returns a clean **503** when the database is unavailable (verified live with Cloud SQL stopped)
- **Embedding scores have a high baseline**: unrelated grocery items scored up to 0.72, so similarity thresholds must be measured on labelled data
- `google-genai` merges a plain list of strings into **one** content for `gemini-embedding-2` (one vector for all texts); send one `Content` per text
- **Retrieval can be poisoned** too: an invoice note naming "SUGAR-1" pulled Sugar up the ranking. The agent searches with the product words only, and every change still needs approval

---

## Author

**Kethaka Ranasinghe**, software engineer (Python, FastAPI, Google Cloud)