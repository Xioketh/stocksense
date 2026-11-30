# Shortcuts for common commands. Run "make <target>", e.g. "make up".
# (Makefile lines must be indented with a TAB, not spaces.)

API_DIR := services/api
WORKER_DIR := services/worker
ASSISTANT_DIR := services/assistant

.PHONY: up down logs logs-worker logs-assistant migrate assistant-db psql test-db test test-api test-worker test-assistant lint format check reset-db eval-db eval eval-extraction embed-sync mcp-smoke

up:            ## Build and start db + api + worker + assistant in the background
	docker compose up -d --build db api worker assistant

down:          ## Stop all containers (database data is kept)
	docker compose down

logs:          ## Follow the API logs
	docker compose logs -f api

logs-worker:   ## Follow the worker logs
	docker compose logs -f worker

logs-assistant: ## Follow the assistant logs
	docker compose logs -f assistant

migrate:       ## Apply database migrations inside the api container
	docker compose run --rm api alembic upgrade head

assistant-db:  ## Create the assistant's database on an EXISTING volume (safe to re-run)
	docker compose exec -T db psql -U stocksense -d postgres -f /docker-entrypoint-initdb.d/01-create-assistant-db.sql

embed-sync:    ## Embed new/renamed product names for matching (Phase C). ARGS="--full" re-embeds all
	docker compose exec assistant python -m app.rag.sync $(ARGS)

mcp-smoke:     ## Start the MCP server over stdio like Claude Desktop does, list tools, call one (Phase D)
	docker compose exec assistant python -m app.mcp_smoke

psql:          ## Open a psql shell on the local database
	docker compose exec db psql -U stocksense -d stocksense

test-db:       ## Start the separate test database
	docker compose up -d --wait db-test

test: test-api test-worker test-assistant   ## Run all tests (on your laptop, against db-test)

test-api: test-db
	cd $(API_DIR) && pytest

test-worker: test-db
	cd $(WORKER_DIR) && pytest

lint:          ## Check code style and common bugs (all services)
	cd $(API_DIR) && ruff check . && ruff format --check .
	cd $(WORKER_DIR) && ruff check . && ruff format --check .
	cd $(ASSISTANT_DIR) && ruff check . && ruff format --check .

format:        ## Auto-fix formatting and import order (all services)
	cd $(API_DIR) && ruff check --fix . && ruff format .
	cd $(WORKER_DIR) && ruff check --fix . && ruff format .
	cd $(ASSISTANT_DIR) && ruff check --fix . && ruff format .

check: lint test   ## What CI will run

reset-db:      ## DANGER: delete the local database volume and start again
	docker compose down -v

test-assistant: test-db   ## Checkpoints go to stocksense_assistant_test on db-test
	cd $(ASSISTANT_DIR) && pytest

# ---------- Evals (Phase B). They call real Gemini: they cost a little and need keys. ----------
# Extra options go in ARGS, e.g.  make eval ARGS="--prompt evals/prompts/broken.txt"

EVAL_PSQL := docker compose exec -T db psql -U stocksense -v ON_ERROR_STOP=1 --quiet --output=/dev/null

eval-db:       ## Recreate stocksense_eval + stocksense_assistant_eval, seed, embed (never touches dev)
	docker compose up -d --wait db
	docker compose --profile eval stop api-eval
	$(EVAL_PSQL) -d postgres -c "DROP DATABASE IF EXISTS stocksense_eval WITH (FORCE)" -c "CREATE DATABASE stocksense_eval"
	$(EVAL_PSQL) -d postgres -c "DROP DATABASE IF EXISTS stocksense_assistant_eval WITH (FORCE)" -c "CREATE DATABASE stocksense_assistant_eval"
	docker compose --profile eval run --rm --no-deps api-eval alembic upgrade head
	$(EVAL_PSQL) -d stocksense_eval -f - < $(ASSISTANT_DIR)/evals/seed.sql
	docker compose --profile eval up -d --build --wait api-eval
	docker compose --profile eval run --rm --build assistant-eval python -m app.rag.sync

eval: eval-db  ## Score the agent on the eval dataset (fresh data every run)
	docker compose --profile eval run --rm --build assistant-eval python -m evals.run $(ARGS)

eval-retrieval: eval-db  ## Score product search alone: recall@3, MRR, thresholds (no LLM)
	docker compose --profile eval run --rm assistant-eval python -m evals.run_retrieval $(ARGS)

eval-extraction: ## Score the worker's Gemini extraction on the sample invoices (runs on your laptop)
	cd $(WORKER_DIR) && python samples/make_sample_invoices.py && python -m evals.run_extraction $(ARGS)