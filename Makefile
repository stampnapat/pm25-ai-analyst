.PHONY: install snapshot dev test lint eval eval-gold brief docker

install:      ## install dependencies
	uv sync

snapshot:     ## export Gold tables from Databricks into data/snapshot.duckdb
	uv run --extra export python scripts/export_snapshot.py

dev:          ## run the app on http://localhost:8000 (reads .env if present)
	set -a; [ -f .env ] && . ./.env; set +a; uv run uvicorn app.main:app --reload --port $${PORT:-8000}

test:         ## unit + API tests (no network, no API key)
	uv run pytest -q

lint:
	uv run ruff check .

eval-gold:    ## check every gold SQL still runs on the current snapshot
	uv run python evals/run_eval.py --check-gold

eval:         ## run the eval set (PROVIDER=gemini|anthropic MODEL=...)
	set -a; [ -f .env ] && . ./.env; set +a; uv run python evals/run_eval.py --provider $${PROVIDER:-gemini} $${MODEL:+--model $$MODEL} --sleep $${SLEEP:-4}

brief:        ## generate the AI daily brief
	set -a; [ -f .env ] && . ./.env; set +a; uv run python scripts/daily_brief.py --provider $${PROVIDER:-gemini}

docker:
	docker build -t pm25-ai-analyst . && docker run --rm -p 7860:7860 pm25-ai-analyst
