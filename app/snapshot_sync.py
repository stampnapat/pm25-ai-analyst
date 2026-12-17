"""Keep the deployed app's snapshot fresh without redeploying.

If PM25_SNAPSHOT_URL is set (e.g. a GitHub Release asset that the refresh workflow overwrites),
a background thread checks it every PM25_SYNC_MINUTES (conditional GET, so an unchanged file is
not re-downloaded), checks that the download is a complete, readable DuckDB file, and swaps it in
atomically. The Snapshot class notices the new mtime and reopens. The daily brief is synced the same way.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path

import duckdb
import httpx

from app.config import ROOT, settings

log = logging.getLogger("pm25.sync")


_validators: dict[str, dict[str, str]] = {}  # url -> ETag / Last-Modified of the file we hold


def _valid_snapshot(path: Path) -> bool:
    """Opens, has snapshot_meta, and every table reads to the end (a cut-off file fails here)."""
    try:
        con = duckdb.connect(str(path), read_only=True)
        try:
            if not con.execute("SELECT count(*) FROM snapshot_meta").fetchone()[0]:
                return False
            tables = con.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'")
            for (t,) in tables.fetchall():
                name = t.replace('"', '""')
                con.execute(f'SELECT count(*), bit_xor(hash(q)) FROM "{name}" AS q').fetchone()
            return True
        finally:
            con.close()
    except duckdb.Error:
        return False


def _valid_json(path: Path) -> bool:
    try:
        json.loads(path.read_text(encoding="utf-8"))
        return True
    except (ValueError, OSError):
        return False


def _download(url: str, dest: Path, client: httpx.Client, valid: Callable[[Path], bool]) -> bool:
    """Fetch url into dest if it changed. Only a complete file that passes `valid` replaces dest."""
    tmp = dest.with_suffix(dest.suffix + ".download")
    headers = {}
    if dest.exists():
        cached = _validators.get(url, {})
        if "etag" in cached:
            headers["If-None-Match"] = cached["etag"]
        if "last-modified" in cached:
            headers["If-Modified-Since"] = cached["last-modified"]
    try:
        with client.stream("GET", url, headers=headers, follow_redirects=True) as r:
            if r.status_code == 304:
                return False
            if r.status_code != 200:
                log.warning("sync %s -> HTTP %s", url, r.status_code)
                return False
            size = 0
            with tmp.open("wb") as f:
                for chunk in r.iter_bytes():
                    f.write(chunk)
                    size += len(chunk)
            expected = r.headers.get("content-length")
            plain = r.headers.get("content-encoding", "identity") == "identity"  # else the length is compressed
            if expected is not None and plain and size != int(expected):
                log.warning("sync %s -> truncated (%s of %s bytes)", url, size, expected)
                return False
            if not valid(tmp):
                log.warning("sync %s -> downloaded file is not valid, keeping the current one", url)
                return False
            tmp.replace(dest)
            _validators[url] = {k: r.headers[k] for k in ("etag", "last-modified") if k in r.headers}
            return True
    finally:
        tmp.unlink(missing_ok=True)


def sync_once(client: httpx.Client) -> None:
    snap_url = os.environ.get("PM25_SNAPSHOT_URL")
    brief_url = os.environ.get("PM25_BRIEF_URL")
    if snap_url:
        settings.snapshot_path.parent.mkdir(parents=True, exist_ok=True)
        if _download(snap_url, settings.snapshot_path, client, _valid_snapshot):
            log.info("snapshot updated from %s", snap_url)
    if brief_url:
        _download(brief_url, ROOT / "data" / "daily_brief.json", client, _valid_json)


def start_background_sync() -> None:
    if not os.environ.get("PM25_SNAPSHOT_URL"):
        return
    minutes = float(os.environ.get("PM25_SYNC_MINUTES", "30"))

    # A fresh container has no data: download it before serving, so the first page view is not empty.
    first_done = False
    if not settings.snapshot_path.exists():
        try:
            with httpx.Client(timeout=60) as client:
                sync_once(client)
            first_done = True
        except Exception as e:  # noqa: BLE001 - the loop below retries
            log.warning("initial snapshot download failed: %s", e)

    def loop() -> None:
        skip = first_done
        with httpx.Client(timeout=60) as client:
            while True:
                if not skip:
                    try:
                        sync_once(client)
                    except Exception as e:  # noqa: BLE001 - keep the loop alive
                        log.warning("snapshot sync failed: %s", e)
                skip = False
                time.sleep(minutes * 60 if settings.snapshot_path.exists() else 15)

    threading.Thread(target=loop, name="snapshot-sync", daemon=True).start()
