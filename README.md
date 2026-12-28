# RepoSeed

[![Release](https://img.shields.io/github/v/release/r3k4ce/repo-seed?style=flat-square)](https://github.com/r3k4ce/repo-seed/releases/latest)
[![Platform](https://img.shields.io/badge/Platform-Linux%20%7C%20Windows-lightgrey?style=flat-square)](#requirements)
[![Python](https://img.shields.io/badge/Python-3.10%2B-lightgrey?style=flat-square)](#requirements)
[![License: MIT](https://img.shields.io/badge/License-MIT-green?style=flat-square&logo=opensourceinitiative&logoColor=white)](LICENSE)
[![Type](https://img.shields.io/badge/Type-Scaffolder-lightgrey?style=flat-square&logo=gitignoredotio&logoColor=black)](#why)

> Seed a clean, checked, agent-ready repo from an empty folder.

RepoSeed is a small Python command-line tool that turns an empty folder
into a working project starter. It creates the folder layout, config files,
tests, and scripts, then sets up git, hooks, and a GitHub Actions workflow
so the first commit is already in a healthy state.

It is for developers who keep starting the same kinds of small projects —
Python packages, PySide6 desktop apps, FastAPI backends, and small game or
toy apps — and want a clean baseline with checks included every time.

## Why

Most project starts suffer from the same three problems:

- **Repetitive setup** — redoing the same folder layout, `pyproject.toml`,
  and tooling config for every new repo.
- **Inconsistent tooling** — different Python versions, linters, formatters,
  and type-checker settings from one project to the next.
- **Missing tests and CI** — adding tests and a CI workflow "later", which
  often means never.

RepoSeed fixes all three by making the boring part a single command.

## Status

Early but usable. I use this for my own project starts.

## Profiles

- **`base`** — uv-managed Python package with a `src/` layout, tests, checks, and CI.
- **`desktop`** — `base` profile plus a PySide6 starter window under `src/<package>/ui/`.
- **`web`** — FastAPI backend with a Vite + React + TypeScript frontend.
- **`game`** — FastAPI backend with a Vite + TypeScript + Phaser frontend and a Playwright smoke test.

See [Usage](#usage) for the full option list.

## What it creates

- **`uv`** for Python packaging and dependency management
- **Ruff** for linting and formatting
- **Pyright** for static type checking (defaults to `strict`; configurable via `--type-mode`)
- **pytest** with branch coverage
- **Dead-code and suppression checks** — `vulture` (Python), `knip` (frontend TS/JS), and in-process `src/` suppression checks (`--fast` and `-q`/`--quiet` modes in `scripts/check.py` and `scripts/fix.py`)
- **Secret scanning** on pre-commit via `detect-secrets`
- **Typed config defaults** — `src/<package>/config.py` (`python-dotenv`) for `base`/`desktop`, or `backend/src/<package>_backend/config.py` (`pydantic-settings`) and `frontend/src/env.ts` for `web`/`game`
- **API contract sync** — FastAPI OpenAPI → TypeScript type generation (`scripts/sync_api_types.py`) for `web` and `game`
- **Cross-platform runner and check/fix scripts** (`uv run scripts/dev.py`, `uv run scripts/check.py`, `uv run scripts/fix.py`) that work the same on Linux and Windows
- **Project docs and metadata** — concise `AGENTS.md`, Keep a Changelog `CHANGELOG.md`, and `.reposeed.json` (used by `reposeed check`, `reposeed diff`, and `reposeed update`)
- **Optional Docker packaging** — single-image multi-stage `Dockerfile` and `.dockerignore` (`--docker`) for `base`, `web`, and `game`
- **GitHub Actions** workflow at `.github/workflows/ci.yml`
- **Pre-commit and pre-push hooks** via `pre-commit`
- **Exact, tested dependency versions** from [`versions.env`](src/reposeed/versions.env), so every
  run produces the same project (see [Version policy](docs/versioning.md))

## Requirements

RepoSeed officially targets Linux and Windows. macOS is not an official target yet.

- **`uv`** — the only requirement to install and run RepoSeed, and required for
  every profile. Install from https://docs.astral.sh/uv/. RepoSeed needs
  Python 3.10+, which `uv` provides; it has no other dependencies.
- **Node.js with `npm`** — required only for the `web` and `game` profiles. Install from https://nodejs.org/.
- **`git`** — optional; used to initialize a repository and install hooks. RepoSeed warns and skips `git init` if it is missing; pass `--no-git` to skip explicitly.
- **Python for the generated project** — any version `uv` can install; default is `3.12` (override with `--python`).

Generated projects need no particular shell: their `scripts/check.py` and
`scripts/fix.py` run with `uv` on both platforms.

The minimum `uv` and Node.js versions live in [`versions.env`](src/reposeed/versions.env)
(`UV_MIN`, `NODE_MIN`). RepoSeed checks them before writing anything and
stops with a clear message if a tool is too old.

## Quick start

The shortest path from an empty folder to a checked, ready-to-commit project.
The commands are the same on Linux and Windows:

```bash
# 1. Install the reposeed command from GitHub
uv tool install git+https://github.com/r3k4ce/repo-seed

# 2. Scaffold a new project directory
reposeed my-app

# 3. Enter it and run the generated checks
cd my-app
uv run scripts/check.py
```

You can also create an empty folder yourself, `cd` into it, and run `reposeed` with no arguments.
In an interactive terminal, `reposeed` (including `reposeed my-app` with `my-app` pre-filled, or with partial flags) opens the setup wizard to walk you through choosing a profile, project name, Python version, Pyright mode, and optional toggles (press Enter to accept any shown default). Any flags you already supplied on the command line are skipped in the wizard unless you pass `-i` / `--interactive`. Pass `--defaults` or `--no-input` for non-interactive and scripted runs, which default to the `base` profile. See [Profiles](#profiles) for the available profiles and [Usage](#usage) for options.

## Demo

From an empty folder to a passing check run, in one terminal session. The
output of `uv` and `pre-commit` is shortened to `...`.

```console
$ mkdir -p ~/Code/demo-app
$ cd ~/Code/demo-app
$ reposeed --defaults
Creating Python project: demo-app (demo_app, Python 3.12, pyright strict, profile base)
Initialized project `demo-app`
Adding dev tooling...
...
Adding runtime dependencies...
...
Installing pre-commit and pre-push hooks...
...
pre-commit installed at .git/hooks/pre-commit
pre-commit installed at .git/hooks/pre-push

Done. Next: uv run scripts/check.py
```

The new project, without `.git/` and `.venv/`:

```text
.
|-- .github/
|   `-- workflows/
|       `-- ci.yml
|-- scripts/
|   |-- check.py
|   |-- dev.py
|   `-- fix.py
|-- src/demo_app/
|   |-- __init__.py
|   |-- __main__.py
|   `-- config.py
|-- tests/
|   `-- test_smoke.py
|-- .editorconfig
|-- .env.example
|-- .gitattributes
|-- .gitignore
|-- .pre-commit-config.yaml
|-- .python-version
|-- .reposeed.json
|-- AGENTS.md
|-- CHANGELOG.md
|-- README.md
|-- pyproject.toml
`-- uv.lock
```

```console
$ uv run scripts/check.py
> uv run ruff format --check .
7 files already formatted
> uv run ruff check .
All checks passed!
> uv run pyright
0 errors, 0 warnings, 0 informations
> check-suppressions src
> uv run pytest
...
============================== 2 passed in 0.04s ===============================
> uv run vulture
```

## Usage

### Install

Install the `reposeed` command with `uv`, either from GitHub or from a local
checkout of this repository:

```bash
uv tool install git+https://github.com/r3k4ce/repo-seed
# or, from a checkout; the command then follows the checked-out branch
uv tool install --editable /path/to/repo-seed
```

`uv` puts the command in its executable directory (`~/.local/bin` by default,
on Windows too). If `reposeed` is not found afterwards, put that directory on
your `PATH` and open a new terminal:

```bash
uv tool update-shell
```

To update, run `uv tool upgrade reposeed` (a GitHub install) or `git pull` in
the checkout (an editable install). To remove it, run `uv tool uninstall reposeed`.

**Upgrading from the old installer:** earlier versions were installed with
`install.sh` or `install.ps1`, which no longer exist. Before running
`uv tool install`, delete what they installed. On Linux, delete
`~/.local/bin/reposeed` (uv does not overwrite a command it did not install)
and `~/.local/share/reposeed`. On Windows, delete
`%LOCALAPPDATA%\Microsoft\WindowsApps\reposeed.ps1` and `%LOCALAPPDATA%\RepoSeed`.

### Run

Run `reposeed` with a target folder path, or with no path inside an empty folder:

```bash
reposeed my-app                       # interactive wizard with my-app pre-filled
reposeed                              # interactive setup wizard in the current directory
reposeed my-app --defaults            # non-interactive with default options
reposeed my-app --no-input            # non-interactive alias for --defaults
reposeed my-app --profile desktop     # skips the profile prompt, asks remaining options
reposeed my-app --profile web -i      # forces all prompts with web and my-app pre-filled
reposeed --name custom-name --profile web --defaults
reposeed my-game --profile game --python 3.13 --type-mode standard --defaults
reposeed my-web --profile web --playwright --docker --defaults
reposeed my-app --dry-run --defaults
reposeed my-app --no-git --no-install-hooks --no-github-actions --defaults
```

When run in an interactive terminal, `reposeed` prompts for any option not explicitly supplied on the command line (skipping prompts once all options for the chosen profile are provided). Pass `-i` / `--interactive` to force all prompts, or `--defaults` / `--no-input` to skip the wizard. Non-TTY and piped runs skip prompts automatically (and fail with exit code `2` if `-i` / `--interactive` is passed).

Arguments and options (the same on every OS):

* `target` (optional positional): target project directory. Defaults to the current directory.
* `--name`: project name. Defaults to the target directory name.
* `--python`: Python version for `uv init`. Defaults to `3.12`.
* `--type-mode`: Pyright type checking mode. Valid values are `off`, `basic`, `standard`, and `strict`. Defaults to `strict`.
* `--version-format`: initial version format for `CHANGELOG.md` and `pyproject.toml` (`0.0.0` or `0.0`). Defaults to `0.0.0`.
* `--profile`: scaffold profile: `base`, `desktop`, `web`, or `game`. Defaults to `base`.
* `--no-git` / `--git`: skip or enable git initialization.
* `--no-install-hooks` / `--install-hooks`: skip or enable pre-commit and pre-push hook installation.
* `--no-github-actions` / `--github-actions`: skip or enable GitHub Actions workflow generation.
* `--playwright` / `--no-playwright`: enable or skip Playwright E2E tests (`web` and `game` profiles; default off for `web`, on for `game`).
* `--docker` / `--no-docker`: include or skip a multi-stage `Dockerfile` and `.dockerignore` (`base`, `web`, and `game` profiles; default off, unsupported on `desktop`).
* `--config PATH`: load default options from a JSON config file instead of the user config file.
* `--no-config`: ignore the default user config file.
* `--keep-on-error`: keep partial files if scaffolding fails (by default, RepoSeed cleans up files it created on failure).
* `--force`: clean up leftover scaffold files from an incomplete run and overwrite existing project paths (mutually exclusive with `--skip-if-exists`).
* `--skip-if-exists`: scaffold into a non-empty directory without overwriting pre-existing files (mutually exclusive with `--force`).
* `--dry-run`: preview planned files and commands without modifying disk or running tools.
* `--defaults`: use default options without interactive prompts (mutually exclusive with `--no-input` and `-i`/`--interactive`).
* `--no-input`: disable interactive prompts and use default options (mutually exclusive with `--defaults` and `-i`/`--interactive`).
* `-i` / `--interactive`: force the interactive setup wizard for all options; requires a terminal (mutually exclusive with `--defaults` and `--no-input`).
* `--version`: print the RepoSeed version.

`reposeed --help` lists them. PowerShell-style options such as `-Profile` are
not accepted.

### Checking and updating generated projects

Generated projects record their scaffold profile, options, and applied version
pins in `.reposeed.json`:

```bash
reposeed check [PATH] [--only PATTERN] [--exclude PATTERN] [--json]
reposeed diff [PATH] [--only PATTERN] [--exclude PATTERN] [--json] [-e|--exit-code]
reposeed update [PATH] [--dry-run] [--only PATTERN] [--allow-dirty]
```

* `reposeed check`: inspect a generated project for pin and template drift (exits `0` if clean, `1` if drifted, `2` if `.reposeed.json` is missing or invalid). Pass `--json` to emit a versioned JSON report (`schema_version: 1`) on `stdout`.
* `reposeed diff`: show pin deltas and unified diffs without modifying files (exits `0` by default; pass `-e` / `--exit-code` to exit `1` when drift is detected and `0` when clean). Pass `--json` to emit the same versioned JSON report (`schema_version: 1`) with a `diff` string per drifted file.
* `reposeed update`: apply managed template and pin updates safely; refuses to modify a git repository with uncommitted changes unless `--allow-dirty` is passed.

### Configuration and environment variables

Repeat users can save preferred defaults in a JSON config file:

* **Linux:** `$XDG_CONFIG_HOME/reposeed/config.json` (fallback `~/.config/reposeed/config.json`)
* **Windows:** `%APPDATA%\reposeed\config.json`

Supported keys:

```json
{
  "profile": "desktop",
  "python": "3.13",
  "type_mode": "standard",
  "no_git": false,
  "no_install_hooks": false,
  "no_github_actions": false
}
```

Project-specific fields (`name`, `target`, `force`, `dry_run`, `keep_on_error`) are not allowed in config files.

Options can also be set via environment variables: `REPOSEED_PROFILE`, `REPOSEED_PYTHON`, `REPOSEED_TYPE_MODE`, `REPOSEED_NO_GIT`, `REPOSEED_NO_INSTALL_HOOKS`, and `REPOSEED_NO_GITHUB_ACTIONS` (booleans accept `1`/`0`, `true`/`false`, `yes`/`no`, `on`/`off`).

Values resolve in strict precedence order: **CLI flags > `REPOSEED_*` environment variables > config file (`--config PATH` or user config, unless `--no-config` is set) > built-in defaults**. When running `reposeed` in an interactive terminal, prompts are pre-filled with the resolved defaults (and explicitly passed CLI flags skip their prompts unless `-i` / `--interactive` is set).

## Profile structures

### `base`

```text
.
|-- src/<package>/
|   |-- __init__.py
|   |-- __main__.py
|   `-- config.py
|-- tests/
|-- scripts/
|   |-- check.py
|   |-- dev.py
|   `-- fix.py
|-- .reposeed.json
|-- AGENTS.md
|-- CHANGELOG.md
`-- pyproject.toml
```

Entrypoint: `uv run scripts/dev.py` (or `uv run python -m <package>`). Check with `uv run scripts/check.py`, the same command on every platform and profile.

### `desktop`

```text
.
|-- src/<package>/
|   |-- __init__.py
|   |-- __main__.py
|   |-- config.py
|   |-- ui/
|   |-- models/
|   `-- services/
|-- tests/
|-- scripts/
|-- .reposeed.json
|-- AGENTS.md
|-- CHANGELOG.md
`-- pyproject.toml
```

Entrypoint: `uv run scripts/dev.py` (or `uv run python -m <package>`). UI starts in `src/<package>/ui/`.

### `web`

```text
.
|-- backend/
|   |-- src/<package>_backend/
|   |   |-- __init__.py
|   |   |-- config.py
|   |   `-- main.py
|   |-- tests/
|   `-- pyproject.toml
|-- frontend/
|   |-- src/
|   |   |-- api/
|   |   `-- env.ts
|   |-- knip.json
|   |-- package.json
|   `-- vite.config.ts
|-- scripts/
|   |-- check.py
|   |-- dev.py
|   |-- fix.py
|   `-- sync_api_types.py
|-- .reposeed.json
|-- AGENTS.md
`-- CHANGELOG.md
```

Entrypoints: `uv run scripts/dev.py` starts both servers; FastAPI app in `backend/src/<package>_backend/main.py`; React app in `frontend/src/`.

### `game`

```text
.
|-- backend/
|   |-- src/<package>_backend/
|   |   |-- __init__.py
|   |   |-- config.py
|   |   `-- main.py
|   |-- tests/
|   `-- pyproject.toml
|-- frontend/
|   |-- src/
|   |   |-- api/
|   |   |-- game/
|   |   `-- env.ts
|   |-- tests/
|   |-- knip.json
|   |-- package.json
|   |-- playwright.config.ts
|   `-- vite.config.ts
|-- scripts/
|   |-- check.py
|   |-- dev.py
|   |-- fix.py
|   `-- sync_api_types.py
|-- .reposeed.json
|-- AGENTS.md
`-- CHANGELOG.md
```

Entrypoints: `uv run scripts/dev.py` starts both servers; FastAPI app in `backend/src/<package>_backend/main.py`; Phaser scene code in `frontend/src/game/`.

Passing `--docker` adds a multi-stage `Dockerfile` and `.dockerignore` at the root for `base`, `web`, and `game`.

## Keeping it reliable

The point of RepoSeed is that it works the same way every time you start a
project. Three things make that hold:

- **One version manifest.** Every package RepoSeed installs is pinned to
  an exact version in [`versions.env`](src/reposeed/versions.env), so a bump
  happens in one place.
- **Tests that scaffold real projects.** `tests/test_e2e.py` creates every
  profile with real `uv` and `npm` installs and runs the generated checks. A
  pinned set is only accepted after it passes.
- **Weekly CI.** [`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs the
  tests on Linux and Windows on pushes to `main` and `dev`, on pull requests and
  on a weekly schedule, so upstream drift is caught before it costs you a
  project start.

To upgrade the pinned versions, edit `src/reposeed/versions.env`, regenerate the
test snapshots, run the tests, and commit.
The full procedure is in [docs/versioning.md](docs/versioning.md).

Run the tests locally from a checkout:

```bash
uv run scripts/check.py                      # full local check (format, lint, typecheck, suppressions, pytest, vulture)
uv run pytest                                # unit, snapshot and wheel tests
REPOSEED_E2E_GAME=1 uv run pytest -m e2e     # real scaffolds of every profile
REPOSEED_E2E_DOCKER=1 uv run pytest -m e2e -k docker_container_smoke  # Docker build & smoke tests (Linux)
```

## Non-goals

RepoSeed seeds a clean baseline. It does not try to be a full app generator.

RepoSeed does not generate:

- authentication or user management
- databases or data-access layers
- multi-service container orchestration, devcontainers, or Docker-based dev servers (opt-in single-image `Dockerfile` + `.dockerignore` packaging is supported via `--docker`)
- cloud infrastructure or deployment configs
- dashboards, admin UIs, or analytics
- production-grade architecture (load balancers, queues, observability, etc.)

What you build on top of the scaffold is yours.
