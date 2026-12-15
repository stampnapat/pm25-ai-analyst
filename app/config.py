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

    # Abuse protection for the public demo (per client IP)
    rate_limit_requests: int = int(os.environ.get("PM25_RATE_LIMIT", "20"))
    rate_limit_window_s: int = 600

    # Optional server-side key, used only when the visitor does not bring one
    # (local development and the eval runner). Never required for the live demo.
    server_provider: str | None = os.environ.get("PM25_SERVER_PROVIDER")
    server_model: str | None = os.environ.get("PM25_SERVER_MODEL")


settings = Settings()
