FROM python:__DOCKER_PYTHON_TAG__-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:__PIN_DOCKER_UV__ /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --locked --no-install-project --no-dev

COPY README.md ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

FROM python:__DOCKER_PYTHON_TAG__-slim AS runtime

RUN useradd --create-home --shell /bin/sh app

WORKDIR /app

COPY --from=builder --chown=app:app /app/.venv /app/.venv

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1

USER app

CMD ["python", "-m", "__PACKAGE_NAME__"]
