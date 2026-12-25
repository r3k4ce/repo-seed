# Changelog

All notable changes to RepoSeed are documented here.
See the README for the current project description and usage.

## [Unreleased]

### Added

- Opt-in Docker support (`--docker` / `--no-docker` and interactive wizard prompt) for `base`, `web`, and `game` profiles (rejected on `desktop`), generating single-image multi-stage `Dockerfile` + `.dockerignore`, pinned `DOCKER_UV`/`DOCKER_NODE` base images in `src/reposeed/versions.env`, conditional FastAPI static/SPA serving (`resolve_static_file` with `STATIC_DIR`, `include_in_schema=False`, and unit tests) for `web`/`game`, a `docker` build job in generated CI, a `## Docker` README section, and Linux-only GitHub Actions Docker container smoke tests (`REPOSEED_E2E_DOCKER=1`).
- GitHub-compatible `CHANGELOG.md` template (Keep a Changelog format) generated in every profile, defaulting to `0.0.0` (`## [Unreleased]` + `## [0.0.0]` and compare/release link hints).
- Interactive wizard prompt and `--version-format` CLI flag (`0.0.0` or `0.0`, default `0.0.0`) that sets `CHANGELOG.md` and `pyproject.toml` initial version while keeping `frontend/package.json` at valid 3-part SemVer (`0.0.0`).
- Concise (<60 lines) profile-specific `AGENTS.md` generated in `base`, `desktop`, `web`, and `game` with commands, directory map, anti-cheat guardrails, and `CHANGELOG.md` maintenance guidance; added root `AGENTS.md` for `repo-seed` itself.
- Typed config defaults: `src/<package>/config.py` (`Settings` dataclass + `python-dotenv`) for `base`/`desktop`, `backend/src/<pkg>/config.py` (`pydantic-settings==2.16.4`) and `frontend/src/env.ts` for `web`/`game`.
- Secret-scanning pre-commit hook via pinned `detect-secrets==1.5.0` (`detect-secrets-hook --no-verify`, excluding `uv.lock` and `package-lock.json`).
- FastAPI OpenAPI → TypeScript contract sync (`scripts/sync_api_types.py` using `openapi-typescript==7.13.0`), starter `frontend/src/api/schema.d.ts`, `check.py`/`fix.py` integration, and CI `contract` job for `web` and `game`.
- Dead-code detection via `vulture==2.16` (Python, `--min-confidence 80`) and `knip==6.57.0` (frontend TS/JS), plus `TID252` (Ruff) and `no-restricted-imports` (ESLint) boundary rules.
- `--fast` and `-q`/`--quiet` flags and in-process `src/` suppression checks (`cast(Any`, bare `# type: ignore`, bare `# noqa`, `as unknown as`, `eslint-disable`) in generated `scripts/{check,fix}.py`.
- `repo-seed` now dogfoods its own `base`-profile tooling (`scripts/{check,fix}.py`, `.pre-commit-config.yaml`, `.editorconfig`, Pyright covering `tests/` and `scripts/`, `vulture`, `detect-secrets`, and `pytest-cov`).

- `versions.env` (now `src/reposeed/versions.env`): a single manifest of
  exact, tested versions for every package RepoSeed installs, plus minimum
  `uv` and Node.js versions.
- Preflight checks: RepoSeed now stops early with a clear message when
  `uv` or Node.js is older than the minimum in `versions.env`.
- Generated frontends get `frontend/.npmrc` (`save-exact`, `engine-strict`)
  and an `engines.node` field.
- Repository CI (`.github/workflows/ci.yml`) runs Ruff, Pyright, the unit,
  snapshot, wheel and script-template tests, and the scaffold e2e tests on
  Linux and Windows, on pushes to `main` and `dev`, on pull requests and
  weekly, to catch upstream drift. It also runs the installed `reposeed`
  command on both OSes and the unit tests on Python 3.10, the oldest
  supported version, on Linux.
- `docs/versioning.md` describes the version policy and the bump procedure.
- `reposeed --version` prints `reposeed <version>`.
- Generated projects now include `scripts/dev.py` (`uv run scripts/dev.py`)
  to launch the app (or both backend and frontend dev servers for `web` and
  `game`), and `base` projects include a minimal `src/<package>/__main__.py`.

### Changed

- Default Pyright `--type-mode` changed from `standard` to `strict`
  (still overridable with `--type-mode off|basic|standard|strict`).
- Generated Ruff lint rules tightened (`BLE`, `S110`, `S112`, `C90` with
  `max-complexity = 10`, `PLR0912`, `PLR0913`, `PLR0915`, `PERF`, `RET`,
  `PIE`, `PGH003`, `PGH004`, with `PLR0913` ignored only on `tests/**`), and
  frontend `tsconfig.app.json` / `eslint.config.js` tightened
  (`noUncheckedIndexedAccess`, `noImplicitReturns`, `complexity`, `no-empty`,
  `no-explicit-any`, `ban-ts-comment`).

- **Breaking:** RepoSeed is a Python package, installed with
  `uv tool install git+https://github.com/r3k4ce/repo-seed` or
  `uv tool install --editable <checkout>`. `uv` is the only requirement.
  The legacy scaffolders `new-project.sh` and `new-project.ps1` and the
  installers `install.sh` and `install.ps1` are removed; delete
  `~/.local/bin/reposeed` and `~/.local/share/reposeed` from the old installer
  before installing.
- **Breaking:** PowerShell-style options (`-Name`, `-Profile`, `-NoGit`, ...)
  are gone; `reposeed` takes the same `--options` on every OS.
- The `desktop` profile works on Linux (and every other OS), not only from
  PowerShell.
- The Bash and PowerShell test scripts under `tests/` are replaced by pytest;
  the script-template contract and lint now run as part of `uv run pytest`,
  `uv run ruff` and `uv run pyright`.
- Generated projects now get `scripts/check.py` and `scripts/fix.py`, run
  with `uv run scripts/check.py`, instead of `check.sh`/`fix.sh` or
  `check.ps1`/`fix.ps1`. The scripts are the same on every OS, so a
  project works on Linux and Windows. The `web`/`game` pre-push hook runs
  `uv run scripts/check.py`. Existing projects are not changed.
- Python dependencies are added with exact `==` pins instead of "whatever is
  newest today".
- Frontend `package.json` files use exact versions instead of `^` ranges, and
  the `game` profile no longer uses `"latest"` for any package.
- The unit tests take their expected versions from `versions.env` instead of
  hard-coding them; the snapshots in `tests/snapshots/` record the pinned
  versions and are regenerated on a bump (see `docs/versioning.md`).
- The web/game bootstrap runs `npm install --no-audit --legacy-peer-deps`.
  npm 10's peer-set loader crashes (`Cannot read properties of null (reading
  'edgesOut')`) on the generated dependency tree; the flag avoids it. Because
  legacy mode skips peer auto-install, `@testing-library/dom` (a required peer
  of `@testing-library/react`) is now pinned explicitly in `versions.env`.
- The generated `web` and `game` READMEs use shell-neutral commands
  (`uv --directory backend ...`, `npm --prefix frontend ...`) instead of
  `pushd`/`popd`, so they work in PowerShell, Bash and every other shell.
- The `web` profile on Windows generates the same project as on Linux:
  pinned frontend dependencies, Tailwind CSS, Vitest coverage gates, and a
  required frontend typecheck (first done in `new-project.ps1`, now by the
  shared Python scaffolder). Generated web CI runs frontend test, typecheck,
  lint, and build (no Playwright).

### Fixed

- Generated `desktop` CI installs `libegl1` before syncing dependencies, so
  PySide6 imports no longer fail on `ubuntu-latest`.
- A project name that does not give a valid Python package (for example a
  folder called `2048`, or `--name class`) is refused before anything is
  written, instead of generating a project that fails its own checks. So is
  a name equal to a package RepoSeed installs (for example `--name pytest`).
- Running RepoSeed in a folder below another Python project no longer adds
  the new project to the parent's uv workspace and `uv.lock`: `uv init` now
  gets `--no-workspace`.
- Ctrl-C and operating-system errors (a deleted working folder, a failed file
  write) no longer print a Python traceback. Ctrl-C exits with status 130;
  both print the "project folder is incomplete" hint once files may exist.
- The generated `game` README has a blank line between the Playwright install
  command and the `.env.example` note, so Markdown no longer runs them together.

### Removed

- The finished planning notes for the PowerShell web-parity and
  `AGENTS.md`-removal work, and the README section about a hand-written `np`
  PowerShell alias, which the `reposeed` command replaces.
- Scaffolders no longer generate `AGENTS.md` in new projects, and the
  `templates/agents/` templates have been removed.
- Scaffolders no longer generate `docs/project-memory.yaml` (or a `docs/`
  folder) in new projects, and generated READMEs no longer have a Docs section.

## [v0.1.0] - 2026-06-30

### Added

- `new-project.ps1` scaffolder that turns an empty folder into a checked,
  agent-ready project (README.md:1-9, new-project.ps1:1-15).
- Four profiles, selected with `-Profile`:
  - `base` — uv-managed Python package with `src/` layout, tests, checks, CI.
  - `desktop` — `base` plus a PySide6 starter window under `src/<package>/ui/`.
  - `web` — FastAPI backend with a Vite + React + TypeScript frontend.
  - `game` — FastAPI backend with a Vite + TypeScript + Phaser frontend and a
    Playwright smoke test.
  (new-project.ps1:9, README.md:36-40)
- Generated tooling for every profile:
  - `uv` for Python packaging and dependency management.
  - Ruff for linting and formatting.
  - Pyright for static type checking (mode configurable via `-TypeMode`).
  - pytest with coverage (branch coverage, 80% fail-under).
  (new-project.ps1:931-940, README.md:46-49)
- PowerShell helper scripts: `scripts/check.ps1` and `scripts/fix.ps1` to run
  the full check/fix pipeline (new-project.ps1:1171-1214, README.md:50).
- GitHub Actions workflow at `.github/workflows/ci.yml` covering Ruff format,
  Ruff lint, Pyright, pytest, and (for `web` / `game`) frontend lint, build,
  unit tests, and Playwright e2e (new-project.ps1:820-898, 1269-1308).
- Pre-commit and pre-push hooks via `pre-commit` (new-project.ps1:1136-1167,
  README.md:52).
- `AGENTS.md` generated from a base template plus a profile-specific snippet
  (new-project.ps1:134-141, README.md:53).
- Project memory file at `docs/project-memory.yaml`, written as a YAML log
  entry with timestamp, summary, changed list, and verification step
  (new-project.ps1:1252-1265, README.md:54).
- Standard repo hygiene files: `.editorconfig`, `.gitattributes`, `.gitignore`,
  `.env.example` (new-project.ps1:1043-1134, 586-674 for web/game).
- Flags to opt out of side effects: `-NoGit`, `-NoInstallHooks`,
  `-NoGitHubActions` (new-project.ps1:12-14, README.md:142-144).

### Notes

- This is the first tracked release. No prior versions exist.
- Tags and GitHub releases are not part of this slice.
