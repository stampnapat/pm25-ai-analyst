"""Run the eval set against a provider and write a scored report.

Examples:
    # Free: Gemini free tier (key from GEMINI_API_KEY)
    uv run python evals/run_eval.py --provider gemini

    # Claude (ANTHROPIC_API_KEY or `ant auth login`)
    uv run python evals/run_eval.py --provider anthropic --model claude-haiku-5-5

    # Only check that every gold SQL still runs on the snapshot (no LLM, used in CI)
    uv run python evals/run_eval.py --check-gold

Grading is deterministic (evals/grader.py): gold values come from gold_sql on the same snapshot,
numbers are matched within a tolerance as figures of the answer (not dates or constants), and tool use
is checked by successful calls. No LLM judge. A case that still hits a provider error (429/5xx/network)
after the retries is reported as skipped and left out of the pass rate.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.agent import run_agent  # noqa: E402
from app.db import Snapshot  # noqa: E402
from app.llm import make_provider  # noqa: E402
from app.rag import KnowledgeIndex  # noqa: E402
from evals.grader import grade, numbers_in, value_present  # noqa: E402,F401

TRANSIENT = {"rate_limit", "server", "network"}


def load_cases(path: Path) -> list[dict[str, Any]]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def check_gold(cases, snapshot: Snapshot) -> int:
    bad = 0
    for c in cases:
        if "gold_sql" not in c:
            continue
        try:
            rows = snapshot.query(c["gold_sql"]).as_records()
            missing = [col for col in c.get("check", []) if rows and col not in rows[0]]
            nulls = [col for row in rows[: c.get("rows", 1)] for col in c.get("check", [])
                     if col in row and row[col] is None]
            status = ("EMPTY" if not rows else f"BAD cols {missing}" if missing
                      else f"NULL {sorted(set(nulls))}" if nulls else "OK ")
        except Exception as e:  # noqa: BLE001
            status = f"ERROR {e}"
        if status != "OK ":
            bad += 1
        print(f"{status:<6} {c['id']}")
    return bad


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--provider", default="gemini")
    p.add_argument("--model", default=None)
    p.add_argument("--cases", type=Path, default=ROOT / "evals" / "questions.yaml")
    p.add_argument("--only", default=None, help="comma-separated case ids or categories")
    p.add_argument("--retries", type=int, default=3, help="retries per case on rate-limit/5xx/network errors")
    p.add_argument("--sleep", type=float, default=0.0, help="seconds between cases (free-tier rate limits)")
    p.add_argument("--check-gold", action="store_true")
    args = p.parse_args()

    snapshot = Snapshot()
    cases = load_cases(args.cases)
    if args.only:
        keep = set(args.only.split(","))
        cases = [c for c in cases if c["id"] in keep or c["category"] in keep]
    if args.check_gold:
        return 1 if check_gold(cases, snapshot) else 0

    knowledge = KnowledgeIndex()
    aliases = dict(snapshot.query("SELECT province_th, province_en FROM provinces").rows)
    provider_probe = make_provider(args.provider, api_key=None, model=args.model)
    model = provider_probe.model
    out_dir = ROOT / "evals" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    jsonl = out_dir / f"{stamp}_{args.provider}_{model}.jsonl"

    records = []
    for i, case in enumerate(cases, 1):
        retries = 0
        while True:  # retry transient provider errors so quota hiccups are not scored as wrong answers
            provider = make_provider(args.provider, api_key=None, model=args.model)
            tools, answer, error, error_kind = [], None, None, None
            tool_errors = 0
            t0 = time.perf_counter()
            for ev in run_agent(case["question"], provider, snapshot, knowledge):
                if ev["type"] == "tool_call":
                    tools.append({"name": ev["name"], "args": ev.get("args", ""), "ok": False})
                elif ev["type"] == "tool_result":
                    if tools:
                        tools[-1]["ok"] = bool(ev["ok"])
                    tool_errors += not ev["ok"]
                elif ev["type"] == "answer":
                    answer = ev
                elif ev["type"] == "error":
                    error, error_kind = ev["message"], ev.get("kind")
            if error_kind in TRANSIENT and retries < args.retries:
                retries += 1
                wait = 20 * retries
                print(f"      {case['id']}: {error_kind}, retry {retries} in {wait}s")
                time.sleep(wait)
                continue
            break
        latency = time.perf_counter() - t0
        # Still a provider error after the retries: not the agent's answer, so not scored.
        skipped = error_kind in TRANSIENT
        passed, reasons = (False, [f"skipped (provider error): {error}"]) if skipped else \
            grade(case, answer, tools, error, snapshot, aliases)
        rec = {
            "id": case["id"], "category": case["category"], "question": case["question"],
            "passed": passed, "skipped": skipped, "reasons": reasons,
            "tools": [t["name"] for t in tools], "tool_ok": [t["ok"] for t in tools], "tool_errors": tool_errors,
            "latency_s": round(latency, 2), "usage": (answer or {}).get("usage", {}),
            "answer": (answer or {}).get("text"), "error": error, "retries": retries,
        }
        records.append(rec)
        with jsonl.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        mark = "SKIP" if skipped else "PASS" if passed else "FAIL"
        print(f"[{i:>2}/{len(cases)}] {mark} {case['id']:<28} {latency:5.1f}s  {'; '.join(reasons)[:100]}")
        if args.sleep:
            time.sleep(args.sleep)

    report = write_report(records, args.provider, model, jsonl)
    print(f"\nReport: {report}")
    return 0


def write_report(records, provider: str, model: str, jsonl: Path) -> Path:
    cats: dict[str, list[dict]] = {}
    for r in records:
        cats.setdefault(r["category"], []).append(r)
    lat = sorted(r["latency_s"] for r in records)
    p95 = lat[min(len(lat) - 1, int(round(0.95 * (len(lat) - 1))))] if lat else 0
    tok_in = sum(r["usage"].get("input_tokens", 0) for r in records)
    tok_out = sum(r["usage"].get("output_tokens", 0) for r in records)
    cache = sum(r["usage"].get("cache_read_tokens", 0) for r in records)
    passed = sum(r["passed"] for r in records)
    skipped = sum(r.get("skipped", False) for r in records)
    scored = len(records) - skipped
    lines = [
        f"# Eval report — {provider} / {model}",
        "",
        f"Run: {jsonl.stem} · cases: {len(records)}",
        "",
        f"**Overall: {passed}/{scored} passed ({100 * passed / max(1, scored):.0f}%)**"
        + (f" · {skipped} skipped (provider error after retries, not in the pass rate)" if skipped else ""),
        "",
        "| Category | Passed | Rate | Skipped |",
        "|---|---|---|---|",
    ]
    for cat, rs in sorted(cats.items()):
        ok = sum(r["passed"] for r in rs)
        sk = sum(r.get("skipped", False) for r in rs)
        n = len(rs) - sk
        rate = f"{100 * ok / n:.0f}%" if n else "–"
        lines.append(f"| {cat} | {ok}/{n} | {rate} | {sk} |")
    lines += [
        "",
        f"- Latency p50 {statistics.median(lat) if lat else 0:.1f}s · p95 {p95:.1f}s",
        f"- Tokens: input {tok_in:,} (cache read {cache:,}) · output {tok_out:,}",
        f"- Tool calls with errors (self-corrected or not): {sum(r['tool_errors'] for r in records)}",
        f"- Provider retries (rate limit / 5xx / network): {sum(r.get('retries', 0) for r in records)}",
        f"- Skipped (provider error after retries): {skipped}",
        f"- Avg tool calls per question: {sum(len(r['tools']) for r in records) / max(1, len(records)):.1f}",
        "",
        "## Failures",
        "",
    ]
    for r in records:
        if not r["passed"] and not r.get("skipped"):
            lines.append(f"- `{r['id']}`: {'; '.join(r['reasons'])}")
    if skipped:
        lines += ["", "## Skipped (provider error)", ""]
        lines += [f"- `{r['id']}`: {r['error']}" for r in records if r.get("skipped")]
    path = jsonl.with_suffix(".md")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


if __name__ == "__main__":
    sys.exit(main())
