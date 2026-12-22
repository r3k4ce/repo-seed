# AGENTS.md

Operational guide for AI coding agents working in this repository.

## Commands

- Fast loop while editing: `uv run scripts/check.py --fast --quiet`
- Full check before finishing: `uv run scripts/check.py`
- Auto-fix formatting/lint then check: `uv run scripts/fix.py`
- Run the desktop app: `uv run scripts/dev.py` (or `uv run python -m demo_app`)

## Directory Map

- `src/demo_app/ui/` — PySide6 windows and widgets
- `src/demo_app/models/` — domain data models
- `src/demo_app/services/` — application logic and I/O
- `src/demo_app/config.py` — typed settings loaded via `python-dotenv`
- `tests/` — pytest suite (relaxed Pyright fixture rules; `src/` and `scripts/` stay strict)
- `scripts/` — standalone verification and dev runners
- `CHANGELOG.md` — GitHub-compatible changelog (`Keep a Changelog`)

## Versioning & Changelog

- Record notable changes under `## [Unreleased]` in `CHANGELOG.md` at a reasonable cadence (completed features, fixes, or milestones — not trivial edits).
- Use the `0.0.0` version format and `v<version>` GitHub release tags; bump `pyproject.toml` when cutting a release section.

## Dependencies & Generated Metadata

- Add dependencies with `uv add <pkg>` or `uv add --dev <pkg>`.
- Never hand-edit `uv.lock` or `.reposeed.json`.

## Guardrails

- Never add `any`, `cast(Any, ...)`, `as unknown as`, bare `# type: ignore`, bare `# noqa`, `@ts-expect-error`, or `eslint-disable` to silence checks.
- Never skip, delete, or weaken tests just to get green.
- Add env vars to `src/demo_app/config.py` and document names in `.env.example` instead of scattering `os.getenv()` calls.
- Never commit `.env` or real secrets (`detect-secrets` runs on pre-commit).
