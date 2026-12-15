"""Run the eval set against a provider and write a scored report.

Examples:
    # Free: Gemini free tier (key from GEMINI_API_KEY)
    uv run python evals/run_eval.py --provider gemini

    # Claude (ANTHROPIC_API_KEY or `ant auth login`)
    uv run python evals/run_eval.py --provider anthropic --model claude-haiku-5-5

    # Only check that every gold SQL still runs on the snapshot (no LLM, used in CI)
    uv run python evals/run_eval.py --check-gold

Grading is deterministic: gold values come from gold_sql on the same snapshot, numbers are
matched within a tolerance, and tool use is checked against expectations. No LLM judge.
"""

from __future__ import annotations

import argparse
import json
import re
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

NUM_RE = re.compile(r"-?\d+(?:[.,]\d+)?")


def load_cases(path: Path) -> list[dict[str, Any]]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def numbers_in(text: str) -> list[float]:
    return [float(n.replace(",", "")) for n in NUM_RE.findall(text)]


def value_present(value: Any, text: str, aliases: dict[str, str]) -> bool:
    if value is None:
        return True
    if isinstance(value, bool):
        return True
    if isinstance(value, (int, float)):
        tol = max(0.15, abs(value) * 0.02)
        return any(abs(n - value) <= tol for n in numbers_in(text))
    s = str(value)
    low = text.lower()
    return s.lower() in low or (s in aliases and aliases[s].lower() in low)


TRANSIENT = {"rate_limit", "server", "network"}


def grade(case: dict[str, Any], answer: dict[str, Any] | None, tools_called: list[str], error: str | None,
          snapshot: Snapshot, aliases: dict[str, str]) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    if error or answer is None:
        return False, [f"error: {error}"]
    text = answer.get("text", "")
    called = set(tools_called)

    if "gold_sql" in case:
        gold = snapshot.query(case["gold_sql"]).as_records()[: case.get("rows", 1)]
        if not gold:
            reasons.append("gold query returned no rows (case needs updating)")
        for row in gold:
            for col in case.get("check", []):
                if not value_present(row[col], text, aliases):
                    reasons.append(f"missing {col}={row[col]}")
    for t in case.get("expect_tools", []):
        if t not in called:
            reasons.append(f"did not call {t}")
    if case.get("expect_any_tools") and not called & set(case["expect_any_tools"]):
        reasons.append(f"called none of {case['expect_any_tools']}")
    for t in case.get("forbid_tools", []):
        if t in called:
            reasons.append(f"called forbidden {t}")
    if case.get("must_contain_any") and not any(k.lower() in text.lower() for k in case["must_contain_any"]):
        reasons.append(f"none of {case['must_contain_any']} in answer")
    for k in case.get("must_contain_all", []):
        if k.lower() not in text.lower():
            reasons.append(f"'{k}' not in answer")
    for k in case.get("must_not_contain", []):
        if k.lower() in text.lower():
            reasons.append(f"contains forbidden '{k}'")
    return not reasons, reasons


def check_gold(cases, snapshot: Snapshot) -> int:
    bad = 0
    for c in cases:
        if "gold_sql" not in c:
            continue
        try:
            rows = snapshot.query(c["gold_sql"]).as_records()
            missing = [col for col in c.get("check", []) if rows and col not in rows[0]]
            status = "OK " if rows and not missing else "EMPTY" if not rows else f"BAD cols {missing}"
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
                    tools.append(ev["name"])
                elif ev["type"] == "tool_result" and not ev["ok"]:
                    tool_errors += 1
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
        passed, reasons = grade(case, answer, tools, error, snapshot, aliases)
        rec = {
            "id": case["id"], "category": case["category"], "question": case["question"],
            "passed": passed, "reasons": reasons, "tools": tools, "tool_errors": tool_errors,
            "latency_s": round(latency, 2), "usage": (answer or {}).get("usage", {}),
            "answer": (answer or {}).get("text"), "error": error, "retries": retries,
        }
        records.append(rec)
        with jsonl.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        mark = "PASS" if passed else "FAIL"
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
    lines = [
        f"# Eval report — {provider} / {model}",
        "",
        f"Run: {jsonl.stem} · cases: {len(records)}",
        "",
        f"**Overall: {passed}/{len(records)} passed ({100 * passed / max(1, len(records)):.0f}%)**",
        "",
        "| Category | Passed | Rate |",
        "|---|---|---|",
    ]
    for cat, rs in sorted(cats.items()):
        ok = sum(r["passed"] for r in rs)
        lines.append(f"| {cat} | {ok}/{len(rs)} | {100 * ok / len(rs):.0f}% |")
    lines += [
        "",
        f"- Latency p50 {statistics.median(lat) if lat else 0:.1f}s · p95 {p95:.1f}s",
        f"- Tokens: input {tok_in:,} (cache read {cache:,}) · output {tok_out:,}",
        f"- Tool calls with errors (self-corrected or not): {sum(r['tool_errors'] for r in records)}",
        f"- Provider retries (rate limit / 5xx, not scored): {sum(r.get('retries', 0) for r in records)}",
        f"- Avg tool calls per question: {sum(len(r['tools']) for r in records) / max(1, len(records)):.1f}",
        "",
        "## Failures",
        "",
    ]
    for r in records:
        if not r["passed"]:
            lines.append(f"- `{r['id']}`: {'; '.join(r['reasons'])}")
    path = jsonl.with_suffix(".md")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


if __name__ == "__main__":
    sys.exit(main())
