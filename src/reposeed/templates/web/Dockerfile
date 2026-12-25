FROM node:__PIN_DOCKER_NODE__-slim AS frontend-builder

WORKDIR /app/frontend

COPY frontend/package.json frontend/package-lock.json frontend/.npmrc ./
RUN npm ci

COPY frontend/ ./
RUN npm run build:bundle

FROM python:__DOCKER_PYTHON_TAG__-slim AS backend-builder

COPY --from=ghcr.io/astral-sh/uv:__PIN_DOCKER_UV__ /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

COPY backend/pyproject.toml backend/uv.lock backend/.python-version ./
RUN uv sync --locked --no-install-project --no-dev

COPY backend/README.md ./
COPY backend/src ./src
RUN uv sync --locked --no-dev --no-editable

FROM python:__DOCKER_PYTHON_TAG__-slim AS runtime

RUN useradd --create-home --shell /bin/sh app

WORKDIR /app

COPY --from=backend-builder --chown=app:app /app/.venv /app/.venv
COPY --from=frontend-builder --chown=app:app /app/frontend/dist /app/static

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    STATIC_DIR=/app/static

USER app

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3)"]

CMD ["uvicorn", "__BACKEND_PACKAGE_NAME__.main:app", "--host", "0.0.0.0", "--port", "8000"]
