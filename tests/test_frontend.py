"""Front-end logic (charts, chat helpers) run under node, plus the settings form markup."""

from __future__ import annotations

import json
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import main

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "tests" / "js"
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def _node(script: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["node", str(JS / script), *args], capture_output=True, text=True, timeout=30)


@needs_node
@pytest.mark.parametrize("script", ["charts.test.js", "chat_util.test.js"])
def test_js(script):
    r = _node(script)
    assert r.returncode == 0 and "FAIL" not in r.stdout, r.stdout + r.stderr


@needs_node
def test_trimmed_history_is_accepted_by_the_server(snapshot, monkeypatch):
    from tests.test_agent_and_api import FakeProvider, final

    monkeypatch.setattr(main, "get_snapshot", lambda: snapshot)
    monkeypatch.setattr(main, "make_provider", lambda *a, **k: FakeProvider([final("ok")]))
    main.limiter.hits.clear()
    client = TestClient(main.app)
    history = json.loads(_node("chat_util.test.js", "print-history").stdout)
    body = {"question": "ต่อ", "provider": "gemini", "history": history}
    assert client.post("/api/chat", json=body, headers={"X-LLM-Key": "k"}).status_code == 200
    raw = [{"role": "user", "content": "q"}, {"role": "assistant", "content": "ก" * 4001}]
    assert client.post("/api/chat", json={**body, "history": raw}, headers={"X-LLM-Key": "k"}).status_code == 422


class _Buttons(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_form, self.buttons = False, []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form" and a.get("id") == "settings-form":
            self.in_form = True
        elif tag == "button" and self.in_form:
            self.buttons.append(a)

    def handle_endtag(self, tag):
        if tag == "form":
            self.in_form = False


def test_enter_in_settings_saves():
    """Enter in a form field clicks the first submit button: it must be save, not cancel."""
    p = _Buttons()
    p.feed((ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8"))
    submits = [b for b in p.buttons if b.get("type", "submit") == "submit"]
    assert submits and submits[0].get("value") == "save"
    assert all(b.get("value") != "cancel" for b in submits)
