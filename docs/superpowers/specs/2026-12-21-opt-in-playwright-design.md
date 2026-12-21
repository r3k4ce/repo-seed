# Configurable Playwright E2E Support for `web` and `game`

## Intent
Allow users to toggle Playwright E2E testing when scaffolding either split-layout profile (`web` or `game`), both in the interactive wizard (matching how GitHub Actions can be toggled) and via CLI flags. When Playwright is enabled, `scripts/check.py`, `scripts/fix.py`, `pre-push`, and CI run `npm run test:e2e`.

## Defaults & CLI
- `Options.playwright: bool | None = None` (appended to preserve positional constructor calls).
- Mutually exclusive CLI flags: `--playwright` (`True`) and `--no-playwright` (`False`). Default `None` resolves to `profile.playwright`:
  - `web`: default `False` (opt-in)
  - `game`: default `True` (opt-out)
  - `base` / `desktop`: rejected with `SetupError` if `--playwright` or `--no-playwright` is passed.
- Passing either flag disables the interactive wizard (via `_should_prompt`).

## Wizard
- For profiles with `needs_node` (`web`, `game`), prompt `Add Playwright E2E tests?` after GitHub Actions, defaulting to the profile default (`[y/N]` for `web`, `[Y/n]` for `game`), and include `Playwright E2E: yes/no` in the confirmation summary.
- Do not prompt or display Playwright for `base` or `desktop`.

## Metadata & Drift Checks
- Persist `"playwright"` in `.reposeed.json` under `options` only when explicitly set (`bool`); omit when `None`.
- On load, a missing `"playwright"` key defaults to `None` (resolved to `profile.playwright`), keeping existing v1 `.reposeed.json` files compatible.
- `FileSpec.when` gains `"playwright"`, honored by `create.py`, `metadata.py`, and `check.py`.
- `profile_versions` includes `NPM_PLAYWRIGHT_TEST` only when Playwright is enabled.

## Approaches Considered
1. **Single `playwright` option with conditional template slots (chosen):** Uses `Options.playwright: bool | None`, `FileSpec.when="playwright"`, shared `game/playwright.config.ts`, a new `web/web-smoke.spec.ts`, and small placeholder slots in `package.json`, `vite.config.ts`, `eslint.config.js`, `gitignore.append`, `README.md`, and `ci.yml`. Reuses `scripts/game/{check,fix}.py` when `web` enables Playwright so `templates/scripts/` remains valid standalone Python with no placeholders.
2. **Duplicate template variants:** Separate full files per Playwright state; easier to read individually but duplicates ~5–6 files per profile.
3. **Separate profiles (`web-e2e`, `game-no-e2e`):** Clutters `--profile` and diverges from the existing `no_github_actions` pattern.

## Template Fixes Included When Playwright Is Enabled
- `web/vite.config.ts`: add `include: ["src/**/*.{test,spec}.{ts,tsx}"]` so Vitest ignores `tests/*.spec.ts`.
- `web/eslint.config.js` and `game/eslint.config.js`: ignore `playwright-report` / `test-results` and allow `globals.node` on `playwright.config.ts` and `tests/**/*.ts` (disabling React rules on those files in `web`).
- `web/gitignore.append`: ignore `playwright-report/` and `test-results/`.
- `web/web-smoke.spec.ts`: smoke test intercepting `/api/health` and asserting the heading and `role="status"` text.
- Note: `game --no-playwright` has no unit tests, so its frontend checks cover `lint`, `typecheck`, and `build`.
