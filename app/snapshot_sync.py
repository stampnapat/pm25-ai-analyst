"""Keep the deployed app's snapshot fresh without redeploying.

If PM25_SNAPSHOT_URL is set (e.g. a GitHub Release asset that the refresh workflow overwrites),
a background thread downloads it every PM25_SYNC_MINUTES and swaps it in atomically. The
Snapshot class notices the new mtime and reopens. The daily brief is synced the same way.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path

import httpx

from app.config import ROOT, settings

log = logging.getLogger("pm25.sync")


def _download(url: str, dest: Path, client: httpx.Client) -> bool:
    tmp = dest.with_suffix(dest.suffix + ".download")
    with client.stream("GET", url, follow_redirects=True) as r:
        if r.status_code != 200:
            log.warning("sync %s -> HTTP %s", url, r.status_code)
            return False
        with tmp.open("wb") as f:
            for chunk in r.iter_bytes():
                f.write(chunk)
    tmp.replace(dest)
    return True


def sync_once(client: httpx.Client) -> None:
    snap_url = os.environ.get("PM25_SNAPSHOT_URL")
    brief_url = os.environ.get("PM25_BRIEF_URL")
    if snap_url:
        settings.snapshot_path.parent.mkdir(parents=True, exist_ok=True)
        if _download(snap_url, settings.snapshot_path, client):
            log.info("snapshot updated from %s", snap_url)
    if brief_url:
        _download(brief_url, ROOT / "data" / "daily_brief.json", client)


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
