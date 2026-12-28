# Changelog

All notable changes to RepoSeed are documented here.
See the README for the current project description and usage.

## [Unreleased]

### Added

- **Interactive update review for `reposeed update`**: TTY runs now preview planned file changes, dependency syncs, and metadata refreshes before modifying disk, offering `[y]es`, `[n]o`, `[d]iff` (unified diffs + deletion notices), and `[s]elect` (per-file `[y]es`/`[n]o`/`[d]iff`/`[a]ll`/`[q]uit` review with partial-update metadata preservation), plus `-y`/`--yes` and `--no-input` bypass flags and a single final confirmation when combined with `--reconfigure`.
- **CI exit code and versioned JSON output for `reposeed check` and `reposeed diff`**: added `-e` / `--exit-code` to `reposeed diff` (exiting `1` on drift and `0` when clean while keeping default `reposeed diff` exiting `0`) and `--json` (`schema_version: 1`) to both `reposeed check` and `reposeed diff` with `pin_deltas`, `file_drifts` (including `change_kind` and, for `diff`, `diff`), and `excluded_files`.
- **Persistent exclude patterns**: Optional `exclude` list in `.reposeed.json` (omitted when empty) plus repeatable `--exclude PATTERN` flags on `reposeed`, `reposeed check`, `reposeed diff`, and `reposeed update`, and `--save-exclude` on `reposeed update` to persist CLI exclusions while refreshing metadata pins and version.
- **Ownership tiers (`managed` vs `starter`)**: `FileSpec.ownership` marks starter source files, starter tests, `README.md`, `CHANGELOG.md`, `AGENTS.md`, `frontend/package.json`, `frontend/index.html`, and `frontend/src/api/schema.d.ts` as `starter` across all four profiles (`base`, `desktop`, `web`, `game`). Default `reposeed check`, `reposeed diff`, and `reposeed update` skip `starter` files unless explicitly opted in with `--only` + `--force`.
- **Schema v2 `.reposeed.json` per-file baselines**: stores normalized LF SHA-256 hashes and zlib-compressed base64 baseline snapshots for all active managed write-mode files, while maintaining backward compatibility with `schema_version = 1` repositories.
- **Three-way merge and conflict modes for `reposeed update`**: preserves local-only edits when upstream did not change, performs a 3-way merge across `(baseline, actual, expected)` via `git merge-file -p` with a pure-Python `difflib.SequenceMatcher` fallback when both sides changed, and adds `--conflict {inline,rej,skip}` (default `inline`), `--force`, and `--dry-run` previews (`create`, `overwrite`, `merge`, `keep`, `conflict`).
- **Actionable append-mode diffs**: `reposeed diff` now renders a unified diff between recorded and expected append blocks (or the expected template block when no block delta exists) for modified `append`-mode files (`pyproject.toml`, `.gitignore`).
- **Strict `--only` filter validation**: `reposeed check`, `reposeed diff`, and `reposeed update` exit with status `2` when any `--only` pattern matches zero active files.
- **Python dependency pin sync**: `reposeed update` synchronizes changed `uv_adds` pins via `uv add` before refreshing `.reposeed.json` (keeping `.reposeed.json` unchanged if `uv add` fails or conflicts remain), with `--no-sync-deps` to opt out and keep recorded `uv_adds` pins unchanged.
- **Option overrides and interactive reconfiguration in `reposeed update`**: added `--python`, `--type-mode`, `--version-format`, `--github-actions`/`--no-github-actions`, `--playwright`/`--no-playwright`, and `--reconfigure`/`-i` flags to evolve mutable post-scaffold options, preview option/file deltas in `--dry-run`, safely delete unmodified deactivated conditional files (flagging locally edited ones as conflicts with symlink-safe containment), print dependency sync reminders when pins change, and persist updated options to `.reposeed.json`.
- **`reposeed link [PATH]` subcommand** to adopt existing repositories by auto-detecting profile and options (using only the Python 3.10 standard library), supporting explicit flag overrides, interactive TTY confirmation/editing, `--dry-run` preview, and `--force` overwrite protection when writing `.reposeed.json`.
- **`-i` / `--interactive` CLI flag** (mutually exclusive with `--defaults` and `--no-input`) to force all interactive wizard prompts on a TTY, failing with exit code `2` when used without a terminal.

### Changed

- **Interactive wizard with target path or partial flags**: passing a target directory (e.g. `reposeed my-app`) or partial CLI flags on a TTY now keeps the setup wizard active, skipping prompts for explicitly supplied flags unless `-i` / `--interactive` is set.
- **Early preflight and inline wizard validation**: folder and `uv` checks now run before the first interactive prompt; profile selection runs before project name and validates Node.js immediately (re-prompting on failure); project names are validated inline against the chosen profile with plain interactive guidance (setting `name_from_cwd=False` for custom names and showing `python-project` fallback in the summary); declining git initialization skips the pre-commit hooks prompt and summarizes `Pre-commit: skipped (git disabled)`.

## [0.2.0] - 2026-12-25

### Added

- **Python CLI package (`reposeed`)** installed via `uv tool install`, with unified `--options` across Linux and Windows, `--version`, and `src/reposeed/versions.env` as the single source of truth for exact dependency pins and minimum `uv`/`node` versions (with preflight checks).
- **Interactive TTY setup wizard** when running bare `reposeed` in a terminal, plus `--defaults` and `--no-input` bypass flags.
- **Layered user configuration and environment variables** (`config.json` via `--config PATH` or OS default path, `--no-config`, and `REPOSEED_*` env vars).
- **Drift inspection and guarded updates**: `.reposeed.json` metadata persistence plus `reposeed check`, `reposeed diff`, and `reposeed update` (`--only`, `--dry-run`, `--allow-dirty` git cleanliness guard).
- **Scaffold safety & UX**: `--dry-run` preview mode, `--skip-if-exists` mode, in-place manifest rollback with `--force` recovery, target-directory mode with empty-folder guard, and strict symlink/root-containment enforcement.
- **Parallel split-profile execution**: concurrent backend and frontend dependency installs during scaffolding (with cooperative sibling cancellation, process-tree stop, and error tails) and concurrent backend/frontend scopes in generated `scripts/check.py` and `scripts/fix.py`.
- **Opt-in Playwright E2E support** (`--playwright` / `--no-playwright` and wizard prompt) for `web` (default off) and `game` (default on).
- **Opt-in Docker support** (`--docker` / `--no-docker` and wizard prompt) for `base`, `web`, and `game` profiles (rejected on `desktop`), generating single-image multi-stage `Dockerfile` + `.dockerignore`, pinned `DOCKER_UV`/`DOCKER_NODE` base images in `src/reposeed/versions.env`, conditional FastAPI static/SPA serving (`resolve_static_file` with `STATIC_DIR`, `include_in_schema=False`, and unit tests) for `web`/`game`, a `docker` build job in generated CI, a `## Docker` README section, and Linux-only GitHub Actions Docker container smoke tests (`REPOSEED_E2E_DOCKER=1`).
- **Keep a Changelog & version format**: `CHANGELOG.md` template generated in every profile, plus `--version-format` (`0.0.0` or `0.0`, default `0.0.0`) and wizard prompt (keeping `frontend/package.json` at valid 3-part SemVer `0.0.0`).
- **Concise profile-specific `AGENTS.md`** (<60 lines) generated in `base`, `desktop`, `web`, and `game` with commands, directory map, guardrails, and `CHANGELOG.md` maintenance guidance; added root `AGENTS.md` for `repo-seed` itself.
- **Typed config defaults**: `src/<package>/config.py` (`Settings` dataclass + `python-dotenv`) for `base`/`desktop`, `backend/src/<pkg>/config.py` (`pydantic-settings==2.16.4`) and `frontend/src/env.ts` for `web`/`game`.
- **Security & static analysis**: secret-scanning pre-commit hook via `detect-secrets==1.5.0`, dead-code detection via `vulture==2.16` and `knip==6.57.0`, `TID252` (Ruff) and `no-restricted-imports` (ESLint) boundary rules, and FastAPI OpenAPI → TypeScript contract sync (`scripts/sync_api_types.py` using `openapi-typescript==7.13.0`) with CI `contract` job for `web` and `game`.
- **Cross-platform scripts**: standalone Python `scripts/dev.py`, `scripts/check.py`, and `scripts/fix.py` (with `--fast`, `-q`/`--quiet`, and in-process `src/` suppression checks) plus `src/<package>/__main__.py` for `base`.
- **Generated frontend quality & accessibility**: `frontend/.npmrc` (`save-exact`, `engine-strict`), `engines.node`, and accessible status live regions (`role="status"`, `aria-live="polite"`, `aria-atomic="true"`).
- **Dogfooding & CI**: `repo-seed` dogfoods its own `base`-profile tooling; `.github/workflows/ci.yml` runs Ruff, Pyright, suppression checks, Vulture, pytest (including Python 3.10 on Linux), wheel/snapshot tests, installed `reposeed`, and scaffold E2E tests (including Linux Docker smoke tests).
- **`docs/versioning.md`** documenting the version policy and bump procedure.

### Changed

- **Breaking:** Replaced `new-project.sh`, `new-project.ps1`, `install.sh`, and `install.ps1` with the Python `reposeed` package installed via `uv tool install`. PowerShell-style flags (`-Name`, `-Profile`, `-NoGit`, ...) are removed in favor of unified `--options`.
- **Default Pyright `--type-mode`** changed from `standard` to `strict` (overridable with `--type-mode off|basic|standard|strict`).
- **Tightened lint/type defaults**: generated Ruff adds `BLE`, `S110`, `S112`, `C90` (`max-complexity = 12` for `base`/`desktop`/`web`, `15` for `game`; `10` on `repo-seed` itself), `PLR0912`, `PLR0913` (ignored on `tests/**`), `PLR0915`, `PERF`, `RET`, `PIE`, `PGH003`, `PGH004`, `TID252`; frontend `tsconfig.app.json` and ESLint templates enforce `noUncheckedIndexedAccess`, `noImplicitReturns`, `complexity`, `no-empty`, `no-explicit-any`, `ban-ts-comment`, and zero warnings on `web` using `defineConfig`.
- **Reproducible exact pins**: Python dependencies install with `==`, npm dependencies use exact versions (no `^` ranges or `"latest"`), and web/game bootstrap uses `npm install --no-audit --legacy-peer-deps` with `@testing-library/dom` pinned explicitly.
- **Cross-platform `desktop`, `web`, and `game` parity**: `desktop` works on Linux and Windows; `web` generates identical pinned Tailwind/Vitest/typecheck setup on both OSes; generated `web`/`game` READMEs use shell-neutral `uv --directory backend` / `npm --prefix frontend` commands.
- **Decoupled Vite build and typecheck** (`build:bundle` vs `build`) and combined ESLint fix step in `scripts/fix.py`.
- **Pytest-based test suite** replacing Bash/PowerShell harnesses, reading expected versions from `src/reposeed/versions.env` with snapshots in `tests/snapshots/`.
- **Deduplicated profile templates** via shared context slots and shared runner partial (`scripts/_runner.py`).

### Fixed

- Generated `desktop` CI installs `libegl1` before syncing dependencies so PySide6 imports cleanly on `ubuntu-latest`.
- Invalid Python package names (e.g. `2048`, `class`) and names colliding with installed packages (e.g. `pytest`) are refused before writing files.
- `uv init` passes `--no-workspace` so scaffolding beneath another Python project does not attach to the parent workspace.
- Ctrl-C (exit 130) and OS errors no longer print Python tracebacks; `CommandError` outputs command error tails cleanly even on legacy encodings (`cp1252`).
- Separated the Playwright install command from the `.env.example` note in generated `game` README.

### Removed

- Legacy shell scaffolders and installers (`new-project.sh`, `new-project.ps1`, `install.sh`, `install.ps1`), Bash/PowerShell test harnesses, finished planning notes, and the `np` PowerShell alias section.
- `docs/project-memory.yaml` generation from new projects and the generated Docs section from READMEs.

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

[Unreleased]: https://github.com/r3k4ce/repo-seed/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/r3k4ce/repo-seed/compare/v0.1.0...v0.2.0
[v0.1.0]: https://github.com/r3k4ce/repo-seed/releases/tag/v0.1.0
