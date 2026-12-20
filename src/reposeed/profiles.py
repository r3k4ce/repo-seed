"""What each scaffold profile generates, as data."""

from dataclasses import dataclass, replace
from typing import Literal

PIN_PACKAGES: dict[str, str] = {
    "PY_FASTAPI": "fastapi",
    "PY_UVICORN": "uvicorn",
    "PY_PYTHON_DOTENV": "python-dotenv",
    "PY_PYSIDE6": "PySide6",
    "PY_RUFF": "ruff",
    "PY_PYTEST": "pytest",
    "PY_PYTEST_COV": "pytest-cov",
    "PY_PYRIGHT": "pyright",
    "PY_PRE_COMMIT": "pre-commit",
}
"""Python package name for each ``versions.env`` key that ``uv add`` installs."""


@dataclass(frozen=True)
class FileSpec:
    """One generated file: ``template`` rendered to ``dest`` (which may hold placeholders)."""

    template: str
    dest: str
    mode: Literal["write", "append"] = "write"
    when: Literal["always", "github_actions"] = "always"


@dataclass(frozen=True)
class UvAdd:
    """One ``uv add`` call; ``pins`` are ``versions.env`` keys, ``message`` is printed first."""

    dev: bool
    pins: tuple[str, ...]
    message: str = ""


@dataclass(frozen=True)
class Profile:
    """One scaffold profile.

    ``layout`` is ``single`` (a uv project at the root) or ``split`` (``backend/``
    and ``frontend/``). ``header`` is the first line printed and may hold placeholders.
    """

    name: str
    summary: str
    layout: Literal["single", "split"]
    header: str
    uv_adds: tuple[UvAdd, ...]
    files: tuple[FileSpec, ...]
    npm_install: bool
    playwright: bool
    hooks: Literal["per_tool", "pre_push"]
    needs_node: bool
    next_steps: tuple[str, ...]
    fresh_paths: tuple[str, ...] = ()
    template_context: tuple[tuple[str, str], ...] = ()


DEV_PINS = ("PY_RUFF", "PY_PYTEST", "PY_PYTEST_COV", "PY_PYRIGHT", "PY_PRE_COMMIT")
RUNTIME_PINS = ("PY_PYTHON_DOTENV",)

SINGLE_HEADER = (
    "Creating Python project: __PROJECT_NAME__ (__PACKAGE_NAME__, Python __PYTHON_VERSION__, "
    "pyright __TYPE_MODE__, profile __PROFILE__)"
)

ENV_EXAMPLE = FileSpec("common/env.example", ".env.example")

SINGLE_SHARED_FILES = (
    FileSpec("common/init.py", "src/__PACKAGE_NAME__/__init__.py"),
    FileSpec("base/test_smoke.py", "tests/test_smoke.py"),
    FileSpec("base/pyproject.append.toml", "pyproject.toml", mode="append"),
    FileSpec("base/editorconfig", ".editorconfig"),
    FileSpec("base/gitattributes", ".gitattributes"),
    FileSpec("base/gitignore.append", ".gitignore", mode="append"),
    ENV_EXAMPLE,
    FileSpec("base/pre-commit-config.yaml", ".pre-commit-config.yaml"),
    FileSpec("scripts/base/check.py", "scripts/check.py"),
    FileSpec("scripts/base/fix.py", "scripts/fix.py"),
    FileSpec("base/ci.yml", ".github/workflows/ci.yml", when="github_actions"),
)
"""Files shared by single-layout profiles (``base``, ``desktop``)."""

SINGLE_UV_ADDS = (
    UvAdd(dev=True, pins=DEV_PINS, message="Adding dev tooling..."),
    UvAdd(dev=False, pins=RUNTIME_PINS, message="Adding runtime dependencies..."),
)

BASE = Profile(
    name="base",
    summary="uv-managed Python package with a src/ layout, tests, checks, and CI.",
    layout="single",
    header=SINGLE_HEADER,
    uv_adds=SINGLE_UV_ADDS,
    files=(
        *SINGLE_SHARED_FILES,
        FileSpec("base/README.md", "README.md"),
    ),
    npm_install=False,
    playwright=False,
    hooks="per_tool",
    needs_node=False,
    next_steps=("uv run scripts/check.py",),
    fresh_paths=("pyproject.toml",),
    template_context=(
        ("COVERAGE_EXTRA_OMIT", ""),
        ("GITATTRIBUTES_EXTRA_LF", ""),
        ("CI_EXTRA_STEPS", ""),
    ),
)

# Ported from new-project.ps1, whose pyproject.toml also omits __main__.py from
# coverage and whose .gitattributes also pins *.ps1 to LF.
DESKTOP = replace(
    BASE,
    name="desktop",
    summary="base profile plus a PySide6 starter window under src/<package>/ui/.",
    uv_adds=(
        SINGLE_UV_ADDS[0],
        replace(SINGLE_UV_ADDS[1], pins=(*RUNTIME_PINS, "PY_PYSIDE6")),
    ),
    files=(
        *SINGLE_SHARED_FILES,
        FileSpec("desktop/empty_init.py", "src/__PACKAGE_NAME__/ui/__init__.py"),
        FileSpec("desktop/empty_init.py", "src/__PACKAGE_NAME__/models/__init__.py"),
        FileSpec("desktop/empty_init.py", "src/__PACKAGE_NAME__/services/__init__.py"),
        FileSpec("desktop/main_window.py", "src/__PACKAGE_NAME__/ui/main_window.py"),
        FileSpec("desktop/__main__.py", "src/__PACKAGE_NAME__/__main__.py"),
        FileSpec("desktop/test_desktop_smoke.py", "tests/test_desktop_smoke.py"),
        FileSpec("desktop/README.md", "README.md"),
    ),
    template_context=(
        ("COVERAGE_EXTRA_OMIT", ',\n    "src/*/__main__.py"'),
        ("GITATTRIBUTES_EXTRA_LF", "\n*.ps1 text eol=lf"),
        (
            "CI_EXTRA_STEPS",
            "\n\n"
            "      # PySide6 imports libEGL at load time, which ubuntu-latest does not ship.\n"
            "      - name: Install system libraries\n"
            "        run: sudo apt-get update && sudo apt-get install -y libegl1",
        ),
    ),
    next_steps=(
        "uv run scripts/check.py",
        "uv run python -m __PACKAGE_NAME__",
    ),
)

SPLIT_FRESH_PATHS = ("backend", "frontend", "package.json", "pyproject.toml")

SPLIT_SHARED_FILES = (
    FileSpec("common/init.py", "backend/src/__BACKEND_PACKAGE_NAME__/__init__.py"),
    FileSpec("web/pyproject.append.toml", "backend/pyproject.toml", mode="append"),
    FileSpec("common/npmrc", "frontend/.npmrc"),
    FileSpec("common/tsconfig.json", "frontend/tsconfig.json"),
    FileSpec("web/tsconfig.app.json", "frontend/tsconfig.app.json"),
    FileSpec("common/tsconfig.node.json", "frontend/tsconfig.node.json"),
    FileSpec("common/vite-env.d.ts", "frontend/src/vite-env.d.ts"),
    FileSpec("web/editorconfig", ".editorconfig"),
    FileSpec("web/gitattributes", ".gitattributes"),
    FileSpec("web/gitignore.append", ".gitignore", mode="append"),
    FileSpec("web/pre-commit-config.yaml", ".pre-commit-config.yaml"),
    FileSpec("web/README.md", "README.md"),
    ENV_EXAMPLE,
    FileSpec("web/ci.yml", ".github/workflows/ci.yml", when="github_actions"),
)

WEB = Profile(
    name="web",
    summary="FastAPI backend with a Vite + React + TypeScript frontend.",
    layout="split",
    header=(
        "Creating __PROFILE__ project: __PROJECT_NAME__ "
        "(FastAPI backend, React TypeScript frontend)"
    ),
    uv_adds=(
        UvAdd(
            dev=False,
            pins=(*RUNTIME_PINS, "PY_FASTAPI", "PY_UVICORN"),
            message="Adding backend runtime dependencies...",
        ),
        UvAdd(dev=True, pins=DEV_PINS, message="Adding backend dev tooling..."),
    ),
    files=(
        *SPLIT_SHARED_FILES,
        FileSpec("web/backend_main.py", "backend/src/__BACKEND_PACKAGE_NAME__/main.py"),
        FileSpec("web/test_health.py", "backend/tests/test_health.py"),
        FileSpec("web/package.json", "frontend/package.json"),
        FileSpec("web/index.html", "frontend/index.html"),
        FileSpec("web/vite.config.ts", "frontend/vite.config.ts"),
        FileSpec("web/eslint.config.js", "frontend/eslint.config.js"),
        FileSpec("web/frontend_main.tsx", "frontend/src/main.tsx"),
        FileSpec("web/App.tsx", "frontend/src/App.tsx"),
        FileSpec("web/App.test.tsx", "frontend/src/App.test.tsx"),
        FileSpec("web/test_setup.ts", "frontend/src/test/setup.ts"),
        FileSpec("web/style.css", "frontend/src/style.css"),
        FileSpec("scripts/web/check.py", "scripts/check.py"),
        FileSpec("scripts/web/fix.py", "scripts/fix.py"),
    ),
    npm_install=True,
    playwright=False,
    hooks="pre_push",
    needs_node=True,
    next_steps=(
        "uv run scripts/check.py",
        "uv --directory backend run uvicorn __BACKEND_PACKAGE_NAME__.main:app --reload",
        "npm --prefix frontend run dev",
    ),
    fresh_paths=SPLIT_FRESH_PATHS,
    template_context=(
        ("TSCONFIG_JSX_OPTION", '\n    "jsx": "react-jsx",'),
        ("README_EXTRA_SETUP", ""),
        (
            "CI_FRONTEND_TEST_STEPS",
            "      - name: Frontend test\n"
            "        working-directory: frontend\n"
            "        run: npm run test\n"
            "\n"
            "      - name: Frontend typecheck\n"
            "        working-directory: frontend\n"
            "        run: npm run typecheck",
        ),
    ),
)

GAME = Profile(
    name="game",
    summary=(
        "FastAPI backend with a Vite + TypeScript + Phaser frontend and a Playwright smoke test."
    ),
    layout="split",
    header=(
        "Creating __PROFILE__ project: __PROJECT_NAME__ (FastAPI backend, Phaser game frontend)"
    ),
    uv_adds=WEB.uv_adds,
    files=(
        *SPLIT_SHARED_FILES,
        FileSpec("game/backend_main.py", "backend/src/__BACKEND_PACKAGE_NAME__/main.py"),
        FileSpec("game/test_game_api.py", "backend/tests/test_game_api.py"),
        FileSpec("game/package.json", "frontend/package.json"),
        FileSpec("game/index.html", "frontend/index.html"),
        FileSpec("game/vite.config.ts", "frontend/vite.config.ts"),
        FileSpec("game/eslint.config.js", "frontend/eslint.config.js"),
        FileSpec("game/frontend_main.ts", "frontend/src/main.ts"),
        FileSpec("game/scene.ts", "frontend/src/game/GameScene.ts"),
        FileSpec("game/playwright.config.ts", "frontend/playwright.config.ts"),
        FileSpec("game/game-smoke.spec.ts", "frontend/tests/game-smoke.spec.ts"),
        FileSpec("game/style.css", "frontend/src/style.css"),
        FileSpec("scripts/game/check.py", "scripts/check.py"),
        FileSpec("scripts/game/fix.py", "scripts/fix.py"),
    ),
    npm_install=True,
    playwright=True,
    hooks="pre_push",
    needs_node=True,
    next_steps=WEB.next_steps,
    fresh_paths=SPLIT_FRESH_PATHS,
    template_context=(
        ("TSCONFIG_JSX_OPTION", ""),
        ("README_EXTRA_SETUP", "\n    npm --prefix frontend exec playwright install chromium"),
        (
            "CI_FRONTEND_TEST_STEPS",
            "      - name: Install Playwright Chromium\n"
            "        working-directory: frontend\n"
            "        run: |\n"
            "          if node -e \"process.exit(require('./package.json')"
            ".scripts['test:e2e'] ? 0 : 1)\"; then\n"
            "            npx playwright install --with-deps chromium\n"
            "          fi\n"
            "\n"
            "      - name: Frontend test\n"
            "        working-directory: frontend\n"
            "        run: npm run test --if-present\n"
            "\n"
            "      - name: Frontend browser test\n"
            "        working-directory: frontend\n"
            "        run: npm run test:e2e --if-present",
        ),
    ),
)

PROFILES: dict[str, Profile] = {profile.name: profile for profile in (BASE, DESKTOP, WEB, GAME)}
