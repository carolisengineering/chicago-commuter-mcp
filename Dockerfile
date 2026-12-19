FROM python:3.13-slim

COPY --from=ghcr.io/astral-sh/uv:0.12.13 /uv /usr/local/bin/uv

# Logs reach Cloud Run right away, and uv installs into the project venv.
ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH" \
    SCHEDULE_PATH=/app/data/schedule.db

WORKDIR /app

# Dependencies first, so code changes don't reinstall them.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

COPY data/schedule.db ./data/schedule.db

RUN useradd --system --no-create-home app
USER app

# Cloud Run sets PORT; 8080 is the fallback for local runs.
CMD ["sh", "-c", "exec uvicorn commuter_mcp.app:create_app --factory --host 0.0.0.0 --port ${PORT:-8080}"]
