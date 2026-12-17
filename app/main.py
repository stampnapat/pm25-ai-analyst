"""FastAPI app: static dashboard page, dashboard JSON, and the streaming chat endpoint.

Run locally:  uv run uvicorn app.main:app --reload
"""

from __future__ import annotations

import ipaddress
import json
import threading
import time
from collections import deque
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from typing import Any

import duckdb
import httpx
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.types import ASGIApp, Receive, Scope, Send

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


class BodySizeLimit:
    """Reject request bodies over max_bytes with 413 before anything parses them."""

    def __init__(self, app: ASGIApp, max_bytes: int):
        self.app, self.max_bytes = app, max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        length = dict(scope["headers"]).get(b"content-length")
        if length is not None and (not length.isdigit() or int(length) > self.max_bytes):
            return await JSONResponse({"detail": "Request body too large"}, 413)(scope, receive, send)

        seen = 0

        async def limited() -> dict:
            nonlocal seen
            msg = await receive()
            seen += len(msg.get("body", b""))
            if seen > self.max_bytes:  # chunked upload without Content-Length
                raise HTTPException(413, "Request body too large")
            return msg

        await self.app(scope, limited, send)


app.add_middleware(BodySizeLimit, max_bytes=settings.max_body_bytes)


@app.middleware("http")
async def chat_rate_limit(request: Request, call_next):
    # Before the body is read or validated, so floods are cheap to turn away.
    if request.method == "POST" and request.url.path == "/api/chat" and not limiter.allow(client_ip(request)):
        return JSONResponse({"detail": "ถามถี่เกินไป ลองใหม่ในอีกไม่กี่นาที (rate limit)"}, 429)
    return await call_next(request)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["X-Frame-Options"] = "SAMEORIGIN"
    return resp


# ------------------------------------------------------------------ rate limit

class RateLimiter:
    """Sliding window per client IP. In-memory is enough for a single-instance demo.
    Idle keys are dropped and at most max_keys are kept, so memory stays bounded."""

    def __init__(self, limit: int, window_s: int, max_keys: int = settings.rate_limit_max_keys):
        self.limit, self.window_s, self.max_keys = limit, window_s, max_keys
        self.hits: dict[str, deque[float]] = {}
        self.lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.time()
        with self.lock:
            q = self.hits.pop(key, None) or deque()  # re-insert below: dict order = least recently seen first
            while q and now - q[0] > self.window_s:
                q.popleft()
            if len(q) < self.limit:
                q.append(now)
                allowed = True
            else:
                allowed = False
            self.hits[key] = q
            if len(self.hits) > self.max_keys:
                self._evict(now)
            return allowed

    def _evict(self, now: float) -> None:
        for k in [k for k, q in self.hits.items() if not q or now - q[-1] > self.window_s]:
            del self.hits[k]
        while len(self.hits) > self.max_keys:  # still full: drop the least recently seen
            del self.hits[next(iter(self.hits))]


class DailyQuota:
    """Questions answered with the server's own key today (Bangkok date). Resets on restart, which is
    fine: the provider's free-tier quota is the hard limit and there is no billing behind the key."""

    def __init__(self, limit: int):
        self.limit, self.day, self.used = limit, "", 0
        self.lock = threading.Lock()

    def take(self) -> bool:
        today = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 7 * 3600))
        with self.lock:
            if today != self.day:
                self.day, self.used = today, 0
            if self.used >= self.limit:
                return False
            self.used += 1
            return True

    def refund(self) -> None:
        """Give back a unit taken today when the question got no answer (e.g. Gemini 503)."""
        today = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 7 * 3600))
        with self.lock:
            if today == self.day and self.used > 0:
                self.used -= 1

    def remaining(self) -> int:
        today = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 7 * 3600))
        return self.limit if today != self.day else max(0, self.limit - self.used)


limiter = RateLimiter(settings.rate_limit_requests, settings.rate_limit_window_s)
server_ip_limiter = RateLimiter(settings.server_ip_limit, 3600)
server_quota = DailyQuota(settings.server_daily_limit)


def client_ip(request: Request) -> str:
    """The address our own proxy saw. Proxies append to X-Forwarded-For, so only the right-most
    settings.trusted_proxies entries are trustworthy; anything left of them is written by the client."""
    peer = request.client.host if request.client else "unknown"
    n = settings.trusted_proxies
    fwd = ",".join(request.headers.getlist("x-forwarded-for"))  # a client may send its own header line too
    hops = [h.strip() for h in fwd.split(",") if h.strip()]
    if n <= 0 or len(hops) < n:
        return peer
    try:
        return str(ipaddress.ip_address(hops[-n]))
    except ValueError:
        return peer


# ------------------------------------------------------------------ pages + data

@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.get("/api/health")
def health() -> dict[str, Any]:
    try:
        m = dash.meta(get_snapshot())
        return {"ok": True, "latest_measured_at": m["latest_measured_at"], **dash.snapshot_age(m)}
    except FileNotFoundError:
        return JSONResponse({"ok": False, "error": "snapshot missing"}, status_code=503)
    except duckdb.Error:
        return JSONResponse({"ok": False, "error": "snapshot unreadable"}, status_code=503)


@app.get("/api/config")
def config() -> dict[str, Any]:
    server_key = settings.server_provider is not None
    return {
        "providers": [{"id": k, **v} for k, v in PROVIDERS.items()],
        "server_key_provider": settings.server_provider if server_key else None,
        "server_model": settings.server_model if server_key else None,
        "server_remaining_today": server_quota.remaining() if server_key else 0,
        "limits": {"requests": settings.rate_limit_requests, "window_s": settings.rate_limit_window_s},
    }


@app.get("/api/provinces")
def provinces() -> list[dict[str, Any]]:
    try:
        return dash.provinces(get_snapshot())
    except (FileNotFoundError, duckdb.Error) as e:
        raise HTTPException(503, "Snapshot not available yet") from e


@app.get("/api/dashboard")
def dashboard(province: str | None = Query(default=None, max_length=60)) -> dict[str, Any]:
    try:
        return dash.dashboard(get_snapshot(), province)
    except (FileNotFoundError, duckdb.Error) as e:
        raise HTTPException(503, "Snapshot not available yet") from e


# ------------------------------------------------------------------ chat

class Turn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: str = Field(pattern="^(user|assistant)$")
    content: str = Field(max_length=4000)


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=500)
    provider: str = "anthropic"
    model: str | None = Field(default=None, max_length=80)
    history: list[Turn] = Field(default_factory=list, max_length=8)


def _sse(event: dict[str, Any]) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"


@app.post("/api/chat")
def chat(req: ChatRequest, request: Request, x_llm_key: str | None = Header(default=None)) -> StreamingResponse:
    api_key = (x_llm_key or "").strip() or None
    model = req.model
    if api_key is None:
        # The server's own key: only for the configured provider and model, within the free quota.
        if settings.server_provider != req.provider:
            raise HTTPException(400, "กรุณาใส่ API key ของคุณในหน้าตั้งค่า (bring your own key)")
        if not server_ip_limiter.allow(client_ip(request)):
            raise HTTPException(429, "ใช้คำถามทดลองครบโควตาต่อชั่วโมงแล้ว ใส่ API key ของคุณเองในหน้าตั้งค่าเพื่อถามต่อ")
        if not server_quota.take():
            raise HTTPException(429, "คำถามทดลองของวันนี้หมดแล้ว ใส่ API key ของคุณเอง (Gemini ขอได้ฟรี) ในหน้าตั้งค่าเพื่อถามต่อ")
        model = settings.server_model
    if req.provider not in PROVIDERS:
        raise HTTPException(400, "Unknown provider")

    on_server_key = api_key is None
    try:
        provider = make_provider(req.provider, api_key=api_key, model=model)
    except LLMError as e:
        if on_server_key:
            server_quota.refund()
        raise HTTPException(400, e.user_message) from e

    history = [t.model_dump() for t in req.history]

    def stream() -> Iterator[str]:
        answered = False
        try:
            for event in run_agent(req.question, provider, get_snapshot(), get_index(), history, http=_http):
                answered = answered or event["type"] == "answer"
                yield _sse(event)
        except Exception:  # never leak internals (or the key) to the client
            yield _sse({"type": "error", "message": "Server error while answering.", "kind": "server"})
        finally:
            # A free-trial question only costs a unit once it is answered: a provider error (503,
            # rate limit) or a dropped stream gives it back.
            if on_server_key and not answered:
                server_quota.refund()
        yield _sse({"type": "done"})

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
