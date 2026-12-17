# Thai PM2.5 AI Analyst — Design Doc

Status: Live (v0.1) at https://pm25-ai-analyst.onrender.com · Author: Naphat Pothibuathong · Last updated: 2026-12-17

## 1. Overview

A public web app that shows PM2.5 across Thailand and lets anyone ask questions about it in Thai or
English. An LLM agent answers by querying a read-only snapshot of my Databricks lakehouse, explains
causes with weather data and reference notes, and shows the SQL behind every number. Visitors bring
their own Claude or Gemini key, so the demo is free to host.

Why: my existing project builds trustworthy PM2.5 tables. This project shows the next step for an AI
engineer: putting an LLM on top of that data in a way that is grounded, safe and measured.

## 2. Goals / Non-goals

Goals
- Correct numbers: every figure in an answer comes from a tool result; measurable with an eval set.
- Safe on the public internet: model-written SQL cannot write, read files or reach the network.
- Provider-agnostic: Claude and Gemini behind one interface, compared on the same eval.
- Zero running cost: the only server-side key is a Gemini free-tier key with no billing (capped per day
  and per IP); everything else runs on the visitor's own key; no per-question Databricks compute.
- Built in 2 weeks, by one person.

Non-goals
- Real-time data (a 3-hour-old snapshot is acceptable; source data is hourly).
- Our own PM2.5 forecasting model (we show the CAMS forecast and label it).
- User accounts, chat history storage, mobile app.

## 3. Architecture

```
Databricks Gold/Silver ──(export every 3h, GitHub Actions)──▶ snapshot.duckdb (release asset)
                                                                     │ downloaded every 30 min
Browser ◀── SSE ── FastAPI ── agent loop ── LLM adapter (Claude SDK | OpenAI-compatible Gemini)
                     │            └── tools ──▶ DuckDB (read-only) · Open-Meteo · knowledge index
                     └── dashboard API (plain SQL, no LLM)
```

Decisions
- **DuckDB snapshot, not live Databricks.** Free Edition has a daily quota and a warehouse cold start;
  the Gold layer is ~4 MB. A file copy gives fast, free, read-only queries. Cost: data is a few hours old. The refresh is
  scheduled every 3 h, but GitHub often skips or delays scheduled runs; a run fails when the latest reading
  is more than 6 h old, and `/api/health` reports the snapshot age.
- **FastAPI + hand-written HTML/JS, not Streamlit** (changed from the first plan). The UI design was
  already made as an HTML mockup; Streamlit could not match it, and SSE streaming of tool steps is
  simpler in a plain page.
- **Tables renamed without schemas** (`province_daily` instead of `gold.pm25_province_daily`) and a
  generated `provinces` table with English names, because Thai spellings in the source
  (e.g. `กรุงเทพฯ`) are the main cause of wrong `WHERE` clauses.

## 4. Agent & Tools

- One tool-calling loop (no multi-agent): 5 tools are few enough for one model; a router or extra
  agents would add latency without a measured gain.
- Limits: max 6 steps per question, max 2 SQL retries after errors, then it must say it cannot answer.
- Tools
  - `run_sql(sql)` — validated DuckDB SELECT; returns ≤50 rows to the model, stores up to 200 rows
    under a `result_id`.
  - `make_chart(result_id, type, x, y, series?)` — the server builds the series from the stored result.
  - `search_knowledge(query)` — top-3 passages from PCD/WHO/haze notes, with source links.
  - `get_weather(province)` — wind, boundary-layer height, humidity, rain in 6-hour blocks (Open-Meteo).
  - `get_pm25_forecast(province)` — CAMS daily forecast, labelled as a model estimate.
- Prompt: rules + schema + province list are stable and cached; the latest reading time and date
  coverage go in a short context block in the user turn so the cached prefix does not change hourly.
- Providers: Claude via the Anthropic SDK (manual loop, prompt caching, server-side refusal fallback
  where supported); Gemini via its OpenAI-compatible endpoint, which also covers Groq/Ollama locally.
  Each adapter keeps its own native message list so thinking blocks or thought signatures pass back
  unchanged.

## 5. Evaluation

- 30 cases, 8 categories (14 text-to-SQL, chart, knowledge, forecast, why, no-data, out-of-scope,
  safety). Gold answers come from `gold_sql` run at eval time on the same snapshot.
- Deterministic grading (`evals/grader.py`): numbers within ±2% (min ±0.15) after dates, times and
  constants (PM2.5, N95, 37.5) are removed, and next to their province when the row has one; province
  names matched as whole words in Thai or English; required tools must succeed at least once; forbidden
  tools and SQL; keyword and regex checks. A NULL gold value fails as "case needs updating". No LLM
  judge, so results are reproducible and cheap.
- Provider errors (429/5xx/network) are retried; a case still failing after the retries is reported
  as skipped and left out of the pass rate.
- Report: pass rate by category, p50/p95 latency, tokens incl. cache reads, tool errors self-corrected.
- CI checks that every gold query still runs (`--check-gold`) after each snapshot refresh.
- Retrieval is tested separately (top-1 section for 6 queries) so a change to embeddings can be
  justified by numbers.

## 6. Security & Cost

- SQL: parser allow-list + read-only, external-access-disabled, config-locked DuckDB connection.
- Keys: sent per request in a header, used for that request only, never logged or stored. Optional
  "remember" stores it in the visitor's own browser.
- Abuse: 20 questions / 10 min per IP, 500-character questions, 8 history turns. The free trial (server's
  Gemini free-tier key, no billing) is further capped at 150 questions/day and 10/hour per IP.
- SSRF: custom LLM base URLs are off unless the operator sets `PM25_ALLOW_CUSTOM_BASE_URL=1`.
- XSS: all model output is inserted with `textContent`.
- Cost: hosting free (Render free web service; any container host works), Databricks export ~1 min of warehouse every 3 h,
  LLM cost paid by each visitor's key; development uses the Gemini free tier.

## 7. Milestones (2 weeks)

| Week | Work | Status |
|---|---|---|
| 1 | Snapshot export, SQL guard, tools, agent loop, Claude + Gemini adapters | Done |
| 1 | Dashboard API + front end from the mockup | Done |
| 1 | Eval set (30 cases) + runner + unit/API tests (105 now) | Done |
| 2 | RAG over PCD/WHO notes, weather + forecast tools | Done |
| 2 | Daily brief, refresh workflow, Docker, CI | Done |
| 2 | Eval on Gemini (30/30 with the first grader; 29/30 after the stricter grader), deploy on Render, 3-hourly refresh live | Done |
| Next | Eval on Claude, harder eval cases, demo GIF | To do |

## 8. Risks & Open Questions

- **Thai name mismatches** in SQL: mitigated by the province table in the prompt; watch eval failures.
- **Free-tier rate limits** on Gemini during evals: runner has `--sleep`; Claude Haiku as a fallback.
- **Data gaps** (stale stations, missing hours) show as gaps in charts; answers must say "no data".
- **Knowledge notes are summaries**; verify against PCD/WHO originals before using officially.
- Open: does char n-gram TF-IDF stay good enough as the knowledge base grows, or is an embedding
  model worth the extra dependency? Decide from the retrieval test numbers.
- Open: should province ranking weight by station count? Single-station provinces dominate the top 10.
