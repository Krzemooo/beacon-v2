# syntax=docker/dockerfile:1
# One image: the FastAPI backend serving the built React panel.

# --- Stage 1: build the panel -------------------------------------------------
FROM node:22-alpine AS panel
WORKDIR /panel
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# --- Stage 2: the backend -----------------------------------------------------
FROM python:3.12-slim AS app
COPY --from=ghcr.io/astral-sh/uv:0.13.7 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PYTHONUNBUFFERED=1

WORKDIR /app
# Dependencies first, in their own layer: they change far less often than the
# code, so a code-only change rebuilds in seconds.
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY backend/ ./
RUN uv sync --frozen --no-dev --no-editable

COPY --from=panel /panel/dist /app/static
# The reporter files machines download through /install.sh.
COPY reporter/beacon_reporter.py reporter/beacon-hook.sh reporter/beacon_wake.py reporter/beacon_log.py reporter/beacon-log.sh reporter/beacon-omp.ts /app/reporter/
COPY docker/entrypoint.sh /usr/local/bin/beacon-entrypoint

RUN useradd --system --uid 10001 beacon
USER beacon

ENV PATH=/app/.venv/bin:$PATH \
    BEACON_STATIC_DIR=/app/static \
    BEACON_REPORTER_DIR=/app/reporter \
    BEACON_ALEMBIC_INI=/app/alembic.ini
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4).status == 200 else 1)"
ENTRYPOINT ["beacon-entrypoint"]
