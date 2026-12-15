# Runs on any container host (Render sets PORT; default 7860).
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1 PORT=7860
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY app ./app
COPY knowledge ./knowledge
# Data is not baked in: on start (and every 30 min) the app downloads the snapshot that the
# GitHub refresh workflow publishes. Override PM25_SNAPSHOT_URL to point at your own release.
ENV PM25_SNAPSHOT_URL=https://github.com/stampnapat/pm25-ai-analyst/releases/download/snapshot-latest/snapshot.duckdb \
    PM25_BRIEF_URL=https://github.com/stampnapat/pm25-ai-analyst/releases/download/snapshot-latest/daily_brief.json
RUN mkdir -p data

RUN useradd -m -u 1000 appuser && chown -R appuser /app
USER appuser
EXPOSE 7860
CMD ["sh", "-c", "uv run --no-sync uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*'"]
