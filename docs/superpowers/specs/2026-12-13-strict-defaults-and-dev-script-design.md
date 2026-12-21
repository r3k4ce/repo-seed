# Strict Static Analysis Defaults & `scripts/dev.py`

## Intent & Why

Tighten RepoSeed's generated static analysis defaults so common AI-generated code smells (weak typing, swallowed exceptions, high complexity, loop waste, blanket linter suppressions) fail `uv run scripts/check.py` mechanically instead of relying on prose guidelines. In parallel, give every generated project a single cross-platform `uv run scripts/dev.py` entrypoint to run the app.

## Goals

1. Default Pyright `--type-mode` to `strict` across CLI, templates, docs, `new-project.ps1`, snapshots, and tests (keeping `off`, `basic`, `standard`, and `strict` overrides).
2. Tighten generated Ruff lint rules in both root `pyproject.toml` (`base`/`desktop`) and `backend/pyproject.toml` (`web`/`game`):
   - Keep `E`, `F`, `I`, `B`, `UP`, `SIM`, `C4`, `PT`, `RUF`.
   - Add `BLE`, `S110`, `S112`, `C90` (`max-complexity = 10` under `[tool.ruff.lint.mccabe]`), `PLR0912`, `PLR0913`, `PLR0915`, `PERF`, `RET`, `PIE`, `PGH003`, `PGH004`.
   - Add `[tool.ruff.lint.per-file-ignores]` with `"tests/**" = ["PLR0913"]` only (no weakening on `src/`).
3. Tighten generated frontend configs (`web` and `game`):
   - `frontend/tsconfig.app.json`: add `"noUncheckedIndexedAccess": true` and `"noImplicitReturns": true`.
   - `frontend/eslint.config.js`: add `"complexity": ["error", 10]`, `"no-empty": ["error", { "allowEmptyCatch": false }]`, `"@typescript-eslint/no-explicit-any": "error"`, and `"@typescript-eslint/ban-ts-comment": ["error", { "ts-ignore": true, "ts-nocheck": true, "ts-expect-error": "allow-with-description" }]`.
4. Ensure every starter template (`base`, `desktop`, `web`, `game`) passes `uv run scripts/check.py` cleanly with zero suppressions (`# noqa`, `# type: ignore`, `@ts-expect-error`, `any`).
5. Add `scripts/dev.py` to all four profiles (and a minimal `src/<pkg>/__main__.py` to `base`).
6. Keep byte-for-byte `desktop` parity with `new-project.ps1` so `tests/test_compare_powershell.py` stays green in CI.

## Non-goals

- No full `PLR` or `PLR2004` (magic numbers).
- No changes to pinned dependency versions in `src/reposeed/versions.env`.
- No deletion or weakening of `new-project.ps1` parity tests.

## Approaches Considered for `scripts/dev.py`

- **Approach A (chosen):** Two template-rendered scripts (`scripts/base/dev.py` for `base`/`desktop`, `scripts/web/dev.py` for `web`/`game`) using `__PACKAGE_NAME__` / `__BACKEND_PACKAGE_NAME__` string literals, with direct inherited terminal stdio. Simple, transparent, Python 3.10+ compatible, preserves Vite/uvicorn colors, and passes RepoSeed's own Ruff + Pyright checks directly.
- **Approach B (rejected):** Threaded `[backend]`/`[frontend]` log prefixing — strips TTY colors and adds threading/shutdown complexity.
- **Approach C (rejected):** Runtime package discovery without placeholders — fragile and adds Python 3.10 TOML parsing boilerplate.

## Detailed Changes

- **CLI & Docs:** Default `--type-mode` to `strict` in `src/reposeed/cli.py` and update `README.md` (demo, examples, option docs, profile trees).
- **Python templates:**
  - Add `src/reposeed/templates/base/__main__.py` (`main()` prints `project_name()` and returns `0`).
  - Omit `"src/*/__main__.py"` from `[tool.coverage.run]` in `base/pyproject.append.toml` (matching `desktop`, allowing `base` and `desktop` to share one `pyproject.append.toml`).
  - Apply the new Ruff config to root and backend `pyproject.append.toml` templates (and align RepoSeed's own `pyproject.toml` Ruff rules on `templates/scripts/`).
  - Fix any strict-Pyright or new-Ruff findings in starter Python templates without suppressions.
- **Frontend templates (`web` & `game`):**
  - Update `tsconfig.app.json` and `eslint.config.js` as specified.
  - Fix any TS/ESLint findings in starter frontend templates without suppressions.
- **`scripts/dev.py`:**
  - `scripts/base/dev.py` (`base`, `desktop`): PEP 723 header, `shutil.which("uv")`, strips `VIRTUAL_ENV`, runs `uv run python -m __PACKAGE_NAME__` forwarding `sys.argv[1:]`, exits cleanly on `KeyboardInterrupt`.
  - `scripts/web/dev.py` (`web`, `game`): PEP 723 header, resolves both `uv` and `npm` upfront before spawning, strips `VIRTUAL_ENV`, launches `uv run uvicorn __BACKEND_PACKAGE_NAME__.main:app --reload` (in `backend/`) and `npm run dev` (in `frontend/`) with inherited stdio, polls both, and terminates/kills both cleanly on `Ctrl-C`, `SIGTERM`, or if either exits first.
  - List `uv run scripts/dev.py` in generated `README.md` templates (keeping existing commands intact).
- **Parity & Tests:**
  - Mirror default `strict`, Ruff rules, `base/__main__.py`, `scripts/dev.py`, and `README.md` updates in `new-project.ps1`.
  - Extend `tests/test_script_templates.py` with contract tests for both `dev.py` templates (normal run, arg forwarding, missing tool without orphan process, child failure terminates sibling, `KeyboardInterrupt` cleanup).
  - Update unit tests, regenerate `tests/snapshots/`, and run full checks + `REPOSEED_E2E_GAME=1 uv run pytest -m e2e` across all 4 profiles (plus running `uv run scripts/dev.py` smoke check on `base`).
