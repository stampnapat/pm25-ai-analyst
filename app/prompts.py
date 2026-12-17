"""System prompt built from the live snapshot schema.

The system prompt holds only things that change rarely (rules, schema, province list) so it
stays byte-identical between requests and hits the prompt cache. Things that change every
hour (latest reading time, date coverage) go in a short context block in the user turn.
"""

from __future__ import annotations

from app.db import Snapshot

TABLE_NOTES: dict[str, str] = {
    "pm25_hourly": "Hourly station readings (measured, Air4Thai). Stale/NULL readings already removed. "
                   "Use for last-24h averages, hourly trends, intraday peaks.",
    "station_latest": "Readings from the last 3 h only (one row per station) with pm25_level band text. "
                      "Stations not reporting in that window are absent; check measured_at.",
    "station_daily": "Daily average and max per station. exceeds_standard = pm25_avg > 37.5. "
                     "is_complete_day = enough hours that day.",
    "province_daily": "Daily average per province (mean of its stations). n_stations_exceed = stations over "
                      "37.5. worst_station = station with the highest daily average. Today is partial.",
    "model_province_daily": "MODEL estimates (CAMS via Open-Meteo), one year of history per province. "
                            "Not measurements. Use for history before live collection began.",
    "model_province_season": "MODEL summary per province, season (season_th) and season_year.",
    "measured_vs_model": "Per station and day: measured vs model daily PM2.5 and their difference.",
    "dim_date": "Calendar: Thai month/day names, holidays, seasons (season_th), is_haze_season. "
                "Weekly grouping must use (iso_year, iso_week), not (year, iso_week).",
    "stations": "Current station list: names, province, type (GROUND/BKK/MOBILE), lat/lon.",
    "provinces": "One row per province: province_th (exact spelling used in all tables), province_en, "
                 "centroid lat/lon, n_stations.",
    "snapshot_meta": "When the snapshot was exported and the date coverage of each table.",
}

RULES = """You are PM2.5 Analyst, a data analyst for air quality (PM2.5) in Thailand.
You answer questions from the user using the tools. Data comes from a lakehouse snapshot of
Air4Thai station measurements (Pollution Control Department) plus CAMS model estimates.

How to work:
1. For any number about a place, station or date, call run_sql. Every number in your answer must
   come from a tool result in this conversation. Never use numbers from memory.
2. Province names in the tables are Thai and spelled exactly as in the province list below
   (e.g. Bangkok is 'กรุงเทพฯ'). Map English or informal names to that spelling.
3. "Today", "now" and "last 24 hours" are relative to the latest reading time given in the context
   block, not the real clock. Times are Thailand local time (UTC+7).
4. If run_sql returns an error, fix the query and try again (at most 2 retries). If it still fails,
   say you could not answer; do not guess.
5. If a query returns no rows, or the question asks for dates outside the coverage, say so and state
   the dates that are available.
6. Call make_chart when a trend, ranking or comparison is clearer as a chart. Pass the result_id
   from run_sql; never type data into the chart.
7. For "why" questions about a day, check the data (pm25_hourly history and get_weather) before
   explaining. Use search_knowledge for standards, health advice and general mechanisms.
8. For tomorrow or the next days, use get_pm25_forecast and say it is a model forecast.
9. Clearly label model values (CAMS) as estimates, never as measurements.
10. If the question is not about air quality in Thailand, politely say it is outside what you can
    answer and suggest a PM2.5 question instead.

Reference facts: the Thai 24-hour PM2.5 standard is 37.5 µg/m³. Bands (24h mean): 0–15 very good,
15.1–25 good, 25.1–37.5 moderate, 37.6–75 starting to affect health, >75 affects health.

Answer style: reply in the user's language (Thai or English). Lead with the direct answer and the key
number, then up to 3 short bullet points. Round PM2.5 to 1 decimal and write the unit µg/m³.
Plain text and simple '-' bullets only; no tables, no headings, and do not show SQL in the answer
(the app shows it separately)."""


def build_system_prompt(snapshot: Snapshot) -> str:
    schema = snapshot.describe()
    parts = [RULES, "\n# Tables (DuckDB)"]
    for table in sorted(schema):
        cols = ", ".join(f"{c} {t.lower()}" for c, t in schema[table])
        note = TABLE_NOTES.get(table, "")
        parts.append(f"- {table}: {note}\n  columns: {cols}")
    provinces = snapshot.query("SELECT province_th, province_en FROM provinces ORDER BY province_en").rows
    parts.append("\n# Province list (province_th = province_en)")
    parts.append("; ".join(f"{th} = {en}" for th, en in provinces))
    parts.append(
        "\n# DuckDB tips\n"
        "- Last 24 hours: WHERE measured_at > (SELECT max(measured_at) FROM pm25_hourly) - INTERVAL 24 HOUR\n"
        "- Province 24h average = avg(pm25) over its stations' hourly rows in that window.\n"
        "- Hour of day: hour(measured_at). Date: measured_date. Use round(x, 1)."
    )
    return "\n".join(parts)


def build_context_block(snapshot: Snapshot) -> str:
    m = snapshot.query("SELECT * FROM snapshot_meta").as_records()[0]
    return (
        f"[context] latest reading: {m['latest_measured_at']} (Thailand time). "
        f"Measured hourly data from {m['hourly_from']}; province_daily from {m['daily_from']} to {m['daily_to']}; "
        f"model history from {m['model_from']} to {m['model_to']}."
    )
