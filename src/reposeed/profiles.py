"""What each scaffold profile generates, as data."""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Literal, Protocol

from reposeed.naming import parse_docker_python_tag

PIN_PACKAGES: dict[str, str] = {
    "PY_FASTAPI": "fastapi",
    "PY_UVICORN": "uvicorn",
    "PY_PYTHON_DOTENV": "python-dotenv",
    "PY_PYDANTIC_SETTINGS": "pydantic-settings",
    "PY_PYSIDE6": "PySide6",
    "PY_RUFF": "ruff",
    "PY_PYTEST": "pytest",
    "PY_PYTEST_COV": "pytest-cov",
    "PY_PYRIGHT": "pyright",
    "PY_PRE_COMMIT": "pre-commit",
    "PY_DETECT_SECRETS": "detect-secrets",  # pragma: allowlist secret
    "PY_VULTURE": "vulture",
}
"""Python package name for each ``versions.env`` key that ``uv add`` installs."""


@dataclass(frozen=True)
class FileSpec:
    """One generated file: ``template`` rendered to ``dest`` (which may hold placeholders)."""

    template: str
    dest: str
    mode: Literal["write", "append"] = "write"
    when: Literal["always", "github_actions", "playwright", "no_playwright", "docker"] = "always"
    ownership: Literal["managed", "starter"] = "managed"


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
    supports_docker: bool = True
    fresh_paths: tuple[str, ...] = ()
    template_context: tuple[tuple[str, str], ...] = ()


DEV_PINS = (
    "PY_RUFF",
    "PY_PYTEST",
    "PY_PYTEST_COV",
    "PY_PYRIGHT",
    "PY_PRE_COMMIT",
    "PY_DETECT_SECRETS",
    "PY_VULTURE",
)
RUNTIME_PINS = ("PY_PYTHON_DOTENV",)

SINGLE_HEADER = (
    "Creating Python project: __PROJECT_NAME__ (__PACKAGE_NAME__, Python __PYTHON_VERSION__, "
    "pyright __TYPE_MODE__, profile __PROFILE__)"
)

ENV_EXAMPLE = FileSpec("common/env.example", ".env.example")

SINGLE_SHARED_FILES = (
    FileSpec("common/init.py", "src/__PACKAGE_NAME__/__init__.py", ownership="starter"),
    FileSpec("base/config.py", "src/__PACKAGE_NAME__/config.py", ownership="starter"),
    FileSpec("base/test_smoke.py", "tests/test_smoke.py", ownership="starter"),
    FileSpec("base/pyproject.append.toml", "pyproject.toml", mode="append"),
    FileSpec("base/editorconfig", ".editorconfig"),
    FileSpec("base/gitattributes", ".gitattributes"),
    FileSpec("base/gitignore.append", ".gitignore", mode="append"),
    ENV_EXAMPLE,
    FileSpec("base/pre-commit-config.yaml", ".pre-commit-config.yaml"),
    FileSpec("scripts/base/check.py", "scripts/check.py"),
    FileSpec("scripts/base/fix.py", "scripts/fix.py"),
    FileSpec("scripts/base/dev.py", "scripts/dev.py"),
    FileSpec("base/ci.yml", ".github/workflows/ci.yml", when="github_actions"),
    FileSpec("common/CHANGELOG.md", "CHANGELOG.md", ownership="starter"),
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
        FileSpec("base/__main__.py", "src/__PACKAGE_NAME__/__main__.py", ownership="starter"),
        FileSpec("base/AGENTS.md", "AGENTS.md", ownership="starter"),
        FileSpec("base/README.md", "README.md", ownership="starter"),
        FileSpec("base/Dockerfile", "Dockerfile", when="docker"),
        FileSpec("base/dockerignore", ".dockerignore", when="docker"),
    ),
    npm_install=False,
    playwright=False,
    hooks="per_tool",
    needs_node=False,
    next_steps=("uv run scripts/check.py",),
    fresh_paths=("pyproject.toml",),
    template_context=(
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
        FileSpec(
            "desktop/empty_init.py", "src/__PACKAGE_NAME__/ui/__init__.py", ownership="starter"
        ),
        FileSpec(
            "desktop/empty_init.py", "src/__PACKAGE_NAME__/models/__init__.py", ownership="starter"
        ),
        FileSpec(
            "desktop/empty_init.py",
            "src/__PACKAGE_NAME__/services/__init__.py",
            ownership="starter",
        ),
        FileSpec(
            "desktop/main_window.py", "src/__PACKAGE_NAME__/ui/main_window.py", ownership="starter"
        ),
        FileSpec("desktop/__main__.py", "src/__PACKAGE_NAME__/__main__.py", ownership="starter"),
        FileSpec(
            "desktop/test_desktop_smoke.py", "tests/test_desktop_smoke.py", ownership="starter"
        ),
        FileSpec("desktop/AGENTS.md", "AGENTS.md", ownership="starter"),
        FileSpec("desktop/README.md", "README.md", ownership="starter"),
    ),
    template_context=(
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
    supports_docker=False,
)

SPLIT_FRESH_PATHS = ("backend", "frontend", "package.json", "pyproject.toml")

SPLIT_SHARED_FILES = (
    FileSpec(
        "common/init.py", "backend/src/__BACKEND_PACKAGE_NAME__/__init__.py", ownership="starter"
    ),
    FileSpec(
        "web/config.py", "backend/src/__BACKEND_PACKAGE_NAME__/config.py", ownership="starter"
    ),
    FileSpec("web/pyproject.append.toml", "backend/pyproject.toml", mode="append"),
    FileSpec("common/npmrc", "frontend/.npmrc"),
    FileSpec("common/tsconfig.json", "frontend/tsconfig.json"),
    FileSpec("web/tsconfig.app.json", "frontend/tsconfig.app.json"),
    FileSpec("common/tsconfig.node.json", "frontend/tsconfig.node.json"),
    FileSpec("common/vite-env.d.ts", "frontend/src/vite-env.d.ts"),
    FileSpec("common/env.ts", "frontend/src/env.ts", ownership="starter"),
    FileSpec("web/editorconfig", ".editorconfig"),
    FileSpec("web/gitattributes", ".gitattributes"),
    FileSpec("web/gitignore.append", ".gitignore", mode="append"),
    FileSpec("web/pre-commit-config.yaml", ".pre-commit-config.yaml"),
    FileSpec("scripts/web/dev.py", "scripts/dev.py"),
    FileSpec("scripts/web/sync_api_types.py", "scripts/sync_api_types.py"),
    FileSpec("web/README.md", "README.md", ownership="starter"),
    FileSpec("game/playwright.config.ts", "frontend/playwright.config.ts", when="playwright"),
    ENV_EXAMPLE,
    FileSpec("web/ci.yml", ".github/workflows/ci.yml", when="github_actions"),
    FileSpec("web/Dockerfile", "Dockerfile", when="docker"),
    FileSpec("web/dockerignore", ".dockerignore", when="docker"),
    FileSpec("common/CHANGELOG.md", "CHANGELOG.md", ownership="starter"),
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
            pins=(*RUNTIME_PINS, "PY_FASTAPI", "PY_UVICORN", "PY_PYDANTIC_SETTINGS"),
            message="Adding backend runtime dependencies...",
        ),
        UvAdd(dev=True, pins=DEV_PINS, message="Adding backend dev tooling..."),
    ),
    files=(
        *SPLIT_SHARED_FILES,
        FileSpec(
            "web/backend_main.py",
            "backend/src/__BACKEND_PACKAGE_NAME__/main.py",
            ownership="starter",
        ),
        FileSpec("web/test_health.py", "backend/tests/test_health.py", ownership="starter"),
        FileSpec("web/package.json", "frontend/package.json", ownership="starter"),
        FileSpec("web/knip.json", "frontend/knip.json"),
        FileSpec("web/index.html", "frontend/index.html", ownership="starter"),
        FileSpec("web/vite.config.ts", "frontend/vite.config.ts"),
        FileSpec("web/eslint.config.js", "frontend/eslint.config.js"),
        FileSpec("web/frontend_main.tsx", "frontend/src/main.tsx", ownership="starter"),
        FileSpec("web/api_schema.d.ts", "frontend/src/api/schema.d.ts", ownership="starter"),
        FileSpec("web/App.tsx", "frontend/src/App.tsx", ownership="starter"),
        FileSpec("web/App.test.tsx", "frontend/src/App.test.tsx", ownership="starter"),
        FileSpec("web/test_setup.ts", "frontend/src/test/setup.ts", ownership="starter"),
        FileSpec(
            "web/web-smoke.spec.ts",
            "frontend/tests/web-smoke.spec.ts",
            when="playwright",
            ownership="starter",
        ),
        FileSpec("web/style.css", "frontend/src/style.css", ownership="starter"),
        FileSpec("scripts/web/check.py", "scripts/check.py", when="no_playwright"),
        FileSpec("scripts/web/fix.py", "scripts/fix.py", when="no_playwright"),
        FileSpec("scripts/game/check.py", "scripts/check.py", when="playwright"),
        FileSpec("scripts/game/fix.py", "scripts/fix.py", when="playwright"),
        FileSpec("web/AGENTS.md", "AGENTS.md", ownership="starter"),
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
        ("MAX_COMPLEXITY", "12"),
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
        FileSpec(
            "game/backend_main.py",
            "backend/src/__BACKEND_PACKAGE_NAME__/main.py",
            ownership="starter",
        ),
        FileSpec("game/test_game_api.py", "backend/tests/test_game_api.py", ownership="starter"),
        FileSpec("game/package.json", "frontend/package.json", ownership="starter"),
        FileSpec("game/knip.json", "frontend/knip.json"),
        FileSpec("game/index.html", "frontend/index.html", ownership="starter"),
        FileSpec("game/vite.config.ts", "frontend/vite.config.ts"),
        FileSpec("game/eslint.config.js", "frontend/eslint.config.js"),
        FileSpec("game/frontend_main.ts", "frontend/src/main.ts", ownership="starter"),
        FileSpec("game/api_schema.d.ts", "frontend/src/api/schema.d.ts", ownership="starter"),
        FileSpec("game/scene.ts", "frontend/src/game/GameScene.ts", ownership="starter"),
        FileSpec(
            "game/game-smoke.spec.ts",
            "frontend/tests/game-smoke.spec.ts",
            when="playwright",
            ownership="starter",
        ),
        FileSpec("game/style.css", "frontend/src/style.css", ownership="starter"),
        FileSpec("scripts/game/check.py", "scripts/check.py"),
        FileSpec("scripts/game/fix.py", "scripts/fix.py"),
        FileSpec("game/AGENTS.md", "AGENTS.md", ownership="starter"),
    ),
    npm_install=True,
    playwright=True,
    hooks="pre_push",
    needs_node=True,
    next_steps=WEB.next_steps,
    fresh_paths=SPLIT_FRESH_PATHS,
    template_context=(
        ("TSCONFIG_JSX_OPTION", ""),
        ("MAX_COMPLEXITY", "15"),
    ),
)

PROFILES: dict[str, Profile] = {profile.name: profile for profile in (BASE, DESKTOP, WEB, GAME)}

_CI_INSTALL_PLAYWRIGHT = (
    "      - name: Cache Playwright browsers\n"
    "        id: playwright-cache\n"
    "        uses: actions/cache@v4\n"
    "        with:\n"
    "          path: ~/.cache/ms-playwright\n"
    "          key: playwright-${{ runner.os }}-${{ hashFiles('frontend/package-lock.json') }}\n"
    "\n"
    "      - name: Install Playwright Chromium\n"
    "        working-directory: frontend\n"
    "        run: |\n"
    "          if node -e \"process.exit(require('./package.json')"
    ".scripts['test:e2e'] ? 0 : 1)\"; then\n"
    '            if [ "${{ steps.playwright-cache.outputs.cache-hit }}" != "true" ]; then\n'
    "              npx playwright install --with-deps chromium\n"
    "            else\n"
    "              npx playwright install-deps chromium\n"
    "            fi\n"
    "          fi\n"
    "\n"
)


def uses_playwright(profile: Profile, playwright: bool | None) -> bool:
    """Return whether Playwright E2E support is enabled for ``profile``."""
    return profile.playwright if playwright is None else playwright


def uses_docker(profile: Profile, docker: bool | None) -> bool:
    """Return whether Docker support is enabled for ``profile``."""
    if not profile.supports_docker or docker is None:
        return False
    return docker


class FileFilterOptions(Protocol):
    """Minimal options interface needed to filter a profile's active files."""

    @property
    def no_github_actions(self) -> bool: ...

    @property
    def playwright(self) -> bool | None: ...

    @property
    def docker(self) -> bool | None: ...


def _include_file(
    spec: FileSpec,
    *,
    no_github_actions: bool,
    playwright: bool,
    docker: bool,
) -> bool:
    """Return whether ``spec`` should be generated for the resolved options."""
    if spec.when == "github_actions":
        return not no_github_actions
    if spec.when == "playwright":
        return playwright
    if spec.when == "no_playwright":
        return not playwright
    if spec.when == "docker":
        return docker
    return True


def active_files(profile: Profile, options: FileFilterOptions) -> tuple[FileSpec, ...]:
    """Return the ``FileSpec`` entries in ``profile`` active for ``options``."""
    playwright_enabled = uses_playwright(profile, options.playwright)
    docker_enabled = uses_docker(profile, options.docker)
    return tuple(
        spec
        for spec in profile.files
        if _include_file(
            spec,
            no_github_actions=options.no_github_actions,
            playwright=playwright_enabled,
            docker=docker_enabled,
        )
    )


def _ci_frontend_test_steps(profile: Profile, *, playwright: bool) -> str:
    if profile.name == "web":
        unit = (
            "      - name: Frontend test\n"
            "        working-directory: frontend\n"
            "        run: npm run test"
        )
        if not playwright:
            return unit
        return (
            f"{_CI_INSTALL_PLAYWRIGHT}"
            f"{unit}\n"
            "\n"
            "      - name: Frontend browser test\n"
            "        working-directory: frontend\n"
            "        run: npm run test:e2e"
        )
    unit = (
        "      - name: Frontend test\n"
        "        working-directory: frontend\n"
        "        run: npm run test --if-present"
    )
    if not playwright:
        return unit
    return (
        f"{_CI_INSTALL_PLAYWRIGHT}"
        f"{unit}\n"
        "\n"
        "      - name: Frontend browser test\n"
        "        working-directory: frontend\n"
        "        run: npm run test:e2e --if-present"
    )


def _eslint_playwright_overrides(profile: Profile) -> str:
    rules = ""
    if profile.name == "web":
        rules = (
            "\n    rules: {\n"
            '      "react-hooks/rules-of-hooks": "off",\n'
            '      "react-refresh/only-export-components": "off",\n'
            "    },"
        )
    return (
        '  { ignores: ["playwright-report", "test-results"] },\n'
        "  {\n"
        '    files: ["playwright.config.ts", "tests/**/*.ts"],\n'
        "    languageOptions: {\n"
        "      globals: { ...globals.browser, ...globals.node },\n"
        f"    }},{rules}\n"
        "  },\n"
    )


def playwright_context(
    profile: Profile, *, enabled: bool, versions: Mapping[str, str]
) -> dict[str, str]:
    """Return template placeholder values controlled by the Playwright toggle."""
    if not profile.needs_node:
        return {}
    if not enabled:
        return {
            "README_EXTRA_SETUP": "",
            "CI_FRONTEND_TEST_STEPS": _ci_frontend_test_steps(profile, playwright=False),
            "PACKAGE_PLAYWRIGHT_SCRIPT": "",
            "PACKAGE_PLAYWRIGHT_DEP": "",
            "VITEST_INCLUDE_UNIT": "",
            "ESLINT_PLAYWRIGHT_OVERRIDES": "",
            "GITIGNORE_PLAYWRIGHT": "",
        }
    pin = versions["NPM_PLAYWRIGHT_TEST"]
    return {
        "README_EXTRA_SETUP": "\n    npm --prefix frontend exec playwright install chromium",
        "CI_FRONTEND_TEST_STEPS": _ci_frontend_test_steps(profile, playwright=True),
        "PACKAGE_PLAYWRIGHT_SCRIPT": '\n    "test:e2e": "playwright test",',
        "PACKAGE_PLAYWRIGHT_DEP": f'\n    "@playwright/test": "{pin}",',
        "VITEST_INCLUDE_UNIT": '\n    include: ["src/**/*.{test,spec}.{ts,tsx}"],',
        "ESLINT_PLAYWRIGHT_OVERRIDES": _eslint_playwright_overrides(profile),
        "GITIGNORE_PLAYWRIGHT": "\nplaywright-report/\ntest-results/",
    }


_CI_DOCKER_JOB = (
    "\n\n"
    "  docker:\n"
    "    runs-on: ubuntu-latest\n"
    "\n"
    "    steps:\n"
    "      - uses: actions/checkout@v6\n"
    "\n"
    "      - name: Build Docker image\n"
    "        run: docker build ."
)

_BACKEND_STATIC_SERVING = (
    "\n\n\n"
    "def resolve_static_file(static_root: Path, full_path: str) -> Path:\n"
    '    """Resolve a static asset path safely, falling back to ``index.html``."""\n'
    '    if full_path == "api" or full_path.startswith("api/"):\n'
    '        raise HTTPException(status_code=404, detail="Not found")\n'
    "    root = static_root.resolve()\n"
    "    if full_path:\n"
    "        candidate = (root / full_path).resolve()\n"
    "        if candidate.is_relative_to(root) and candidate.is_file():\n"
    "            return candidate\n"
    '    index = root / "index.html"\n'
    "    if index.is_file():\n"
    "        return index\n"
    '    raise HTTPException(status_code=404, detail="Not found")\n'
    "\n"
    "\n"
    "if settings.static_dir:\n"
    "    _STATIC_ROOT = Path(settings.static_dir).resolve()\n"
    "\n"
    '    @app.get("/{full_path:path}", include_in_schema=False)\n'
    "    def serve_frontend(full_path: str) -> FileResponse:\n"
    "        return FileResponse(resolve_static_file(_STATIC_ROOT, full_path))"
)

_TEST_STATIC_IMPORTS = (
    "from pathlib import Path\n\nimport pytest\nfrom fastapi import HTTPException\n\n"
)

_TEST_STATIC_SERVING = (
    "\n\n\n"
    "def test_resolve_static_file_serves_assets_and_spa_fallback(tmp_path: Path) -> None:\n"
    '    static_root = tmp_path / "static"\n'
    '    assets = static_root / "assets"\n'
    "    assets.mkdir(parents=True)\n"
    '    index = static_root / "index.html"\n'
    '    index.write_text("<html></html>", encoding="utf-8")\n'
    '    bundle = assets / "app.js"\n'
    '    bundle.write_text("console.log(1);", encoding="utf-8")\n'
    '    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")\n'
    "\n"
    '    assert resolve_static_file(static_root, "") == index\n'
    '    assert resolve_static_file(static_root, "assets/app.js") == bundle\n'
    '    assert resolve_static_file(static_root, "some/client/route") == index\n'
    '    assert resolve_static_file(static_root, "../secret.txt") == index\n'
    "\n"
    "\n"
    "def test_resolve_static_file_rejects_unknown_api_and_missing_index(tmp_path: Path) -> None:\n"
    "    with pytest.raises(HTTPException) as api_root:\n"
    '        resolve_static_file(tmp_path, "api")\n'
    "    assert api_root.value.status_code == 404\n"
    "\n"
    "    with pytest.raises(HTTPException) as api_child:\n"
    '        resolve_static_file(tmp_path, "api/missing")\n'
    "    assert api_child.value.status_code == 404\n"
    "\n"
    "    with pytest.raises(HTTPException) as missing_index:\n"
    '        resolve_static_file(tmp_path, "")\n'
    "    assert missing_index.value.status_code == 404"
)


def docker_context(profile: Profile, *, enabled: bool, python: str, project: str) -> dict[str, str]:
    """Return template placeholder values controlled by the Docker toggle."""
    context: dict[str, str] = {
        "DOCKER_PYTHON_TAG": parse_docker_python_tag(python),
        "CI_DOCKER_JOB": _CI_DOCKER_JOB if enabled else "",
        "README_DOCKER": "",
    }
    if enabled:
        run_args = "-p 8000:8000 " if profile.needs_node else ""
        context["README_DOCKER"] = (
            f"\n\n## Docker\n\n    docker build -t {project} .\n"
            f"    docker run --rm {run_args}{project}"
        )
    if not profile.needs_node:
        return context
    if not enabled:
        context.update(
            {
                "CONFIG_STATIC_DIR": "",
                "BACKEND_STATIC_STDLIB_IMPORTS": "",
                "BACKEND_STATIC_FASTAPI_IMPORTS": "",
                "BACKEND_STATIC_RESPONSE_IMPORT": "",
                "BACKEND_STATIC_SERVING": "",
                "TEST_STATIC_IMPORTS": "",
                "TEST_STATIC_MAIN_IMPORT": "",
                "TEST_STATIC_SERVING": "",
            }
        )
        return context
    main_import = ", resolve_static_file" if profile.name == "web" else "\n    resolve_static_file,"
    context.update(
        {
            "CONFIG_STATIC_DIR": "\n    static_dir: str | None = None",
            "BACKEND_STATIC_STDLIB_IMPORTS": "from pathlib import Path\n\n",
            "BACKEND_STATIC_FASTAPI_IMPORTS": ", HTTPException",
            "BACKEND_STATIC_RESPONSE_IMPORT": "from fastapi.responses import FileResponse\n",
            "BACKEND_STATIC_SERVING": _BACKEND_STATIC_SERVING,
            "TEST_STATIC_IMPORTS": _TEST_STATIC_IMPORTS,
            "TEST_STATIC_MAIN_IMPORT": main_import,
            "TEST_STATIC_SERVING": _TEST_STATIC_SERVING,
        }
    )
    return context
