# Opt-in Docker Support (`base`, `web`, `game`)

## Intent & Scope
Add an opt-in `--docker` / `--no-docker` flag and interactive wizard prompt that generates a production-ready, multi-stage `Dockerfile` and `.dockerignore` for `base`, `web`, and `game` projects so new repos are container-ready from commit one.

- **Goals:** Cloud-agnostic single-image packaging (`docker build` + `docker run`), non-root runtime user, locked prod-only installs, zero changes to non-Docker scaffolds, and automated verification in GitHub Actions on Linux.
- **Non-goals:** Databases, devcontainers / Docker-based hot reload (keep `uv run scripts/dev.py`), Compose orchestration, or cloud-specific deployment configs. Update `## Non-goals` in `README.md` to reflect opt-in container packaging while keeping infra/databases/orchestration as non-goals.

## Approaches Considered
1. **Single multi-stage `Dockerfile` + `.dockerignore` (chosen):** One container and one port per project (`web`/`game` FastAPI serves built `frontend/dist` when `STATIC_DIR` is set). Minimal template surface (2 new files per layout) and deploys cleanly to Cloud Run, Fly.io, Render, Railway, or a VPS.
2. **Two containers + `compose.yml` (Nginx + FastAPI):** Keeps `backend_main.py` API-only, but adds 5 files plus an extra `nginx` base image and does not map cleanly to single-container PaaS targets.
3. **Single `Dockerfile` + thin `compose.yml`:** Adds `docker compose up --build` convenience at the cost of maintaining an extra file alongside `Dockerfile`.

## CLI, Profiles & Wizard
- **Profile capability:** Add `supports_docker: bool` to `Profile` in `src/reposeed/profiles.py` (`True` for `base`, `web`, `game`; `False` for `desktop`).
- **Options & CLI:** Add `Options.docker: bool | None = None` in `src/reposeed/cli.py` with mutually exclusive `--docker` (`True`) / `--no-docker` (`False`). Default `None` resolves to `False`.
  - Passing `--docker` or `--no-docker` with `--profile desktop` raises `SetupError` before touching disk.
  - Passing either flag disables the interactive wizard (via `_should_prompt`).
  - Keep `docker` out of `config.json` / `REPOSEED_*` env vars to match `--playwright` and `--version-format` (and avoid global config conflicts when switching to `desktop`).
- **Wizard (`src/reposeed/prompt.py`):** For profiles with `supports_docker`, prompt `Add Docker support? [y/N]` after GitHub Actions (and after Playwright on `web`/`game`), and show `Docker:         yes/no` in the confirmation summary. Skip entirely for `desktop`.

## Metadata, Pins & Drift Checks
- **`.reposeed.json` (`src/reposeed/metadata.py`):** Persist `"docker": true/false` under `options` only when explicitly set (`bool`); omit when `None` so existing v1 files stay compatible.
- **Conditional files:** Extend `FileSpec.when` with `"docker"`, honored by `create.py`, `metadata.py`, `check.py`, and `update.py`.
- **Pinned base images (`src/reposeed/versions.env`):**
  - `DOCKER_UV=0.13.3` (`COPY --from=ghcr.io/astral-sh/uv:__PIN_DOCKER_UV__ /uv /uvx /bin/`)
  - `DOCKER_NODE=24` (`FROM node:__PIN_DOCKER_NODE__-slim AS frontend-builder` on `web`/`game`)
  - Python base image uses `python:__DOCKER_PYTHON_TAG__-slim` derived from `--python` (falling back to `3.12` if unparseable).
  - Because `profile_versions()` scans `__PIN_*__` tokens across active templates, `DOCKER_UV` / `DOCKER_NODE` are recorded in `.reposeed.json` only when Docker is enabled.

## Generated Templates
- **`base` (`Dockerfile` + `.dockerignore`):**
  - 2-stage build: `builder` (`python:<ver>-slim` + `uv`) runs `uv sync --locked --no-install-project --no-dev`, copies `README.md` (required by `uv_build`) and `src/`, then `uv sync --locked --no-dev --no-editable` (wheel install so `.venv` is self-contained without `/app/src`).
  - `runtime` (`python:<ver>-slim`): creates non-root user `app`, copies `/app/.venv`, runs `CMD ["python", "-m", "__PACKAGE_NAME__"]`.
- **`web` & `game` (`Dockerfile` + `.dockerignore`):**
  - 3-stage build:
    1. `frontend-builder` (`node:24-slim`): `npm ci` + `npm run build:bundle` -> `frontend/dist`.
    2. `backend-builder` (`python:<ver>-slim` + `uv`): `uv sync --locked --no-install-project --no-dev`, copies `backend/README.md` and `backend/src`, then `uv sync --locked --no-dev --no-editable`.
    3. `runtime` (`python:<ver>-slim`): non-root user `app`, copies `.venv` and `frontend/dist` -> `/app/static`, sets `STATIC_DIR=/app/static`, exposes `8000`, `HEALTHCHECK` using stdlib `python -c "import urllib.request; ..."` against `http://127.0.0.1:8000/api/health`, runs `uvicorn __BACKEND_PACKAGE_NAME__.main:app --host 0.0.0.0 --port 8000`.
- **Conditional static/SPA serving in `web` & `game` (only emitted when `--docker` is on):**
  - `backend/src/<pkg>/config.py`: adds `static_dir: str | None = None`.
  - `backend/src/<pkg>/main.py`: adds `resolve_static_file(static_root: Path, full_path: str) -> Path` (blocks path traversal via `is_relative_to`, rejects unknown `/api` and `/api/*` paths with 404, serves matching files or falls back to `index.html`) and registers `/{full_path:path}` with `include_in_schema=False` when `settings.static_dir` is set (keeping `scripts/sync_api_types.py` OpenAPI schema identical and dev mode untouched).
  - `backend/tests/test_health.py` / `test_game_api.py`: adds unit tests for `resolve_static_file` using `tmp_path` (no `httpx` dependency needed).
- **Generated CI & Docs (only emitted when `--docker` is on):**
  - `.github/workflows/ci.yml`: appends a `docker` job (`runs-on: ubuntu-latest`, runs `docker build .`).
  - Generated `README.md`: appends a short `## Docker` section with `docker build` and `docker run` commands.
- **Non-Docker snapshots:** All Docker template slots render to `""` when disabled, so existing default snapshots in `tests/snapshots/` remain unchanged.

## Verification Strategy
- **Local (no Docker required):** Unit tests for CLI flags, `desktop` rejection, wizard prompts/summary, metadata round-trip, `check`/`diff`/`update` drift handling, template rendering (`base`, `web`, `game`), `test_snapshots.py`, `test_wheel.py`, real `base`/`web` `--docker` scaffold `scripts/check.py` E2E checks, and full `uv run scripts/check.py`.
- **GitHub Actions (`ubuntu-latest` in `.github/workflows/ci.yml`):** Linux-only `Scaffold e2e (Docker)` step setting `REPOSEED_E2E_DOCKER=1` that scaffolds `base`, `web`, and `game` with `--docker`, runs `docker build`, and smoke-tests the running containers (`base` exits 0 with project name; `web`/`game` return 200 on `/api/health`, `/`, and a client SPA route, and 404 on `/api/does-not-exist`).
