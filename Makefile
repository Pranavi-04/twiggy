# Convenience targets. On Windows without make, run the same commands from backend/ in PowerShell
# (see backend/evals/README.md).

BASE_URL ?= http://localhost:8010
CLIENT ?= both
INTENTS ?= all
RUNS ?= 1

.PHONY: up test lint eval eval-scenarios

up:
	docker compose up -d --build

test:
	cd backend && uv run pytest

lint:
	cd backend && uv run ruff check . && uv run ruff format --check . && uv run mypy app evals

# Needs the API running (make up) and GEMINI_API_KEY in .env. Writes backend/evals/results/.
eval:
	cd backend && uv run python -m evals.run_evals --client $(CLIENT) --intents $(INTENTS) \
		--runs $(RUNS) --base-url $(BASE_URL) --concurrency 2

eval-scenarios:
	cd backend && uv run python -m evals.run_evals --client genie --intents none --scenarios \
		--runs $(RUNS) --base-url $(BASE_URL) --concurrency 2
