# One image, two processes. Railway sets the start command per service:
#   web:    uvicorn bdr.web:app --host 0.0.0.0 --port $PORT
#   worker: python -m bdr.worker
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY . .
RUN uv sync --locked --no-dev
ENV PATH="/app/.venv/bin:$PATH"
CMD ["sh", "-c", "alembic upgrade head && uvicorn bdr.web:app --host 0.0.0.0 --port ${PORT:-8000}"]
