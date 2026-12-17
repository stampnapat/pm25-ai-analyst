# CLAUDE.md

Thai PM2.5 dashboard + tool-calling AI analyst (FastAPI, SSE). It answers in Thai or English with SQL over a read-only DuckDB snapshot of the Gold layer of [thai-air-quality-lakehouse](https://github.com/stampnapat/thai-air-quality-lakehouse). README.md has the architecture, guardrails and eval method.

## Layout

- `app/main.py`: FastAPI routes, SSE `/ask`, dashboard API, free-trial caps. `app/agent.py`: agent loop (step cap, SQL retry budget, traces).
- `app/tools.py`: `run_sql`, `make_chart`, `search_knowledge`, `get_weather`, `get_pm25_forecast`. `app/prompts.py`: system prompt and grounding rules.
- `app/llm/`: provider-neutral `Provider` (`base.py`). `anthropic_provider.py` uses the Claude SDK. `openai_compat.py` covers Gemini and other OpenAI-compatible endpoints: presets, 5xx retry, and fallback to another model on the first step.
- `app/sql_guard.py` (sqlglot validator) + `app/db.py` (DuckDB `read_only`, no external access): two independent safety layers. Keep both.
- `app/static/`: vanilla HTML/CSS/JS + SVG charts, no build step.
- `scripts/export_snapshot.py`: Databricks warehouse -> `data/snapshot.duckdb`. `EXPORTS` lists every lakehouse table and column the app depends on. `scripts/daily_brief.py` writes `data/daily_brief.json`.
- `evals/questions.yaml` + `run_eval.py`: 30 cases. Gold answers are computed from `gold_sql` at run time, and grading is deterministic (±2%, tool-use checks).
- `knowledge/*.md`: RAG sources (PCD, WHO, haze drivers), cited in answers.

## Commands

```bash
make install        # uv sync
make test           # pytest, no network, no API key
make lint           # ruff
make dev            # http://localhost:8000, reads .env
make eval-gold      # every gold SQL still runs on the snapshot (no LLM)
make eval PROVIDER=gemini   # needs GEMINI_API_KEY; free tier, --sleep between cases
make snapshot       # re-export from Databricks (needs ~/.databrickscfg)
```

## Deploy and data refresh

- Render (`render.yaml`, `autoDeploy: true` on `main`): **merging to main deploys the live site**. Use a PR.
- `.github/workflows/refresh-snapshot.yml` is scheduled every 3 h (cron `25 */3`), but GitHub often skips or delays scheduled runs (on 2026-12-15/16 only 3 of 12 ran, up to 12 h apart). It exports the snapshot, checks the gold evals, and uploads a Release asset. The app downloads it via `PM25_SNAPSHOT_URL`.
- A column or table renamed in the lakehouse breaks `EXPORTS` here. Check `export_snapshot.py` whenever the lakehouse Gold/Silver schema changes.

## Rules that are easy to break

- Numbers in answers come only from tool results. `make_chart` takes a `result_id`, never raw data. Label CAMS/Open-Meteo values as model estimates.
- Never log or store user API keys. Custom base URLs stay off unless `PM25_ALLOW_CUSTOM_BASE_URL=1` (SSRF).
- Render all model text with `textContent`, never `innerHTML`.
- Limits live in `app/config.py`: 6 steps (tools asked for on the last step are not run; one wrap-up call asks for an answer instead), 2 SQL retries, 200 rows, 5 s query timeout. Free trial: `PM25_SERVER_DAILY_LIMIT` (150/day, a unit is given back when the question gets no answer) and a per-IP cap.
- Usage: `input_tokens` is uncached input for every provider; cache reads are in `cache_read_tokens`.
- Gemini: pass the assistant message back with `model_dump` (thought signatures). Do not switch models mid-conversation.
- `gemini API error (503)` means Google is overloaded, not a bug here. It is retried, then falls back to another model.
- Tests must not need network or keys. Fake HTTP with `httpx.MockTransport`.
