"""Deterministic dashboard numbers (no LLM involved)."""

from __future__ import annotations

import json
from typing import Any

from app.config import ROOT
from app.db import Snapshot

LEVELS = [
    (15.0, "ดีมาก", "#4FB3E8", "เหมาะสำหรับกิจกรรมกลางแจ้งและการท่องเที่ยว"),
    (25.0, "ดี", "#7CC35B", "ทำกิจกรรมกลางแจ้งได้ตามปกติ"),
    (37.5, "ปานกลาง", "#F2CF3A", "กลุ่มเสี่ยงที่มีอาการ เช่น ไอ หายใจลำบาก ควรลดเวลากิจกรรมกลางแจ้ง"),
    (75.0, "เริ่มมีผลกระทบต่อสุขภาพ", "#F39A2B",
     "สูงกว่าเกณฑ์มาตรฐาน 37.5 µg/m³ · กลุ่มเสี่ยงควรลดกิจกรรมกลางแจ้งและสวมหน้ากาก N95"),
    (float("inf"), "มีผลกระทบต่อสุขภาพ", "#E5484D",
     "ทุกคนควรหลีกเลี่ยงกิจกรรมกลางแจ้ง สวมหน้ากาก N95 หากจำเป็นต้องออกนอกอาคาร"),
]
DEFAULT_PROVINCE = "กรุงเทพฯ"
WINDOW = "INTERVAL 24 HOUR"


def level(v: float | None) -> dict[str, Any] | None:
    if v is None:
        return None
    for i, (mx, name, color, advice) in enumerate(LEVELS, start=1):
        if v <= mx:
            return {"level": i, "name": name, "color": color, "advice": advice}
    return None


def legend() -> list[dict[str, str]]:
    ranges = ["0–15", "15–25", "25–37.5", "37.5–75", ">75"]
    return [{"name": f"{n} {r}", "color": c} for (_, n, c, _), r in zip(LEVELS, ranges, strict=True)]


def meta(snap: Snapshot) -> dict[str, Any]:
    return snap.query("SELECT * FROM snapshot_meta").as_records()[0]


def provinces(snap: Snapshot) -> list[dict[str, Any]]:
    return snap.query(
        "SELECT province_th, province_en, n_stations FROM provinces ORDER BY province_th"
    ).as_records()


def province_detail(snap: Snapshot, province_th: str) -> dict[str, Any] | None:
    rows = snap.query(f"""
        WITH t AS (SELECT max(measured_at) AS now FROM pm25_hourly)
        SELECT
          round(avg(pm25) FILTER (WHERE measured_at > now - {WINDOW}), 1) AS avg_24h,
          round(avg(pm25) FILTER (WHERE measured_at <= now - {WINDOW}
                                   AND measured_at > now - INTERVAL 48 HOUR), 1) AS avg_prev_24h,
          count(DISTINCT station_id) FILTER (WHERE measured_at > now - {WINDOW}) AS n_stations
        FROM pm25_hourly, t
        WHERE province_th = ?
    """, [province_th]).as_records()
    if not rows or rows[0]["avg_24h"] is None:
        return None
    r = rows[0]
    hourly = snap.query("""
        WITH t AS (SELECT max(measured_at) AS now FROM pm25_hourly),
        hours AS (SELECT unnest(generate_series(now - INTERVAL 23 HOUR, now, INTERVAL 1 HOUR)) AS hour FROM t)
        SELECT hours.hour, round(avg(h.pm25), 1) AS pm25
        FROM hours LEFT JOIN pm25_hourly h
          ON h.measured_at = hours.hour AND h.province_th = ?
        GROUP BY hours.hour ORDER BY hours.hour
    """, [province_th]).rows
    return {
        "province_th": province_th,
        "avg_24h": r["avg_24h"],
        "avg_prev_24h": r["avg_prev_24h"],
        "delta": None if r["avg_prev_24h"] is None else round(r["avg_24h"] - r["avg_prev_24h"], 1),
        "n_stations": r["n_stations"],
        "level": level(r["avg_24h"]),
        "hourly": [{"hour": h, "pm25": v, "color": (level(v) or {}).get("color")} for h, v in hourly],
    }


def ranking(snap: Snapshot, limit: int = 10) -> list[dict[str, Any]]:
    rows = snap.query(f"""
        WITH t AS (SELECT max(measured_at) AS now FROM pm25_hourly),
        agg AS (
          SELECT province_th,
                 avg(pm25) FILTER (WHERE measured_at > now - {WINDOW}) AS cur,
                 avg(pm25) FILTER (WHERE measured_at <= now - {WINDOW}
                                    AND measured_at > now - INTERVAL 48 HOUR) AS prev,
                 count(DISTINCT station_id) FILTER (WHERE measured_at > now - {WINDOW}) AS n_stations
          FROM pm25_hourly, t
          WHERE measured_at > now - INTERVAL 48 HOUR
          GROUP BY province_th
        )
        SELECT province_th, round(cur, 1) AS pm25, round(cur - prev, 1) AS delta, n_stations
        FROM agg WHERE cur IS NOT NULL
        ORDER BY cur DESC LIMIT ?
    """, [limit]).as_records()
    for i, r in enumerate(rows, start=1):
        r["rank"] = i
        r["level"] = level(r["pm25"])
    return rows


def daily_brief() -> dict[str, Any] | None:
    path = ROOT / "data" / "daily_brief.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def dashboard(snap: Snapshot, province_th: str | None = None) -> dict[str, Any]:
    province_th = province_th or DEFAULT_PROVINCE
    detail = province_detail(snap, province_th) or province_detail(snap, DEFAULT_PROVINCE)
    return {
        "meta": meta(snap),
        "province": detail,
        "ranking": ranking(snap),
        "legend": legend(),
        "brief": daily_brief(),
    }
