"""The agent loop: one tool-calling model, a step cap, an SQL retry budget and a trace per question.

`run_agent` is a generator of events so the web UI can show tool calls as they happen and the
eval runner can consume the same code path.
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

from app.config import settings
from app.db import Snapshot
from app.llm import LLMError, Provider
from app.llm.base import StepResult
from app.prompts import build_context_block, build_system_prompt
from app.rag import KnowledgeIndex
from app.tools import ALL_TOOLS, ToolContext, execute

MAX_HISTORY_TURNS = 4
STEP_LIMIT_ANSWER = "ขออภัย ใช้จำนวนขั้นตอนเกินกำหนดก่อนได้คำตอบ ลองถามให้เจาะจงขึ้น (step limit reached)."

_system_cache: dict[float, str] = {}


def system_prompt_for(snapshot: Snapshot) -> str:
    """Rebuilt only when the snapshot file changes, so the prompt bytes stay stable (cache hits)."""
    key = snapshot.path.stat().st_mtime
    if key not in _system_cache:
        _system_cache.clear()
        _system_cache[key] = build_system_prompt(snapshot)
    return _system_cache[key]


def _preview(args: Any) -> str:
    if not args:
        return ""
    if not isinstance(args, dict):
        return str(args)[:160]
    if "sql" in args:
        return " ".join(str(args["sql"]).split())[:160]
    return ", ".join(f"{k}={v}" for k, v in args.items())[:160]


def _summary(name: str, payload: dict[str, Any], is_error: bool) -> str:
    if is_error:
        return str(payload.get("error", "error"))[:200]
    if name == "run_sql":
        return f"{payload.get('row_count', 0)} rows"
    if name == "search_knowledge":
        return f"{len(payload.get('passages', []))} passages"
    if name == "make_chart":
        return f"chart with {payload.get('points', 0)} points"
    if name in ("get_weather", "get_pm25_forecast"):
        return f"{payload.get('province', '')}"
    return "ok"


def run_agent(
    question: str,
    provider: Provider,
    snapshot: Snapshot,
    knowledge: KnowledgeIndex,
    history: list[dict[str, str]] | None = None,
    http=None,
) -> Iterator[dict[str, Any]]:
    t0 = time.perf_counter()
    trace_id = uuid.uuid4().hex[:12]
    ctx = ToolContext(snapshot=snapshot, knowledge=knowledge, http=http)
    usage: dict[str, int] = {}
    steps: list[dict[str, Any]] = []
    answer, error = "", None

    clean_history = [
        {"role": h["role"], "content": str(h["content"])[:2000]}
        for h in (history or [])[-2 * MAX_HISTORY_TURNS:]
        if h.get("role") in ("user", "assistant") and h.get("content")
    ]
    # History must start with a user turn and alternate.
    while clean_history and clean_history[0]["role"] != "user":
        clean_history.pop(0)

    try:
        try:
            provider.start(
                system_prompt_for(snapshot),
                ALL_TOOLS,
                clean_history,
                f"{build_context_block(snapshot)}\n\n{question.strip()}",
            )
            for step_no in range(settings.max_steps):
                result = provider.step()
                _add_usage(usage, result)
                if result.stop == "refusal" or not result.tool_calls:
                    answer = _final_text(result)
                    break
                if step_no == settings.max_steps - 1:
                    # No step left to read tool results: run none of these calls, and ask once for an
                    # answer from what the model already has.
                    note = json.dumps({"error": "Step limit reached; this tool was not run. Do not call more "
                                                "tools. Answer now from the results you already have, and say "
                                                "what you could not check."}, ensure_ascii=False)
                    provider.add_tool_results([(c, note, True) for c in result.tool_calls])
                    result = provider.step()
                    _add_usage(usage, result)
                    answer = STEP_LIMIT_ANSWER if result.tool_calls else _final_text(result)
                    break

                tool_results = []
                for call in result.tool_calls:
                    yield {"type": "tool_call", "name": call.name, "args": _preview(call.arguments)}
                    if call.parse_error is not None or call.arguments is None:
                        payload, is_error = {"error": f"Invalid JSON arguments: {call.parse_error}"}, True
                    elif call.name == "run_sql" and ctx.sql_failures > settings.max_sql_retries:
                        payload, is_error = {
                            "error": "SQL retry budget used up. Stop calling run_sql and tell the user you could "
                                     "not answer this reliably."
                        }, True
                    else:
                        payload, is_error = execute(ctx, call.name, call.arguments)
                    summary = _summary(call.name, payload, is_error)
                    steps.append({"tool": call.name, "args": call.arguments, "ok": not is_error, "summary": summary})
                    yield {"type": "tool_result", "name": call.name, "ok": not is_error, "summary": summary}
                    tool_results.append((call, json.dumps(payload, ensure_ascii=False, default=str), is_error))
                provider.add_tool_results(tool_results)
            else:
                answer = STEP_LIMIT_ANSWER  # only reachable with max_steps < 1
        except LLMError as e:
            error = e.user_message
            yield {"type": "error", "message": e.user_message, "kind": e.kind}
        except FileNotFoundError as e:
            error = str(e)
            yield {"type": "error", "message": "Snapshot data is not available on the server.", "kind": "data"}

        if error is None:
            yield {
                "type": "answer",
                "text": answer,
                "charts": ctx.charts,
                "sources": list(ctx.sources.values()),
                "sql": ctx.sql_log,
                "usage": usage,
                "latency_ms": int((time.perf_counter() - t0) * 1000),
                "trace_id": trace_id,
            }
    except Exception as e:
        error = error or f"internal error ({type(e).__name__})"
        raise
    finally:
        # Written even when the stream breaks or the client goes away, so failures leave a trace too.
        _write_trace({
            "trace_id": trace_id,
            "ts": datetime.now(UTC).isoformat(),
            "provider": provider.name,
            "model": provider.model,
            "question": question,
            "steps": steps,
            "sql": ctx.sql_log,
            "answer": answer,
            "error": error,
            "usage": usage,
            "latency_ms": int((time.perf_counter() - t0) * 1000),
        })


def _add_usage(usage: dict[str, int], result: StepResult) -> None:
    for k, v in result.usage.items():
        usage[k] = usage.get(k, 0) + v


def _final_text(result: StepResult) -> str:
    if result.stop == "refusal":
        return result.text or "ขออภัย ไม่สามารถตอบคำถามนี้ได้ (the model declined this request)."
    text = result.text.strip()
    if text and result.stop == "max_tokens":
        text += "\n\n(คำตอบถูกตัดเพราะยาวเกินกำหนด)"
    return text


def _write_trace(record: dict[str, Any]) -> None:
    """Append-only JSONL trace (no API keys ever reach this function)."""
    try:
        settings.trace_dir.mkdir(parents=True, exist_ok=True)
        path = settings.trace_dir / f"{datetime.now(UTC):%Y-%m-%d}.jsonl"
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
    except OSError:
        pass  # tracing must never break a user request
