"""Generate the AI daily brief shown on the dashboard.

Runs the same agent (same tools, same guardrails) with a fixed instruction, so every number in
the brief comes from SQL on the snapshot. Writes data/daily_brief.json.

    GEMINI_API_KEY=... uv run python scripts/daily_brief.py --provider gemini
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.agent import run_agent  # noqa: E402
from app.db import Snapshot  # noqa: E402
from app.llm import make_provider  # noqa: E402
from app.rag import KnowledgeIndex  # noqa: E402

INSTRUCTION = (
    "เขียนสรุปสถานการณ์ฝุ่น PM2.5 ของประเทศไทยประจำวันนี้ สำหรับแสดงบนหน้า dashboard "
    "ใช้ run_sql หาข้อมูลจริงก่อนเขียน: (1) จำนวนจังหวัดที่ค่าเฉลี่ย 24 ชม. เกิน 37.5 "
    "(2) 3 จังหวัดที่สูงสุดพร้อมค่า (3) เทียบค่าเฉลี่ยทั้งประเทศกับ 24 ชม. ก่อนหน้า "
    "และใช้ get_pm25_forecast ของจังหวัดที่สูงสุดเพื่อบอกแนวโน้มพรุ่งนี้ (ระบุว่าเป็นค่าพยากรณ์จากแบบจำลอง) "
    "ตอบเป็นภาษาไทย 3-4 ประโยคสั้นๆ ไม่ใช้ bullet ไม่ต้องสร้างกราฟ"
)


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--provider", default="gemini")
    p.add_argument("--model", default=None)
    p.add_argument("--out", type=Path, default=ROOT / "data" / "daily_brief.json")
    args = p.parse_args()

    snapshot = Snapshot()
    provider = make_provider(args.provider, api_key=None, model=args.model)
    answer, error = None, None
    for ev in run_agent(INSTRUCTION, provider, snapshot, KnowledgeIndex()):
        if ev["type"] == "answer":
            answer = ev
        elif ev["type"] == "error":
            error = ev["message"]
    if not answer or not answer["text"]:
        print(f"Brief failed: {error}", file=sys.stderr)
        return 1

    meta = snapshot.query("SELECT latest_measured_at FROM snapshot_meta").rows[0]
    payload = {
        "text": answer["text"],
        "as_of": meta[0],
        "model": f"{provider.name}/{provider.model}",
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "sql": [q["sql"] for q in answer["sql"] if "error" not in q],
    }
    args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(answer["text"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
