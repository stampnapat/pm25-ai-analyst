"""Deterministic dashboard numbers (no LLM involved)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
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
MIN_HOURS = 18        # of 24: fewer hours than this is a partial average
MAX_AGE_HOURS = 3     # last reading must be this close to the snapshot's latest reading


def level(v: float | None) -> dict[str, Any] | None:
    if v is None:
        return None
    for i, (mx, name, color, advice) in enumerate(LEVELS, start=1):
        if v <= mx:
            return {"level": i, "name": name, "color": color, "advice": advice}
    return None


def legend() -> list[dict[str, str]]:
    ranges = ["0–15", "15.1–25", "25.1–37.5", "37.6–75", ">75"]  # PCD bands
    return [{"name": f"{n} {r}", "color": c} for (_, n, c, _), r in zip(LEVELS, ranges, strict=True)]


def meta(snap: Snapshot) -> dict[str, Any]:
    return snap.query("SELECT * FROM snapshot_meta").as_records()[0]


def snapshot_age(m: dict[str, Any], now_utc: datetime | None = None) -> dict[str, float | None]:
    """Hours since the latest reading (Thailand time, UTC+7) and since the export ran."""
    now = (now_utc or datetime.now(UTC)).replace(tzinfo=None)

    def hours(ts: Any, offset: timedelta) -> float | None:
        return None if not ts else round((now + offset - datetime.fromisoformat(str(ts))).total_seconds() / 3600, 1)

    return {
        "latest_reading_age_hours": hours(m.get("latest_measured_at"), timedelta(hours=7)),
        "export_age_hours": hours(m.get("exported_at_utc"), timedelta(0)),
    }


def provinces(snap: Snapshot) -> list[dict[str, Any]]:
    return snap.query(
        "SELECT province_th, province_en, n_stations FROM provinces ORDER BY province_th"
    ).as_records()


def _r1(v: float | None) -> float | None:
    return None if v is None else round(v, 1)


def _stats(snap: Snapshot, province_th: str | None = None) -> list[dict[str, Any]]:
    """Per province: last-24h and previous-24h averages with their hour coverage and the last reading."""
    where = "AND province_th = ?" if province_th else ""
    rows = snap.query(f"""
        WITH t AS (SELECT max(measured_at) AS now FROM pm25_hourly)
        SELECT province_th,
               avg(pm25) FILTER (WHERE measured_at > now - INTERVAL 24 HOUR) AS cur,
               avg(pm25) FILTER (WHERE measured_at <= now - INTERVAL 24 HOUR) AS prev,
               count(DISTINCT measured_at) FILTER (WHERE measured_at > now - INTERVAL 24 HOUR) AS cur_hours,
               count(DISTINCT measured_at) FILTER (WHERE measured_at <= now - INTERVAL 24 HOUR) AS prev_hours,
               count(DISTINCT station_id) FILTER (WHERE measured_at > now - INTERVAL 24 HOUR) AS n_stations,
               max(measured_at) AS last_measured_at,
               date_diff('minute', max(measured_at), any_value(now)) / 60.0 AS age_hours
        FROM pm25_hourly, t
        WHERE measured_at > now - INTERVAL 48 HOUR {where}
        GROUP BY province_th
    """, [province_th] if province_th else []).as_records()
    for r in rows:
        r["recent"] = r["cur"] is not None and r["age_hours"] <= MAX_AGE_HOURS
        r["complete"] = r["recent"] and r["cur_hours"] >= MIN_HOURS
        # a delta between windows with very different coverage compares different hours of the day
        comparable = r["complete"] and r["prev_hours"] >= MIN_HOURS
        r["delta"] = _r1(r["cur"] - r["prev"]) if comparable else None  # from unrounded averages
        r["prev"] = r["prev"] if comparable else None
    return rows


def province_detail(snap: Snapshot, province_th: str) -> dict[str, Any]:
    """Hero numbers for one province. status: ok, partial (few hours) or no_recent_data."""
    rows = _stats(snap, province_th)
    r = rows[0] if rows else {"last_measured_at": None, "cur_hours": 0, "recent": False}
    if r["last_measured_at"] is None:  # nothing in the last 48 h
        r["last_measured_at"] = snap.query(
            "SELECT max(measured_at) FROM pm25_hourly WHERE province_th = ?", [province_th]).rows[0][0]
    base = {"province_th": province_th, "last_measured_at": r["last_measured_at"], "hours_with_data": r["cur_hours"]}
    if not r["recent"]:
        return {**base, "status": "no_recent_data", "avg_24h": None, "avg_prev_24h": None, "delta": None,
                "n_stations": 0, "level": None, "hourly": []}
    hourly = snap.query("""
        WITH t AS (SELECT max(measured_at) AS now FROM pm25_hourly),
        hours AS (SELECT unnest(generate_series(now - INTERVAL 23 HOUR, now, INTERVAL 1 HOUR)) AS hour FROM t)
        SELECT hours.hour, avg(h.pm25) AS pm25, count(DISTINCT h.station_id) AS n_stations
        FROM hours LEFT JOIN pm25_hourly h
          ON h.measured_at = hours.hour AND h.province_th = ?
        GROUP BY hours.hour ORDER BY hours.hour
    """, [province_th]).rows
    # an hour that only a few of the province's stations reported is not the province average
    min_stations = (r["n_stations"] + 1) // 2
    avg = _r1(r["cur"])
    return {
        **base,
        "status": "ok" if r["complete"] else "partial",
        "avg_24h": avg,
        "avg_prev_24h": _r1(r["prev"]),
        "delta": r["delta"],
        "n_stations": r["n_stations"],
        "level": level(avg),
        "hourly": [
            {"hour": h, "pm25": _r1(v) if n >= min_stations else None, "n_stations": n,
             "color": (level(_r1(v)) or {}).get("color") if n >= min_stations else None}
            for h, v, n in hourly
        ],
    }


def ranking(snap: Snapshot, limit: int = 10) -> list[dict[str, Any]]:
    """Top provinces by 24-h average; only provinces with enough hours and a recent reading are ranked."""
    rows = sorted((r for r in _stats(snap) if r["complete"]), key=lambda r: r["cur"], reverse=True)[:limit]
    return [
        {"rank": i, "province_th": r["province_th"], "pm25": _r1(r["cur"]), "delta": r["delta"],
         "n_stations": r["n_stations"], "level": level(_r1(r["cur"]))}
        for i, r in enumerate(rows, start=1)
    ]


def daily_brief() -> dict[str, Any] | None:
    path = ROOT / "data" / "daily_brief.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def dashboard(snap: Snapshot, province_th: str | None = None) -> dict[str, Any]:
    known = {p["province_th"] for p in provinces(snap)}
    if province_th not in known:  # missing or not a province name; a real province without data stays selected
        province_th = DEFAULT_PROVINCE
    detail = province_detail(snap, province_th)
    return {
        "meta": meta(snap),
        "province": detail,
        "ranking": ranking(snap),
        "legend": legend(),
        "brief": daily_brief(),
    }
