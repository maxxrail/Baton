# syntax=docker/dockerfile:1
# Baton: one image for the API (which also serves the built web app) and the mock store.
#   docker build -t baton .
#   docker run -p 8000:8000 -e DATABASE_URL=... baton            # API + web app
#   docker run baton python -m scripts.serve mock-commerce         # Northwind mock store
# Three stages: build the web app with Node, install Python deps with uv, then copy only what
# runs into a slim image that runs as a non-root user.

# ---- 1. web app -------------------------------------------------------------------------------
FROM node:22-alpine AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

# ---- 2. Python dependencies ------------------------------------------------------------------
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS deps
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# Dependencies first (cached until uv.lock changes), then the project itself.
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --no-install-project
COPY src/ src/
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev

# ---- 3. runtime ------------------------------------------------------------------------------
FROM python:3.12-slim-bookworm AS runtime
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PATH="/app/.venv/bin:$PATH" \
    PORT=8000 TRUST_PROXY=true OTEL_TRACES_EXPORTER=none LOG_LEVEL=INFO
RUN useradd --create-home --uid 10001 baton
WORKDIR /app
COPY --from=deps /app/.venv .venv
COPY --from=deps /app/src src
COPY pyproject.toml alembic.ini ./
COPY migrations/ migrations/
COPY aops/ aops/
COPY prompts/ prompts/
COPY data/ data/
COPY evals/ evals/
COPY scripts/ scripts/
COPY --from=web /web/dist web/dist
# The mock store's SQLite file lives in /app/var (a volume in docker-compose).
RUN mkdir -p /app/var && chown -R baton:baton /app/var /app/evals
USER baton
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('PORT','8000'), timeout=4)"
CMD ["python", "-m", "scripts.serve", "api"]
