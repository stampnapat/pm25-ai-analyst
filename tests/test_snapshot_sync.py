"""Snapshot sync: only a complete, readable download replaces the current file, and an unchanged one is skipped."""

from __future__ import annotations

import shutil

import httpx

from app import snapshot_sync
from app.snapshot_sync import _download, _valid_json, _valid_snapshot

URL = "https://example.invalid/snapshot.duckdb"


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_bad_downloads_keep_the_good_snapshot(snapshot_path, tmp_path):
    dest = tmp_path / "snapshot.duckdb"
    shutil.copy(snapshot_path, dest)
    good = dest.read_bytes()
    bodies = {
        "html": httpx.Response(200, content=b"<!DOCTYPE html><html>rate limited</html>"),
        "half": httpx.Response(200, content=good[: len(good) // 2]),
        # server announced more bytes than it sent
        "short": httpx.Response(200, content=good[:-10], headers={"content-length": str(len(good))}),
    }
    for name, resp in bodies.items():
        if name == "short":
            # MockTransport would otherwise reset content-length to the real body size
            resp = httpx.Response(200, stream=httpx.ByteStream(good[:-10]), headers={"content-length": str(len(good))})
        with _client(lambda req, resp=resp: resp) as c:
            assert _download(URL, dest, c, _valid_snapshot) is False, name
        assert dest.read_bytes() == good, name
    assert sorted(p.name for p in tmp_path.iterdir()) == ["snapshot.duckdb"]


def test_unchanged_snapshot_is_not_downloaded_again(snapshot_path, tmp_path):
    dest = tmp_path / "snapshot.duckdb"
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req.headers.get("if-none-match"))
        if req.headers.get("if-none-match") == '"v1"':
            return httpx.Response(304)
        return httpx.Response(200, content=snapshot_path.read_bytes(), headers={"etag": '"v1"'})

    snapshot_sync._validators.clear()
    with _client(handler) as c:
        assert _download(URL, dest, c, _valid_snapshot) is True
        mtime = dest.stat().st_mtime_ns
        assert _download(URL, dest, c, _valid_snapshot) is False
    assert seen == [None, '"v1"'] and dest.stat().st_mtime_ns == mtime


def test_brief_must_be_json(tmp_path):
    dest = tmp_path / "daily_brief.json"
    dest.write_text('{"text": "ok"}')
    with _client(lambda req: httpx.Response(200, content=b"<html>oops")) as c:
        assert _download("https://example.invalid/b.json", dest, c, _valid_json) is False
    assert dest.read_text() == '{"text": "ok"}'
    with _client(lambda req: httpx.Response(200, content=b'{"text": "new"}')) as c:
        assert _download("https://example.invalid/b.json", dest, c, _valid_json) is True
    assert dest.read_text() == '{"text": "new"}'
