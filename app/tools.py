"""Tools the agent can call. Provider-neutral: each tool is a JSON-schema spec plus a handler.

Design rules:
- Every number in an answer must come from a tool result, so the tools return compact,
  labelled data and the system prompt forbids numbers from memory.
- Charts never carry data written by the model: make_chart points at a stored SQL result
  by id, and the server builds the series from it. The model cannot draw invented values.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

import httpx
import sqlglot
from sqlglot import exp

from app import provinces as prov_table
from app.config import settings
from app.db import QueryResult, Snapshot
from app.rag import KnowledgeIndex
from app.sql_guard import SqlRejected

ROWS_SHOWN_TO_MODEL = 50
log = logging.getLogger(__name__)

SOURCES = {
    "air4thai": {"label": "Air4Thai · กรมควบคุมมลพิษ", "url": "http://air4thai.pcd.go.th/webV3/"},
    "cams": {"label": "CAMS model · Open-Meteo", "url": "https://open-meteo.com/en/docs/air-quality-api"},
    "weather": {"label": "Open-Meteo weather", "url": "https://open-meteo.com/en/docs"},
}


class ToolError(Exception):
    """Expected failure; the message goes back to the model as an is_error tool result."""


@dataclass
class ToolContext:
    snapshot: Snapshot
    knowledge: KnowledgeIndex
    http: httpx.Client | None = None
    results: dict[str, QueryResult] = field(default_factory=dict)
    charts: list[dict[str, Any]] = field(default_factory=list)
    sources: dict[str, dict[str, str]] = field(default_factory=dict)
    sql_log: list[dict[str, Any]] = field(default_factory=list)
    sql_failures: int = 0


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[[ToolContext, dict[str, Any]], dict[str, Any]]


# ---------------------------------------------------------------- run_sql

def _run_sql(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    sql = str(args.get("sql", ""))
    try:
        res = ctx.snapshot.run_untrusted(sql)
    except (SqlRejected, TimeoutError) as e:
        ctx.sql_failures += 1
        ctx.sql_log.append({"sql": sql, "error": str(e)})
        raise ToolError(str(e)) from e
    except Exception as e:  # DuckDB binder/catalog errors: give the model the message to self-correct
        ctx.sql_failures += 1
        msg = str(e).split("\n")[0][:400]
        ctx.sql_log.append({"sql": sql, "error": msg})
        raise ToolError(f"SQL error: {msg}") from e

    result_id = f"r{len(ctx.results) + 1}"
    ctx.results[result_id] = res
    ctx.sql_log.append({"sql": sql, "result_id": result_id, "rows": len(res.rows)})
    tables = _table_names(sql)
    if any(t.startswith("model_province") or t == "measured_vs_model" for t in tables):
        ctx.sources["cams"] = SOURCES["cams"]
    if any(t in ("pm25_hourly", "province_daily", "measured_vs_model") or t.startswith("station_") for t in tables):
        ctx.sources["air4thai"] = SOURCES["air4thai"]
    out: dict[str, Any] = {
        "result_id": result_id,
        "columns": res.columns,
        "row_count": len(res.rows),
        "rows": res.rows[:ROWS_SHOWN_TO_MODEL],
    }
    notes = []
    if len(res.rows) > ROWS_SHOWN_TO_MODEL:
        notes.append(f"Only the first {ROWS_SHOWN_TO_MODEL} rows are shown; charts can use all {len(res.rows)}.")
    if res.truncated:
        notes.append("Result was capped at the row limit, so rows are missing; aggregate or filter more.")
    if not res.rows:
        notes.append("Query ran fine but returned no rows. Tell the user there is no data; do not guess.")
    if notes:
        out["note"] = " ".join(notes)
    return _cap_payload(out)


def _cap_payload(out: dict[str, Any]) -> dict[str, Any]:
    """Keep the tool result sent to the model under settings.tool_payload_bytes by dropping rows."""
    def size(o: dict[str, Any]) -> int:
        return len(json.dumps(o, ensure_ascii=False, default=str).encode())

    if size(out) <= settings.tool_payload_bytes:
        return out
    while out["rows"] and size(out) > settings.tool_payload_bytes - 400:  # room for the notes
        out["rows"] = out["rows"][:-1]
    note = (f"Result is too large to show in full: only the first {len(out['rows'])} rows are shown. "
            "Select fewer or shorter columns.")
    out["note"] = f"{out['note']} {note}" if out.get("note") else note
    return out


def _table_names(sql: str) -> set[str]:
    """Lowercased table names in a query that already passed the guard (so it parses)."""
    try:
        return {t.name.lower() for t in sqlglot.parse_one(sql, read="duckdb").find_all(exp.Table) if t.name}
    except sqlglot.errors.SqlglotError:
        return set()


RUN_SQL = Tool(
    name="run_sql",
    description=(
        "Run one read-only DuckDB SELECT over the PM2.5 snapshot tables described in the system prompt. "
        "Returns columns, up to 50 rows and a result_id you can pass to make_chart. "
        "On an error, read the message, fix the query and try again."
    ),
    parameters={
        "type": "object",
        "properties": {
            "sql": {"type": "string", "description": "A single DuckDB SELECT (CTEs allowed). No DDL/DML."},
        },
        "required": ["sql"],
        "additionalProperties": False,
    },
    handler=_run_sql,
)


# ---------------------------------------------------------------- make_chart

CHART_TYPES = ("line", "bar", "hbar")


def _make_chart(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    rid = str(args.get("result_id", ""))
    if rid not in ctx.results:
        raise ToolError(f"Unknown result_id '{rid}'. Use one returned by run_sql: {sorted(ctx.results)}.")
    res = ctx.results[rid]
    if res.truncated:
        raise ToolError(f"Result {rid} was capped at the row limit, so a chart would miss data. "
                        "Aggregate first (e.g. daily averages or fewer provinces), then chart the new result.")
    ctype = args.get("type")
    if ctype not in CHART_TYPES:
        raise ToolError(f"type must be one of {CHART_TYPES}.")
    x, y = args.get("x"), args.get("y")
    series = args.get("series") or None
    for col in (x, y, series):
        if col is not None and col not in res.columns:
            raise ToolError(f"Column '{col}' is not in result {rid}. Columns: {res.columns}.")
    if len(res.rows) < 2 and ctype == "line":
        raise ToolError("A line chart needs at least 2 rows; answer in text instead.")

    xi, yi = res.columns.index(x), res.columns.index(y)
    si = res.columns.index(series) if series else None
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in res.rows:
        if row[yi] is None:
            continue
        key = str(row[si]) if si is not None else y
        groups.setdefault(key, []).append({"x": row[xi], "y": row[yi]})
    if len(groups) > 8:
        raise ToolError("Too many series (max 8). Filter to fewer groups or drop the series column.")
    chart = {
        "type": ctype,
        "title": str(args.get("title") or "")[:120],
        "x_label": x,
        "y_label": str(args.get("y_label") or y),
        "standard_line": 37.5 if args.get("show_standard", True) else None,
        "series": [{"name": k, "points": v} for k, v in groups.items()],
    }
    ctx.charts.append(chart)
    return {"ok": True, "chart_index": len(ctx.charts) - 1, "points": sum(len(v) for v in groups.values())}


MAKE_CHART = Tool(
    name="make_chart",
    description=(
        "Show a chart under your answer, built from a previous run_sql result. You only choose the "
        "columns; the data comes from the stored result. Use line for time series, bar/hbar for "
        "comparing provinces or stations. Call it only when a chart helps (trends, rankings, comparisons)."
    ),
    parameters={
        "type": "object",
        "properties": {
            "result_id": {"type": "string", "description": "result_id returned by run_sql, e.g. 'r1'."},
            "type": {"type": "string", "enum": list(CHART_TYPES)},
            "x": {"type": "string", "description": "Column for the x axis (category or time)."},
            "y": {"type": "string", "description": "Numeric column for the y axis."},
            "series": {"type": "string", "description": "Optional column that splits lines/bars into groups."},
            "title": {"type": "string", "description": "Short title in the user's language."},
            "y_label": {"type": "string"},
            "show_standard": {"type": "boolean", "description": "Draw the 37.5 µg/m³ standard line. Default true."},
        },
        "required": ["result_id", "type", "x", "y", "title"],
        "additionalProperties": False,
    },
    handler=_make_chart,
)


# ---------------------------------------------------------------- search_knowledge

def _search_knowledge(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    query = str(args.get("query", "")).strip()
    if not query:
        raise ToolError("query is required.")
    hits = ctx.knowledge.search(query, k=3)
    if not hits:
        return {"passages": [], "note": "Nothing relevant in the knowledge base. Say you don't know."}
    passages = []
    for chunk, score in hits:
        ctx.sources[f"doc:{chunk.doc_id}"] = {"label": f"เอกสาร: {chunk.source or chunk.doc_title}", "url": chunk.url}
        passages.append({
            "doc": chunk.doc_title,
            "section": chunk.heading,
            "text": chunk.text,
            "score": round(score, 3),
        })
    return {"passages": passages}


SEARCH_KNOWLEDGE = Tool(
    name="search_knowledge",
    description=(
        "Search curated reference documents (Thai PCD PM2.5 standard and AQI bands, health advice, "
        "WHO 2021 guidelines, why haze forms). Use for 'what/why/should I' questions, not for numbers "
        "about a place or date."
    ),
    parameters={
        "type": "object",
        "properties": {"query": {"type": "string", "description": "Search text in Thai or English."}},
        "required": ["query"],
        "additionalProperties": False,
    },
    handler=_search_knowledge,
)


# ---------------------------------------------------------------- weather + forecast (Open-Meteo)

_cache: dict[str, tuple[float, Any]] = {}
CACHE_TTL_S = 1800


def resolve_province(snapshot: Snapshot, name: str) -> dict[str, Any]:
    """Exact lookup in the 77-province table (plus aliases); no fuzzy guessing."""
    th = prov_table.canonical(name)
    if th is None:
        raise ToolError(f"Unknown province '{name}'. Use a Thai province name from the provinces table.")
    rows = snapshot.query("SELECT province_th, province_en, lat, lon FROM provinces").as_records()
    for r in rows:
        if prov_table.canonical(r["province_th"]) == th:  # snapshot spelling can differ in mark order
            return {**r, "province_en": prov_table.ENGLISH[th]}
    raise ToolError(f"No station data for province {th} ({prov_table.ENGLISH[th]}) in the snapshot. "
                    "Tell the user; do not use another province instead.")


def _anchor_day(ctx: ToolContext, args: dict[str, Any]) -> date:
    """Day to centre weather on: the 'date' argument, else the snapshot's latest reading (not the wall clock)."""
    if raw := args.get("date"):
        try:
            return date.fromisoformat(str(raw)[:10])
        except ValueError as e:
            raise ToolError("date must be YYYY-MM-DD.") from e
    latest = ctx.snapshot.query("SELECT max(measured_at) FROM pm25_hourly").rows[0][0]
    return datetime.fromisoformat(str(latest)).date() if latest else date.today()


def _get_json(ctx: ToolContext, url: str, params: dict[str, Any]) -> dict[str, Any]:
    key = url + json.dumps(params, sort_keys=True)
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < CACHE_TTL_S:
        return hit[1]
    client = ctx.http or httpx.Client(timeout=10)
    try:
        r = client.get(url, params=params)
        r.raise_for_status()
    except httpx.HTTPError as e:
        raise ToolError(f"Weather service unavailable ({type(e).__name__}). Answer without it.") from e
    data = r.json()
    _cache[key] = (time.time(), data)
    return data


def _blocks(times: list[str], cols: dict[str, list[float | None]], hours: int = 6) -> list[dict[str, Any]]:
    """Summarise hourly series into blocks so the model gets ~8 rows instead of 48."""
    out = []
    for start in range(0, len(times), hours):
        end = times[min(start + hours, len(times)) - 1]
        block: dict[str, Any] = {"from": times[start].replace("T", " "), "to": end[11:]}
        for name, values in cols.items():
            vals = [v for v in values[start:start + hours] if v is not None]
            if not vals:
                block[name] = None
            elif name == "precipitation_mm":
                block[name] = round(sum(vals), 1)
            elif name == "boundary_layer_height_m":
                block[name] = {"min": round(min(vals)), "max": round(max(vals))}
            else:
                block[name] = round(sum(vals) / len(vals), 1)
        out.append(block)
    return out


def _get_weather(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    prov = resolve_province(ctx.snapshot, str(args.get("province", "")))
    day = _anchor_day(ctx, args)
    # one day either side of the anchor day; the forecast API keeps ~3 months of past days, older needs the archive
    old = (date.today() - day).days > 80
    url = "https://archive-api.open-meteo.com/v1/archive" if old else "https://api.open-meteo.com/v1/forecast"
    data = _get_json(ctx, url, {
        "latitude": prov["lat"], "longitude": prov["lon"], "timezone": "Asia/Bangkok",
        "hourly": "wind_speed_10m,boundary_layer_height,relative_humidity_2m,precipitation",
        "start_date": (day - timedelta(days=1)).isoformat(), "end_date": (day + timedelta(days=1)).isoformat(),
    })
    h = data["hourly"]
    ctx.sources["weather"] = SOURCES["weather"]
    return {
        "province": prov["province_th"],
        "days": f"{(day - timedelta(days=1)).isoformat()} to {(day + timedelta(days=1)).isoformat()}",
        "note": "6-hour blocks, local time. Low boundary layer height (mixing height) and low wind trap PM2.5.",
        "blocks": _blocks(h["time"], {
            "wind_kmh": h["wind_speed_10m"],
            "boundary_layer_height_m": h["boundary_layer_height"],
            "humidity_pct": h["relative_humidity_2m"],
            "precipitation_mm": h["precipitation"],
        }),
    }


GET_WEATHER = Tool(
    name="get_weather",
    description=(
        "Weather for a province in 6-hour blocks over 3 days centred on a date (default: the latest "
        "reading's day): wind speed, boundary layer (mixing) height, humidity, rain. Use it to explain why "
        "PM2.5 rose or fell; pass date for a question about a specific day."
    ),
    parameters={
        "type": "object",
        "properties": {
            "province": {"type": "string", "description": "Province in Thai or English."},
            "date": {"type": "string", "description": "Optional day to centre on, YYYY-MM-DD."},
        },
        "required": ["province"],
        "additionalProperties": False,
    },
    handler=_get_weather,
)


def _get_forecast(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    prov = resolve_province(ctx.snapshot, str(args.get("province", "")))
    day = _anchor_day(ctx, args)
    data = _get_json(ctx, "https://air-quality-api.open-meteo.com/v1/air-quality", {
        "latitude": prov["lat"], "longitude": prov["lon"], "timezone": "Asia/Bangkok",
        "hourly": "pm2_5", "start_date": day.isoformat(), "end_date": (day + timedelta(days=3)).isoformat(),
    })
    times, vals = data["hourly"]["time"], data["hourly"]["pm2_5"]
    days: dict[str, list[float]] = {}
    for t, v in zip(times, vals, strict=True):
        if v is not None:
            days.setdefault(t[:10], []).append(v)
    ctx.sources["cams"] = SOURCES["cams"]
    return {
        "province": prov["province_th"],
        "note": "CAMS model forecast (grid estimate, not a station measurement). Compare trend, not exact values.",
        "days": [
            {"date": d, "pm25_model_mean": round(sum(v) / len(v), 1), "pm25_model_max": round(max(v), 1)}
            for d, v in days.items()
        ],
    }


GET_PM25_FORECAST = Tool(
    name="get_pm25_forecast",
    description=(
        "Daily PM2.5 from the CAMS model (via Open-Meteo) for a province: 4 days starting at a date "
        "(default: the latest reading's day), so it covers the next 3 days."
    ),
    parameters={
        "type": "object",
        "properties": {
            "province": {"type": "string", "description": "Province in Thai or English."},
            "date": {"type": "string", "description": "Optional first day, YYYY-MM-DD."},
        },
        "required": ["province"],
        "additionalProperties": False,
    },
    handler=_get_forecast,
)


ALL_TOOLS: list[Tool] = [RUN_SQL, MAKE_CHART, SEARCH_KNOWLEDGE, GET_WEATHER, GET_PM25_FORECAST]
TOOLS_BY_NAME = {t.name: t for t in ALL_TOOLS}


def execute(ctx: ToolContext, name: str, args: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Run a tool. Returns (payload, is_error). Never raises: a bug in one tool call goes back to the
    model as an error it can work around, instead of ending the whole answer stream."""
    tool = TOOLS_BY_NAME.get(name)
    if tool is None:
        return {"error": f"Unknown tool '{name}'."}, True
    if not isinstance(args, dict):
        return {"error": "Tool input must be a JSON object."}, True
    try:
        return tool.handler(ctx, args), False
    except ToolError as e:
        return {"error": str(e)}, True
    except Exception as e:
        log.exception("tool %s failed", name)
        return {"error": f"Tool {name} failed ({type(e).__name__}: {str(e)[:200]}). Fix the arguments or answer "
                          "without this tool."}, True
