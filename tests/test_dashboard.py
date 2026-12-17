"""Dashboard numbers on the fixture's coverage gaps (see conftest.py)."""

from datetime import UTC, datetime

from app import dashboard as dash


def test_ranking_skips_partial_and_stale_provinces(snapshot):
    names = [r["province_th"] for r in dash.ranking(snapshot)]
    assert names == ["เชียงใหม่", "กรุงเทพฯ", "ขอนแก่น"]  # not นครราชสีมา (9 h, 7 h old) or ลำปาง (10 h)


def test_stale_province_is_no_recent_data_not_bangkok(snapshot):
    for name in ("นครราชสีมา", "ระยอง"):  # old readings only / a station but no readings
        d = dash.dashboard(snapshot, name)["province"]
        assert d["province_th"] == name and d["status"] == "no_recent_data"
        assert d["avg_24h"] is None and d["level"] is None
    assert dash.province_detail(snapshot, "นครราชสีมา")["last_measured_at"] == "2026-12-15 03:00:00"


def test_partial_province_is_marked(snapshot):
    d = dash.province_detail(snapshot, "ลำปาง")
    assert d["status"] == "partial" and d["hours_with_data"] == 10 and d["avg_24h"] == 50.0


def test_delta_needs_comparable_windows(snapshot):
    cnx = dash.province_detail(snapshot, "เชียงใหม่")  # previous 24 h has 6 hours
    assert cnx["status"] == "ok" and cnx["delta"] is None and cnx["avg_prev_24h"] is None


def test_hero_delta_from_unrounded_averages(snapshot):
    cur, prev = snapshot.query("""
        WITH t AS (SELECT max(measured_at) AS now FROM pm25_hourly)
        SELECT avg(pm25) FILTER (WHERE measured_at > now - INTERVAL 24 HOUR),
               avg(pm25) FILTER (WHERE measured_at <= now - INTERVAL 24 HOUR AND measured_at > now - INTERVAL 48 HOUR)
        FROM pm25_hourly, t WHERE province_th = 'กรุงเทพฯ'""").rows[0]
    d = dash.province_detail(snapshot, "กรุงเทพฯ")
    assert d["delta"] == round(cur - prev, 1)
    assert d["delta"] == next(r["delta"] for r in dash.ranking(snapshot) if r["province_th"] == "กรุงเทพฯ")


def test_hourly_trend_has_station_counts_and_hides_thin_hours(snapshot):
    hourly = dash.province_detail(snapshot, "กรุงเทพฯ")["hourly"]
    thin = next(h for h in hourly if h["hour"] == "2026-12-15 05:00:00")
    assert thin["n_stations"] == 1 and thin["pm25"] is None  # 1 of 3 stations is not the province average
    assert all(h["n_stations"] == 3 and h["pm25"] is not None for h in hourly if h is not thin)


def test_legend_uses_pcd_ranges():
    assert [item["name"].split(" ")[-1] for item in dash.legend()] == ["0–15", "15.1–25", "25.1–37.5", "37.6–75", ">75"]


def test_snapshot_age():
    m = {"latest_measured_at": "2026-12-15 10:00:00", "exported_at_utc": "2026-12-15 03:30:00"}
    age = dash.snapshot_age(m, now_utc=datetime(2026, 12, 15, 9, 0, tzinfo=UTC))  # 16:00 in Bangkok
    assert age == {"latest_reading_age_hours": 6.0, "export_age_hours": 5.5}
