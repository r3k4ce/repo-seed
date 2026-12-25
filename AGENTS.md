# AGENTS.md

Operational guide for AI coding agents working in `repo-seed`.

## Commands

- Fast loop while editing: `uv run scripts/check.py --fast --quiet`
- Full check before finishing: `uv run scripts/check.py`
- Auto-fix formatting/lint then check: `uv run scripts/fix.py`
- Regenerate snapshots: `uv run pytest --update-snapshots tests/test_snapshots.py`
- Full E2E (all profiles): `REPOSEED_E2E_GAME=1 uv run pytest -m e2e`

## Directory Map

- `src/reposeed/` — scaffolder CLI, profiles, metadata, drift check, and templates
- `src/reposeed/versions.env` — single source of truth for exact pinned versions
- `tests/` — pytest suite (`tests/snapshots/` stores generated profile output)
- `scripts/` — standalone verification runners
- `CHANGELOG.md` — GitHub-compatible changelog (`Keep a Changelog`)

## Versioning & Changelog

- Record notable changes under `## [Unreleased]` in `CHANGELOG.md` at a reasonable cadence (completed features, fixes, or milestones — not trivial edits).
- Use the `0.0.0` version format and `v<version>` GitHub release tags; bump `pyproject.toml` and `src/reposeed/__init__.py` together when cutting a release.

## Dependencies & Template Invariants

- Add dev tools with `uv add --dev <pkg>==<exact-version>`, matching `src/reposeed/versions.env` and `tests/test_package.py`.
- Never hand-edit `uv.lock`; regenerate snapshots only via `--update-snapshots` and review the diff.
- Keep `src/reposeed/templates/scripts/` standalone Python 3.10+ with shared runner logic in `src/reposeed/templates/scripts/_runner.py` (injected via `__SCRIPT_RUNNER__` into `{base,web,game}/{check,fix}.py`) and no other placeholders except `dev.py` package names.

## Guardrails

- Never add `any`, `cast(Any, ...)`, `as unknown as`, bare `# type: ignore`, bare `# noqa`, `@ts-expect-error`, or `eslint-disable` to silence checks.
- Never skip, delete, or weaken tests just to get green.
- Never commit `.env` or real secrets (`detect-secrets` runs on pre-commit).
