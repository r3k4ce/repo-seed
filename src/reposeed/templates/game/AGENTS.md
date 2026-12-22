# AGENTS.md

Operational guide for AI coding agents working in this repository.

## Commands

- Fast loop while editing: `uv run scripts/check.py --fast --quiet` (add `--backend` or `--frontend` to narrow scope)
- Full check before finishing: `uv run scripts/check.py`
- Auto-fix formatting/lint then check: `uv run scripts/fix.py`
- Regenerate API types after changing backend routes/models: `uv run scripts/sync_api_types.py`
- Run backend + frontend dev servers: `uv run scripts/dev.py`

## Directory Map

- `backend/src/__BACKEND_PACKAGE_NAME__/` — FastAPI app and routes
- `backend/src/__BACKEND_PACKAGE_NAME__/config.py` — typed `pydantic-settings` config
- `backend/tests/` — pytest suite (relaxed Pyright fixture rules; `src/` and `scripts/` stay strict)
- `frontend/src/game/` — Phaser scenes and game loop
- `frontend/src/env.ts` — typed Vite env helper (`VITE_*` vars)
- `frontend/tests/` — Playwright E2E smoke tests (when enabled)
- `scripts/` — standalone verification and dev runners
- `CHANGELOG.md` — GitHub-compatible changelog (`Keep a Changelog`)

## Versioning & Changelog

- Record notable changes under `## [Unreleased]` in `CHANGELOG.md` at a reasonable cadence (completed features, fixes, or milestones — not trivial edits).
- Use the `__INITIAL_VERSION__` version format and `v<version>` GitHub release tags; keep `frontend/package.json` valid 3-part SemVer when cutting a release.

## Dependencies & Generated Metadata

- Backend: `uv --directory backend add <pkg>` (or `--dev`).
- Frontend: `npm --prefix frontend install <pkg>` (or `--save-dev`).
- Never hand-edit `uv.lock`, `frontend/package-lock.json`, or `.reposeed.json`.

## Guardrails

- Never add `any`, `cast(Any, ...)`, `as unknown as`, bare `# type: ignore`, bare `# noqa`, `@ts-expect-error`, or `eslint-disable` to silence checks.
- Never skip, delete, or weaken tests just to get green.
- Add env vars to `backend/src/__BACKEND_PACKAGE_NAME__/config.py` or `frontend/src/env.ts` instead of scattering `os.getenv()` / `import.meta.env` calls.
- Never commit `.env` or real secrets (`detect-secrets` runs on pre-commit).
