"""Runtime settings, read once from the environment."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Settings:
    snapshot_path: Path = field(
        default_factory=lambda: Path(os.environ.get("PM25_SNAPSHOT", ROOT / "data" / "snapshot.duckdb"))
    )
    knowledge_dir: Path = ROOT / "knowledge"
    trace_dir: Path = field(default_factory=lambda: Path(os.environ.get("PM25_TRACE_DIR", ROOT / "data" / "traces")))

    # Agent limits
    max_steps: int = int(os.environ.get("PM25_MAX_STEPS", "6"))
    max_sql_retries: int = 2
    sql_row_limit: int = 200
    sql_timeout_s: float = 5.0
    sql_memory_limit: str = os.environ.get("PM25_SQL_MEMORY_LIMIT", "256MB")
    sql_threads: int = int(os.environ.get("PM25_SQL_THREADS", "2"))
    sql_cell_chars: int = 1024  # longer text cells are cut inside DuckDB
    tool_payload_bytes: int = 64 * 1024  # max JSON a run_sql result sends back to the model

    # Abuse protection for the public demo (per client IP)
    rate_limit_requests: int = int(os.environ.get("PM25_RATE_LIMIT", "20"))
    rate_limit_window_s: int = 600
    rate_limit_max_keys: int = 10_000
    max_body_bytes: int = 64 * 1024
    # Proxies in front of the app that append to X-Forwarded-For (Render: 1). 0 = ignore the header.
    trusted_proxies: int = int(os.environ.get("PM25_TRUSTED_PROXIES", "1"))

    # Optional server-side key, used only when the visitor does not bring one. On the live demo this is
    # a free-tier Gemini key (no billing), capped per day and per IP so one visitor cannot use it all.
    server_provider: str | None = os.environ.get("PM25_SERVER_PROVIDER")
    server_model: str | None = os.environ.get("PM25_SERVER_MODEL")
    server_daily_limit: int = int(os.environ.get("PM25_SERVER_DAILY_LIMIT", "150"))
    server_ip_limit: int = int(os.environ.get("PM25_SERVER_IP_LIMIT", "10"))  # per IP per hour


settings = Settings()
