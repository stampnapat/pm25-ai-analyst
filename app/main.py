"""FastAPI app: static dashboard page, dashboard JSON, and the streaming chat endpoint.

Run locally:  uv run uvicorn app.main:app --reload
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections import defaultdict, deque
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import dashboard as dash
from app.agent import run_agent
from app.config import ROOT, settings
from app.db import get_snapshot
from app.llm import PROVIDERS, LLMError, make_provider
from app.rag import get_index
from app.snapshot_sync import start_background_sync


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    start_background_sync()  # no-op unless PM25_SNAPSHOT_URL is set
    yield


app = FastAPI(title="Thai PM2.5 AI Analyst", docs_url="/api/docs", redoc_url=None, lifespan=lifespan)
STATIC = ROOT / "app" / "static"
app.mount("/static", StaticFiles(directory=STATIC), name="static")
_http = httpx.Client(timeout=10)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["X-Frame-Options"] = "SAMEORIGIN"
    return resp


# ------------------------------------------------------------------ rate limit

class RateLimiter:
    """Sliding window per client IP. In-memory is enough for a single-instance demo."""

    def __init__(self, limit: int, window_s: int):
        self.limit, self.window_s = limit, window_s
        self.hits: dict[str, deque[float]] = defaultdict(deque)
        self.lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.time()
        with self.lock:
            q = self.hits[key]
            while q and now - q[0] > self.window_s:
                q.popleft()
            if len(q) >= self.limit:
                return False
            q.append(now)
            return True


limiter = RateLimiter(settings.rate_limit_requests, settings.rate_limit_window_s)


def client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for")
    return fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else "unknown")


# ------------------------------------------------------------------ pages + data

@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.get("/api/health")
def health() -> dict[str, Any]:
    try:
        m = dash.meta(get_snapshot())
        return {"ok": True, "latest_measured_at": m["latest_measured_at"]}
    except FileNotFoundError:
        return JSONResponse({"ok": False, "error": "snapshot missing"}, status_code=503)


@app.get("/api/config")
def config() -> dict[str, Any]:
    server_key = settings.server_provider is not None
    return {
        "providers": [{"id": k, **v} for k, v in PROVIDERS.items()],
        "server_key_provider": settings.server_provider if server_key else None,
        "limits": {"requests": settings.rate_limit_requests, "window_s": settings.rate_limit_window_s},
    }


@app.get("/api/provinces")
def provinces() -> list[dict[str, Any]]:
    return dash.provinces(get_snapshot())


@app.get("/api/dashboard")
def dashboard(province: str | None = Query(default=None, max_length=60)) -> dict[str, Any]:
    try:
        return dash.dashboard(get_snapshot(), province)
    except FileNotFoundError as e:
        raise HTTPException(503, "Snapshot not available yet") from e


# ------------------------------------------------------------------ chat

class Turn(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    content: str = Field(max_length=4000)


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    provider: str = "anthropic"
    model: str | None = Field(default=None, max_length=80)
    history: list[Turn] = Field(default_factory=list, max_length=8)


def _sse(event: dict[str, Any]) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"


@app.post("/api/chat")
def chat(req: ChatRequest, request: Request, x_llm_key: str | None = Header(default=None)) -> StreamingResponse:
    if not limiter.allow(client_ip(request)):
        raise HTTPException(429, "ถามถี่เกินไป ลองใหม่ในอีกไม่กี่นาที (rate limit)")

    api_key = (x_llm_key or "").strip() or None
    if api_key is None:
        # Server-side key only for local dev / evals, and only for the configured provider.
        if settings.server_provider != req.provider:
            raise HTTPException(400, "กรุณาใส่ API key ของคุณในหน้าตั้งค่า (bring your own key)")
        if req.provider == "anthropic" and not os.environ.get("ANTHROPIC_API_KEY"):
            api_key = None  # SDK falls back to an `ant auth login` profile
    if req.provider not in PROVIDERS:
        raise HTTPException(400, "Unknown provider")

    try:
        provider = make_provider(req.provider, api_key=api_key, model=req.model or settings.server_model)
    except LLMError as e:
        raise HTTPException(400, e.user_message) from e

    history = [t.model_dump() for t in req.history]

    def stream() -> Iterator[str]:
        try:
            for event in run_agent(req.question, provider, get_snapshot(), get_index(), history, http=_http):
                yield _sse(event)
        except Exception:  # never leak internals (or the key) to the client
            yield _sse({"type": "error", "message": "Server error while answering.", "kind": "server"})
        yield _sse({"type": "done"})

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
