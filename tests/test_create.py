import json
import os
import stat
import threading
import time
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest

import reposeed.create
import reposeed.rollback
from reposeed.cli import Options, main
from reposeed.create import SCRIPT_RUNNER_TEMPLATE, ScaffoldError, create
from reposeed.metadata import METADATA_FILE, encode_baseline, write_metadata
from reposeed.profiles import PIN_PACKAGES, PROFILES
from reposeed.render import TemplateError, UnsafePathError, normalize_lf, read_template, render
from reposeed.rollback import MARKER_NAME, RollbackTracker
from reposeed.tools import CommandError, SetupError
from reposeed.versions import VersionsError, bundled_versions
from tests.fakes import FakeRunner, tree

BASE = Options(
    name="demo-app",
    python="3.12",
    type_mode="strict",
    profile="base",
    no_git=False,
    no_install_hooks=False,
    no_github_actions=False,
)

VERSIONS = bundled_versions()


def pin(key: str) -> str:
    """The ``uv add`` argument for a ``versions.env`` key, such as ``ruff==0.16.9``."""
    return f"{PIN_PACKAGES[key]}=={VERSIONS[key]}"


DEV_PINS_ARGS = (
    f"{pin('PY_RUFF')} {pin('PY_PYTEST')} {pin('PY_PYTEST_COV')} "
    f"{pin('PY_PYRIGHT')} {pin('PY_PRE_COMMIT')} {pin('PY_DETECT_SECRETS')} "
    f"{pin('PY_VULTURE')}"
)
DEV_ADD = f"uv add --frozen --dev {DEV_PINS_ARGS} | ."
WEB_DEV_ADD = f"uv add --dev {DEV_PINS_ARGS} | backend"
RUNTIME_ADD = f"uv add {pin('PY_PYTHON_DOTENV')} | ."
WEB_RUNTIME_ADD = (
    f"uv add --frozen {pin('PY_PYTHON_DOTENV')} {pin('PY_FASTAPI')} "
    f"{pin('PY_UVICORN')} {pin('PY_PYDANTIC_SETTINGS')} | backend"
)
HOOKS_INSTALL = "uv run pre-commit install --hook-type pre-commit --hook-type pre-push | ."
NO_HOOKS = "Warning: No .git directory found. Skipping hook installation.\n"


def _project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    project.mkdir(parents=True)
    return project


def _create(options: Options, project: Path) -> FakeRunner:
    runner = FakeRunner(project)
    create(options, runner, project, project.parent / "home")
    return runner


def test_base_calls(tmp_path: Path) -> None:
    runner = _create(BASE, _project(tmp_path))
    assert runner.calls == [
        "uv --version | .",
        "uv init --package --no-workspace --name demo-app --python 3.12 | .",
        DEV_ADD,
        RUNTIME_ADD,
        HOOKS_INSTALL,
    ]


def test_base_stdout(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _create(BASE, _project(tmp_path))
    captured = capsys.readouterr()
    assert captured.out == (
        "Creating Python project: demo-app "
        "(demo_app, Python 3.12, pyright strict, profile base)\n"
        "Adding dev tooling...\n"
        "Adding runtime dependencies...\n"
        "Installing pre-commit and pre-push hooks...\n"
        "\n"
        "Done. Next: uv run scripts/check.py\n"
    )
    assert captured.err == ""


def test_base_no_git(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    project = _project(tmp_path)
    runner = _create(replace(BASE, no_git=True), project)
    assert runner.calls == [
        "uv --version | .",
        "uv init --package --no-workspace --name demo-app --python 3.12 --vcs none | .",
        DEV_ADD,
        RUNTIME_ADD,
    ]
    assert not (project / ".git").exists()
    captured = capsys.readouterr()
    assert captured.err == ""
    assert "Installing" not in captured.out
    assert captured.out.endswith("Done. Next: uv run scripts/check.py\n")


def test_base_no_install_hooks(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    runner = _create(replace(BASE, no_install_hooks=True), _project(tmp_path))
    assert not [call for call in runner.calls if "pre-commit install" in call]
    assert capsys.readouterr().err == ""


def test_base_files(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _create(replace(BASE, python="3.13", type_mode="standard"), project)
    files = sorted(
        path.relative_to(project).as_posix()
        for path in project.rglob("*")
        if path.is_file() and ".git" not in path.parts
    )
    assert files == [
        ".editorconfig",
        ".env.example",
        ".gitattributes",
        ".github/workflows/ci.yml",
        ".gitignore",
        ".pre-commit-config.yaml",
        ".python-version",
        ".reposeed.json",
        "AGENTS.md",
        "CHANGELOG.md",
        "README.md",
        "pyproject.toml",
        "scripts/check.py",
        "scripts/dev.py",
        "scripts/fix.py",
        "src/demo_app/__init__.py",
        "src/demo_app/__main__.py",
        "src/demo_app/config.py",
        "tests/test_smoke.py",
    ]
    pyproject = (project / "pyproject.toml").read_text(encoding="utf-8")
    assert pyproject.startswith('[project]\nname = "demo-app"\n')
    assert "dependencies = []\n" in pyproject
    assert 'build-backend = "uv_build"\n[tool.ruff]\n' in pyproject
    assert 'target-version = "py313"' in pyproject
    assert 'typeCheckingMode = "standard"' in pyproject
    assert 'pythonVersion = "3.13"' in pyproject
    gitignore = (project / ".gitignore").read_text(encoding="utf-8")
    assert gitignore.startswith("# Python-generated files\n")
    assert ".venv\n# Python\n__pycache__/\n" in gitignore
    assert gitignore.endswith("Thumbs.db\n")
    assert (project / "src/demo_app/__init__.py").read_text(encoding="utf-8") == (
        'def project_name() -> str:\n    return "demo-app"\n'
    )
    assert (
        (project / "tests/test_smoke.py")
        .read_text(encoding="utf-8")
        .startswith("from demo_app import project_name\n")
    )
    readme = (project / "README.md").read_text(encoding="utf-8")
    assert readme.startswith("# demo-app\n")
    assert "Source code lives in src/demo_app/." in readme
    assert (project / "scripts/check.py").read_text(encoding="utf-8") == render(
        read_template("scripts/base/check.py"),
        {"SCRIPT_RUNNER": normalize_lf(read_template(SCRIPT_RUNNER_TEMPLATE)).rstrip("\n")},
        source="scripts/base/check.py",
    )
    assert (project / "scripts/dev.py").read_text(encoding="utf-8") == read_template(
        "scripts/base/dev.py"
    ).replace("__PACKAGE_NAME__", "demo_app")
    assert "from demo_app import project_name\n" in (
        project / "src/demo_app/__main__.py"
    ).read_text(encoding="utf-8")


def test_base_default_type_mode_is_strict(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _create(BASE, project)
    pyproject = (project / "pyproject.toml").read_text(encoding="utf-8")
    assert 'typeCheckingMode = "strict"' in pyproject


def test_ruff_rules_are_tightened(tmp_path: Path) -> None:
    for profile, toml_rel in (
        ("base", "pyproject.toml"),
        ("desktop", "pyproject.toml"),
        ("web", "backend/pyproject.toml"),
        ("game", "backend/pyproject.toml"),
    ):
        project = _project(tmp_path / profile)
        _create(replace(BASE, profile=profile), project)
        pyproject = (project / toml_rel).read_text(encoding="utf-8")
        for rule in (
            '"BLE"',
            '"S110"',
            '"S112"',
            '"C90"',
            '"PLR0912"',
            '"PLR0913"',
            '"PLR0915"',
            '"PERF"',
            '"RET"',
            '"PIE"',
            '"PGH003"',
            '"PGH004"',
            '"TID252"',
        ):
            assert rule in pyproject, (profile, rule)
        assert '"PLR"' not in pyproject
        assert '"PLR2004"' not in pyproject
        expected_complexity = 15 if profile == "game" else 12
        assert f"[tool.ruff.lint.mccabe]\nmax-complexity = {expected_complexity}" in pyproject
        assert '[tool.ruff.lint.per-file-ignores]\n"tests/**" = ["PLR0913"]' in pyproject
        assert '[[tool.pyright.executionEnvironments]]\nroot = "tests"' in pyproject
        assert "reportUnknownParameterType = false" in pyproject
        assert "fail_under" not in pyproject
        assert "[tool.vulture]" in pyproject
        assert "min_confidence = 80" in pyproject


@pytest.mark.parametrize("profile", ["web", "game"])
def test_frontend_configs_are_tightened(tmp_path: Path, profile: str) -> None:
    project = _project(tmp_path)
    _create(replace(BASE, profile=profile), project)
    tsconfig = json.loads((project / "frontend/tsconfig.app.json").read_text(encoding="utf-8"))
    compiler = tsconfig["compilerOptions"]
    assert compiler["noUncheckedIndexedAccess"] is True
    assert compiler["noImplicitReturns"] is True

    eslint = (project / "frontend/eslint.config.js").read_text(encoding="utf-8")
    expected_complexity = 15 if profile == "game" else 12
    assert f'"complexity": ["error", {expected_complexity}]' in eslint
    assert '"no-empty": ["error", { "allowEmptyCatch": false }]' in eslint
    assert '"@typescript-eslint/no-explicit-any": "error"' in eslint
    assert '"@typescript-eslint/ban-ts-comment":' in eslint
    assert '"ts-ignore": true' in eslint
    assert '"ts-nocheck": true' in eslint
    assert '"ts-expect-error": "allow-with-description"' in eslint
    assert '"no-restricted-imports":' in eslint
    assert '"../../*"' in eslint
    package = json.loads((project / "frontend/package.json").read_text(encoding="utf-8"))
    assert package["scripts"]["knip"] == "knip"
    assert "knip" in package["devDependencies"]
    if profile == "web":
        vite_config = (project / "frontend/vite.config.ts").read_text(encoding="utf-8")
        assert "thresholds:" not in vite_config


def test_base_no_github_actions(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _create(replace(BASE, no_github_actions=True), project)
    assert not (project / ".github").exists()
    assert (project / "README.md").is_file()


def test_refuses_home(tmp_path: Path) -> None:
    runner = FakeRunner(tmp_path)
    with pytest.raises(SetupError) as info:
        create(BASE, runner, tmp_path, tmp_path)
    assert str(info.value) == (
        f"Refusing to scaffold directly in HOME: {tmp_path.resolve()}. "
        "Create and enter a project directory first."
    )
    assert runner.calls == []


def test_refuses_existing_pyproject(tmp_path: Path) -> None:
    project = _project(tmp_path)
    (project / "pyproject.toml").write_text("existing", encoding="utf-8")
    runner = FakeRunner(project)
    with pytest.raises(SetupError) as info:
        create(BASE, runner, project, tmp_path / "home")
    assert "Target directory is not empty (pyproject.toml)." in str(info.value)
    assert "reposeed my-app" in str(info.value)
    assert runner.calls == []
    assert (project / "pyproject.toml").read_text(encoding="utf-8") == "existing"


@pytest.mark.parametrize(
    ("name", "profile", "package", "project"),
    [
        ("123", "base", "123", "123"),
        ("2048 Game", "desktop", "2048_game", "2048-game"),
        ("2048", "web", "2048_backend", "2048"),
        ("class", "base", "class", "class"),
        ("import", "desktop", "import", "import"),
    ],
)
def test_refuses_invalid_package_name(
    tmp_path: Path, name: str, profile: str, package: str, project: str
) -> None:
    project_dir = _project(tmp_path)
    runner = FakeRunner(project_dir)
    with pytest.raises(SetupError) as info:
        create(replace(BASE, name=name, profile=profile), runner, project_dir, tmp_path / "home")
    assert str(info.value) == (
        f'"{package}" is not a valid Python package name (from project name "{project}"). '
        "Pass --name with a name that starts with a letter and is not a Python keyword."
    )
    assert runner.calls == []
    assert list(project_dir.iterdir()) == []


# "class_backend" is a valid package; the split layout's uv project is "<name>-backend",
# so it never clashes with a package RepoSeed installs; base does not install PySide6.
@pytest.mark.parametrize(
    ("name", "profile"),
    [("class", "web"), ("demo-2048", "base"), ("pytest", "game"), ("pyside6", "base")],
)
def test_accepts_valid_project_name(tmp_path: Path, name: str, profile: str) -> None:
    project = _project(tmp_path)
    _create(replace(BASE, name=name, profile=profile), project)
    assert (project / "README.md").is_file()


@pytest.mark.parametrize(
    ("name", "profile", "project"),
    [
        ("pytest", "base", "pytest"),
        ("Python_Dotenv", "base", "python-dotenv"),
        ("PySide6", "desktop", "pyside6"),
        ("pre-commit", "desktop", "pre-commit"),
    ],
)
def test_refuses_name_of_installed_package(
    tmp_path: Path, name: str, profile: str, project: str
) -> None:
    project_dir = _project(tmp_path)
    runner = FakeRunner(project_dir)
    with pytest.raises(SetupError) as info:
        create(replace(BASE, name=name, profile=profile), runner, project_dir, tmp_path / "home")
    assert str(info.value) == (
        f'The project name "{project}" is also the name of a package RepoSeed installs. '
        "Pass --name with a different name."
    )
    assert runner.calls == []


def test_refuses_explicit_name_without_alphanumerics(tmp_path: Path) -> None:
    project_dir = _project(tmp_path)
    runner = FakeRunner(project_dir)
    with pytest.raises(SetupError) as info:
        create(replace(BASE, name="!!!"), runner, project_dir, tmp_path / "home")
    assert str(info.value) == (
        '"!!!" contains no ASCII letters or digits. Pass --name with a valid project name.'
    )
    assert runner.calls == []
    assert list(project_dir.iterdir()) == []


def test_warns_when_cwd_name_falls_back_to_default(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project_dir = _project(tmp_path)
    _create(replace(BASE, name="!!!", name_from_cwd=True), project_dir)
    captured = capsys.readouterr()
    assert captured.err == (
        'Warning: Directory name "!!!" contains no ASCII letters or digits; '
        'using default project name "python-project".\n'
    )
    assert "Creating Python project: python-project (python_project," in captured.out


def test_warns_when_python_ruff_target_falls_back(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project_dir = _project(tmp_path)
    _create(replace(BASE, python="latest"), project_dir)
    captured = capsys.readouterr()
    assert captured.err == (
        'Warning: Could not parse a major.minor version from --python "latest"; '
        'using default Ruff target "py312".\n'
    )
    pyproject = (project_dir / "pyproject.toml").read_text(encoding="utf-8")
    assert 'target-version = "py312"' in pyproject


def test_missing_uv(tmp_path: Path) -> None:
    project = _project(tmp_path)
    runner = FakeRunner(project, missing=["uv"])
    with pytest.raises(SetupError, match="uv was not found on PATH"):
        create(BASE, runner, project, tmp_path / "home")
    assert runner.calls == []


WEB = replace(BASE, profile="web")
WEB_INIT = (
    "uv init --package --no-workspace --name demo-app-backend --python 3.12 --vcs none backend | ."
)
WEB_PRE_CALLS = [
    "uv --version | .",
    "node --version | .",
    WEB_INIT,
    "git init | .",
]
WEB_BACKEND_CALLS = [WEB_RUNTIME_ADD, WEB_DEV_ADD]
NPM_INSTALL = "npm install --no-audit --legacy-peer-deps | frontend"
WEB_HOOK_INSTALL = (
    "uv --project backend run pre-commit install --hook-type pre-commit --hook-type pre-push | ."
)


def _assert_split_calls(
    calls: Sequence[str],
    *,
    pre: Sequence[str],
    backend: Sequence[str],
    frontend: Sequence[str],
    post: Sequence[str] = (),
) -> None:
    assert list(calls[: len(pre)]) == list(pre)
    end = len(calls) - len(post) if post else len(calls)
    if post:
        assert list(calls[end:]) == list(post)
    middle = list(calls[len(pre) : end])
    assert [call for call in middle if call.endswith(" | backend")] == list(backend)
    assert [call for call in middle if call.endswith(" | frontend")] == list(frontend)
    assert len(middle) == len(backend) + len(frontend)


def test_web_calls(tmp_path: Path) -> None:
    _assert_split_calls(
        _create(WEB, _project(tmp_path)).calls,
        pre=WEB_PRE_CALLS,
        backend=WEB_BACKEND_CALLS,
        frontend=[NPM_INSTALL],
        post=[WEB_HOOK_INSTALL],
    )


def _assert_split_stdout(
    output: str,
    *,
    header: str,
    backend_banners: Sequence[str],
    frontend_banners: Sequence[str],
    footer: Sequence[str],
) -> None:
    lines = output.splitlines()
    assert lines[0] == header
    assert lines[-len(footer) :] == list(footer)
    middle = lines[1 : -len(footer)]
    assert [line for line in middle if line in backend_banners] == list(backend_banners)
    assert [line for line in middle if line in frontend_banners] == list(frontend_banners)
    assert len(middle) == len(backend_banners) + len(frontend_banners)


def test_web_stdout(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _create(WEB, _project(tmp_path))
    captured = capsys.readouterr()
    _assert_split_stdout(
        captured.out,
        header="Creating web project: demo-app (FastAPI backend, React TypeScript frontend)",
        backend_banners=[
            "Adding backend runtime dependencies...",
            "Adding backend dev tooling...",
        ],
        frontend_banners=["Installing frontend dependencies..."],
        footer=[
            "Installing pre-commit and pre-push hooks...",
            "",
            "Done. Next:",
            "  uv run scripts/check.py",
            "  uv --directory backend run uvicorn demo_app_backend.main:app --reload",
            "  npm --prefix frontend run dev",
        ],
    )
    assert captured.err == ""


def test_web_no_git(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    project = _project(tmp_path)
    runner = _create(replace(WEB, no_git=True), project)
    _assert_split_calls(
        runner.calls,
        pre=["uv --version | .", "node --version | .", WEB_INIT],
        backend=WEB_BACKEND_CALLS,
        frontend=[NPM_INSTALL],
    )
    assert not (project / ".git").exists()
    assert capsys.readouterr().err == ""


def test_web_missing_git(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    project = _project(tmp_path)
    runner = FakeRunner(project, missing=["git"])
    create(WEB, runner, project, tmp_path / "home")
    assert not [call for call in runner.calls if call.startswith("git")]
    assert capsys.readouterr().err == (
        "Warning: git was not found on PATH. Skipping git init.\n" + NO_HOOKS
    )


def test_web_missing_node(tmp_path: Path) -> None:
    project = _project(tmp_path)
    runner = FakeRunner(project, missing=["node"])
    with pytest.raises(SetupError, match="node was not found on PATH"):
        create(WEB, runner, project, tmp_path / "home")
    assert runner.calls == ["uv --version | ."]


def test_web_files(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _create(replace(WEB, python="3.13", type_mode="standard"), project)
    files = sorted(
        path.relative_to(project).as_posix()
        for path in project.rglob("*")
        if path.is_file() and ".git" not in path.parts
    )
    assert files == [
        ".editorconfig",
        ".env.example",
        ".gitattributes",
        ".github/workflows/ci.yml",
        ".gitignore",
        ".pre-commit-config.yaml",
        ".reposeed.json",
        "AGENTS.md",
        "CHANGELOG.md",
        "README.md",
        "backend/.python-version",
        "backend/README.md",
        "backend/pyproject.toml",
        "backend/src/demo_app_backend/__init__.py",
        "backend/src/demo_app_backend/config.py",
        "backend/src/demo_app_backend/main.py",
        "backend/tests/test_health.py",
        "frontend/.npmrc",
        "frontend/eslint.config.js",
        "frontend/index.html",
        "frontend/knip.json",
        "frontend/package.json",
        "frontend/src/App.test.tsx",
        "frontend/src/App.tsx",
        "frontend/src/api/schema.d.ts",
        "frontend/src/env.ts",
        "frontend/src/main.tsx",
        "frontend/src/style.css",
        "frontend/src/test/setup.ts",
        "frontend/src/vite-env.d.ts",
        "frontend/tsconfig.app.json",
        "frontend/tsconfig.json",
        "frontend/tsconfig.node.json",
        "frontend/vite.config.ts",
        "scripts/check.py",
        "scripts/dev.py",
        "scripts/fix.py",
        "scripts/sync_api_types.py",
    ]
    pyproject = (project / "backend/pyproject.toml").read_text(encoding="utf-8")
    assert pyproject.startswith('[project]\nname = "demo-app-backend"\n')
    assert 'build-backend = "uv_build"\n[tool.ruff]\n' in pyproject
    assert 'target-version = "py313"' in pyproject
    assert 'typeCheckingMode = "standard"' in pyproject
    assert 'pythonVersion = "3.13"' in pyproject
    assert 'include = ["src", "tests", "../scripts"]' in pyproject
    assert (project / ".gitignore").read_text(encoding="utf-8").startswith("# Python\n")
    assert (
        (project / "backend/tests/test_health.py")
        .read_text(encoding="utf-8")
        .startswith("from demo_app_backend.main import HealthResponse, health\n")
    )
    package = (project / "frontend/package.json").read_text(encoding="utf-8")
    assert '"name": "demo-app-frontend",' in package
    assert '"build": "tsc -b && vite build",' in package
    assert '"build:bundle": "vite build",' in package
    assert '"lint:fix": "eslint . --fix --max-warnings=0",' in package
    assert f'"node": ">={VERSIONS["NODE_MIN"]}"' in package
    assert f'"react": "{VERSIONS["NPM_REACT"]}",' in package
    assert '<script type="module" src="/src/main.tsx"></script>' in (
        project / "frontend/index.html"
    ).read_text(encoding="utf-8")
    app_tsx = (project / "frontend/src/App.tsx").read_text(encoding="utf-8")
    assert 'role="status"' in app_tsx
    assert 'aria-live="polite"' in app_tsx
    assert 'aria-atomic="true"' in app_tsx
    readme = (project / "README.md").read_text(encoding="utf-8")
    assert "Backend source lives in backend/src/demo_app_backend/." in readme
    assert "uv --directory backend run uvicorn demo_app_backend.main:app --reload" in readme
    assert "playwright" not in readme
    assert (project / "scripts/check.py").read_text(encoding="utf-8") == render(
        read_template("scripts/web/check.py"),
        {"SCRIPT_RUNNER": normalize_lf(read_template(SCRIPT_RUNNER_TEMPLATE)).rstrip("\n")},
        source="scripts/web/check.py",
    )
    assert (project / "scripts/dev.py").read_text(encoding="utf-8") == read_template(
        "scripts/web/dev.py"
    ).replace("__BACKEND_PACKAGE_NAME__", "demo_app_backend")


def test_web_default_type_mode_is_strict(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _create(WEB, project)
    pyproject = (project / "backend/pyproject.toml").read_text(encoding="utf-8")
    assert 'typeCheckingMode = "strict"' in pyproject


def test_playwright_installs_browser_after_npm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(PROFILES, "web", replace(PROFILES["web"], playwright=True))
    calls = _create(WEB, _project(tmp_path)).calls
    frontend_calls = [call for call in calls if call.endswith(" | frontend")]
    assert frontend_calls == [NPM_INSTALL, PLAYWRIGHT_INSTALL]


GAME = replace(BASE, profile="game")
PLAYWRIGHT_INSTALL = "npm exec playwright install chromium | frontend"


def test_game_calls(tmp_path: Path) -> None:
    _assert_split_calls(
        _create(GAME, _project(tmp_path)).calls,
        pre=WEB_PRE_CALLS,
        backend=WEB_BACKEND_CALLS,
        frontend=[NPM_INSTALL, PLAYWRIGHT_INSTALL],
        post=[WEB_HOOK_INSTALL],
    )


def test_game_stdout(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _create(GAME, _project(tmp_path))
    captured = capsys.readouterr()
    _assert_split_stdout(
        captured.out,
        header="Creating game project: demo-app (FastAPI backend, Phaser game frontend)",
        backend_banners=[
            "Adding backend runtime dependencies...",
            "Adding backend dev tooling...",
        ],
        frontend_banners=[
            "Installing frontend dependencies...",
            "Installing Playwright Chromium...",
        ],
        footer=[
            "Installing pre-commit and pre-push hooks...",
            "",
            "Done. Next:",
            "  uv run scripts/check.py",
            "  uv --directory backend run uvicorn demo_app_backend.main:app --reload",
            "  npm --prefix frontend run dev",
        ],
    )
    assert captured.err == ""


def test_game_no_git_still_installs_browser(tmp_path: Path) -> None:
    runner = _create(replace(GAME, no_git=True), _project(tmp_path))
    _assert_split_calls(
        runner.calls,
        pre=["uv --version | .", "node --version | .", WEB_INIT],
        backend=WEB_BACKEND_CALLS,
        frontend=[NPM_INSTALL, PLAYWRIGHT_INSTALL],
    )


def test_game_files(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _create(GAME, project)
    files = sorted(
        path.relative_to(project).as_posix()
        for path in project.rglob("*")
        if path.is_file() and ".git" not in path.parts
    )
    assert files == [
        ".editorconfig",
        ".env.example",
        ".gitattributes",
        ".github/workflows/ci.yml",
        ".gitignore",
        ".pre-commit-config.yaml",
        ".reposeed.json",
        "AGENTS.md",
        "CHANGELOG.md",
        "README.md",
        "backend/.python-version",
        "backend/README.md",
        "backend/pyproject.toml",
        "backend/src/demo_app_backend/__init__.py",
        "backend/src/demo_app_backend/config.py",
        "backend/src/demo_app_backend/main.py",
        "backend/tests/test_game_api.py",
        "frontend/.npmrc",
        "frontend/eslint.config.js",
        "frontend/index.html",
        "frontend/knip.json",
        "frontend/package.json",
        "frontend/playwright.config.ts",
        "frontend/src/api/schema.d.ts",
        "frontend/src/env.ts",
        "frontend/src/game/GameScene.ts",
        "frontend/src/main.ts",
        "frontend/src/style.css",
        "frontend/src/vite-env.d.ts",
        "frontend/tests/game-smoke.spec.ts",
        "frontend/tsconfig.app.json",
        "frontend/tsconfig.json",
        "frontend/tsconfig.node.json",
        "frontend/vite.config.ts",
        "scripts/check.py",
        "scripts/dev.py",
        "scripts/fix.py",
        "scripts/sync_api_types.py",
    ]
    package = (project / "frontend/package.json").read_text(encoding="utf-8")
    assert '"name": "demo-app-frontend",' in package
    assert '"lint:fix": "eslint . --fix",' in package
    assert '"phaser": "' in package
    assert '"@playwright/test": "' in package
    assert "__" not in package
    assert '<script type="module" src="/src/main.ts"></script>' in (
        project / "frontend/index.html"
    ).read_text(encoding="utf-8")
    assert (
        (project / "backend/tests/test_game_api.py")
        .read_text(encoding="utf-8")
        .startswith("from demo_app_backend.main import ")
    )
    readme = (project / "README.md").read_text(encoding="utf-8")
    assert "    npm --prefix frontend exec playwright install chromium\n" in readme
    assert "uv --directory backend run uvicorn demo_app_backend.main:app --reload" in readme
    ci = (project / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "Install Playwright Chromium" in ci
    assert "require('./package.json').scripts['test:e2e']" in ci
    assert "Frontend typecheck" in ci
    assert "uv run scripts/sync_api_types.py --check" in ci
    assert ci.index("npm run lint") < ci.index("npm run typecheck") < ci.index("npm run test:e2e")
    assert (project / "scripts/check.py").read_text(encoding="utf-8") == render(
        read_template("scripts/game/check.py"),
        {"SCRIPT_RUNNER": normalize_lf(read_template(SCRIPT_RUNNER_TEMPLATE)).rstrip("\n")},
        source="scripts/game/check.py",
    )


DESKTOP = replace(BASE, profile="desktop")
DESKTOP_RUNTIME_ADD = f"uv add {pin('PY_PYTHON_DOTENV')} {pin('PY_PYSIDE6')} | ."
DESKTOP_PATHS = [
    "src/demo_app/models/__init__.py",
    "src/demo_app/services/__init__.py",
    "src/demo_app/ui/__init__.py",
    "src/demo_app/ui/main_window.py",
    "tests/test_desktop_smoke.py",
]


def test_desktop_calls(tmp_path: Path) -> None:
    base = _create(BASE, _project(tmp_path / "base")).calls
    desktop = _create(DESKTOP, _project(tmp_path / "desktop")).calls
    runtime = base.index(RUNTIME_ADD)
    assert desktop == [*base[:runtime], DESKTOP_RUNTIME_ADD, *base[runtime + 1 :]]


def test_desktop_stdout(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _create(DESKTOP, _project(tmp_path))
    captured = capsys.readouterr()
    assert captured.out == (
        "Creating Python project: demo-app "
        "(demo_app, Python 3.12, pyright strict, profile desktop)\n"
        "Adding dev tooling...\n"
        "Adding runtime dependencies...\n"
        "Installing pre-commit and pre-push hooks...\n"
        "\n"
        "Done. Next:\n"
        "  uv run scripts/check.py\n"
        "  uv run python -m demo_app\n"
    )
    assert captured.err == ""


def _text_tree(project: Path) -> dict[str, str]:
    return {path: content.decode("utf-8") for path, content in tree(project).items()}


def test_desktop_files(tmp_path: Path) -> None:
    base_project = _project(tmp_path / "base")
    desktop_project = _project(tmp_path / "desktop")
    _create(BASE, base_project)
    _create(DESKTOP, desktop_project)
    base = _text_tree(base_project)
    desktop = _text_tree(desktop_project)

    assert sorted(desktop) == sorted([*base, *DESKTOP_PATHS])
    # desktop (ported from new-project.ps1) differs from base in these shared files.
    base_meta = json.loads(base[".reposeed.json"])
    expected_gitattributes = base[".gitattributes"].replace(
        "*.txt text eol=lf\n", "*.txt text eol=lf\n*.ps1 text eol=lf\n"
    )
    expected_ci = base[".github/workflows/ci.yml"].replace(
        "      - name: Sync dependencies\n",
        "      # PySide6 imports libEGL at load time, which ubuntu-latest does not ship.\n"
        "      - name: Install system libraries\n"
        "        run: sudo apt-get update && sudo apt-get install -y libegl1\n"
        "\n"
        "      - name: Sync dependencies\n",
    )
    desktop_meta = {
        **base_meta,
        "profile": "desktop",
        "versions": {**base_meta["versions"], "PY_PYSIDE6": VERSIONS["PY_PYSIDE6"]},
        "files": {
            **base_meta["files"],
            ".gitattributes": {
                "sha256": encode_baseline(expected_gitattributes).sha256,
                "content_zlib_b64": encode_baseline(expected_gitattributes).content_zlib_b64,
            },
            ".github/workflows/ci.yml": {
                "sha256": encode_baseline(expected_ci).sha256,
                "content_zlib_b64": encode_baseline(expected_ci).content_zlib_b64,
            },
        },
    }
    expected = {
        **base,
        "AGENTS.md": read_template("desktop/AGENTS.md")
        .replace("__PACKAGE_NAME__", "demo_app")
        .replace("__INITIAL_VERSION__", "0.0.0"),
        "README.md": base["README.md"]
        .replace(
            "Tests live in tests/.",
            "UI code lives in src/demo_app/ui/. Tests live in tests/.",
        )
        .replace(
            "    uv run scripts/dev.py\n",
            "    uv run python -m demo_app\n    uv run scripts/dev.py\n",
        ),
        "src/demo_app/__main__.py": read_template("desktop/__main__.py").replace(
            "__PACKAGE_NAME__", "demo_app"
        ),
        ".gitattributes": expected_gitattributes,
        ".github/workflows/ci.yml": expected_ci,
        ".reposeed.json": json.dumps(desktop_meta, indent=2, sort_keys=True) + "\n",
    }
    for path in (
        "AGENTS.md",
        "README.md",
        "src/demo_app/__main__.py",
        ".gitattributes",
        ".github/workflows/ci.yml",
        ".reposeed.json",
    ):
        assert expected[path] != base[path], path
    assert {path: desktop[path] for path in base} == expected

    assert desktop["README.md"].endswith(
        "## Commands\n\n"
        "Source code lives in src/demo_app/. UI code lives in src/demo_app/ui/. "
        "Tests live in tests/.\n\n"
        "    uv run python -m demo_app\n"
        "    uv run scripts/dev.py\n"
        "    uv run scripts/check.py\n"
        "    uv run scripts/fix.py\n"
    )
    for package in ("ui", "models", "services"):
        assert desktop[f"src/demo_app/{package}/__init__.py"] == "\n"
    assert 'self.setWindowTitle("demo-app")' in desktop["src/demo_app/ui/main_window.py"]
    assert "from demo_app.ui.main_window import MainWindow\n" in desktop["src/demo_app/__main__.py"]
    smoke = desktop["tests/test_desktop_smoke.py"]
    assert "from demo_app.ui.main_window import MainWindow\n" in smoke
    assert 'assert window.windowTitle() == "demo-app"' in smoke


@pytest.mark.parametrize("profile", list(PROFILES))
def test_agents_md_generated_and_concise(tmp_path: Path, profile: str) -> None:
    project = _project(tmp_path)
    _create(replace(BASE, profile=profile), project)
    agents = (project / "AGENTS.md").read_text(encoding="utf-8")
    assert len(agents.splitlines()) < 60
    assert "uv run scripts/check.py --fast --quiet" in agents
    assert "uv run scripts/check.py" in agents
    assert "uv run scripts/fix.py" in agents
    assert "uv run scripts/dev.py" in agents
    assert ".reposeed.json" in agents
    assert "cast(Any" in agents
    assert "as unknown as" in agents
    assert "# type: ignore" in agents
    assert "# noqa" in agents
    assert "@ts-expect-error" in agents
    assert "CHANGELOG.md" in agents
    assert "## [Unreleased]" in agents
    assert "__" not in agents.replace("__init__", "").replace("__main__", "")


@pytest.mark.parametrize("profile", list(PROFILES))
def test_changelog_and_initial_version_defaults(tmp_path: Path, profile: str) -> None:
    project = _project(tmp_path)
    _create(replace(BASE, profile=profile), project)
    changelog = (project / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "# Changelog" in changelog
    assert "## [Unreleased]" in changelog
    assert "## [0.0.0]" in changelog
    assert "v0.0.0" in changelog
    assert "__" not in changelog
    pyproject_rel = "pyproject.toml" if profile in ("base", "desktop") else "backend/pyproject.toml"
    pyproject = (project / pyproject_rel).read_text(encoding="utf-8")
    assert 'version = "0.0.0"' in pyproject
    if profile in ("web", "game"):
        package = json.loads((project / "frontend/package.json").read_text(encoding="utf-8"))
        assert package["version"] == "0.0.0"


@pytest.mark.parametrize("profile", ["base", "web"])
def test_version_format_two_part(tmp_path: Path, profile: str) -> None:
    project = _project(tmp_path)
    _create(replace(BASE, profile=profile, version_format="0.0"), project)
    changelog = (project / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "## [0.0]" in changelog
    assert "v0.0" in changelog
    pyproject_rel = "pyproject.toml" if profile == "base" else "backend/pyproject.toml"
    pyproject = (project / pyproject_rel).read_text(encoding="utf-8")
    assert 'version = "0.0"' in pyproject
    agents = (project / "AGENTS.md").read_text(encoding="utf-8")
    assert "0.0" in agents
    assert "CHANGELOG.md" in agents
    if profile == "web":
        package = json.loads((project / "frontend/package.json").read_text(encoding="utf-8"))
        assert package["version"] == "0.0.0"


@pytest.mark.parametrize("profile", list(PROFILES))
def test_typed_config_files_generated(tmp_path: Path, profile: str) -> None:
    project = _project(tmp_path)
    _create(replace(BASE, profile=profile), project)
    env_example = (project / ".env.example").read_text(encoding="utf-8")
    assert "APP_NAME" in env_example
    assert "DEBUG" in env_example
    if profile in ("base", "desktop"):
        config = (project / "src/demo_app/config.py").read_text(encoding="utf-8")
        assert "class Settings" in config
        assert '"demo-app"' in config
        assert "load_dotenv" in config
    else:
        config = (project / "backend/src/demo_app_backend/config.py").read_text(encoding="utf-8")
        assert "BaseSettings" in config
        assert '"demo-app"' in config
        env_ts = (project / "frontend/src/env.ts").read_text(encoding="utf-8")
        assert "VITE_API_BASE_URL" in env_ts


@pytest.mark.parametrize("profile", list(PROFILES))
def test_detect_secrets_pre_commit_hook(tmp_path: Path, profile: str) -> None:
    project = _project(tmp_path)
    _create(replace(BASE, profile=profile), project)
    pre_commit = (project / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    assert "id: detect-secrets" in pre_commit
    assert "detect-secrets-hook --no-verify" in pre_commit
    assert "uv\\.lock" in pre_commit
    assert "package-lock\\.json" in pre_commit
    if profile in ("web", "game"):
        assert "uv --project backend run detect-secrets-hook --no-verify" in pre_commit
    else:
        assert "uv run detect-secrets-hook --no-verify" in pre_commit


def test_web_no_github_actions(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _create(replace(WEB, no_github_actions=True), project)
    assert not (project / ".github").exists()


@pytest.mark.parametrize("path", ["backend", "frontend", "package.json", "pyproject.toml"])
def test_web_refuses_existing_path(tmp_path: Path, path: str) -> None:
    project = _project(tmp_path)
    (project / path).mkdir()
    runner = FakeRunner(project)
    with pytest.raises(SetupError) as info:
        create(WEB, runner, project, tmp_path / "home")
    assert f"Target directory is not empty ({path})." in str(info.value)
    assert runner.calls == []


def test_missing_pin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    versions = bundled_versions()
    del versions["PY_RUFF"]
    monkeypatch.setattr(reposeed.create, "bundled_versions", lambda: versions)
    project = _project(tmp_path)
    with pytest.raises(VersionsError) as info:
        _create(BASE, project)
    assert str(info.value) == "versions.env is missing PY_RUFF."


@pytest.mark.parametrize("name", sorted(PROFILES))
def test_profile_data_is_complete(name: str) -> None:
    profile = PROFILES[name]
    versions = bundled_versions()
    assert profile.name == name
    assert profile.summary
    assert profile.next_steps
    for add in profile.uv_adds:
        assert add.message
        for key in add.pins:
            assert key in PIN_PACKAGES
            assert key in versions
    for spec in profile.files:
        assert read_template(spec.template)


@pytest.mark.parametrize("name", sorted(PROFILES))
def test_readmes_are_shell_neutral(tmp_path: Path, name: str) -> None:
    project = _project(tmp_path)
    _create(replace(BASE, profile=name), project)
    readme = (project / "README.md").read_text(encoding="utf-8")
    for shell_specific in ("pushd", "popd", "Push-Location", "Pop-Location"):
        assert shell_specific not in readme
    if name in ("web", "game"):
        assert (
            "    uv --directory backend run uvicorn demo_app_backend.main:app --reload\n" in readme
        )
        assert "    npm --prefix frontend run dev\n" in readme
    if name == "game":
        assert "    npm --prefix frontend exec playwright install chromium\n" in readme


def test_desktop_ci_installs_libegl1(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _create(DESKTOP, project)
    ci = (project / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    install = "sudo apt-get update && sudo apt-get install -y libegl1"
    assert install in ci
    assert ci.index(install) < ci.index("uv sync")


def test_dry_run_base(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    project = _project(tmp_path)
    runner = _create(replace(BASE, dry_run=True), project)

    assert list(project.iterdir()) == []
    assert runner.calls == ["uv --version | ."]

    captured = capsys.readouterr()
    assert captured.err == ""
    out = captured.out
    assert (
        "Dry run: Creating Python project: demo-app "
        "(demo_app, Python 3.12, pyright strict, profile base)"
    ) in out
    assert f"Target: {project}" in out
    assert "Names: project=demo-app, package=demo_app" in out
    assert "  [write] src/demo_app/__init__.py" in out
    assert "  [append] .gitignore" in out
    assert "  [append] pyproject.toml" in out
    assert "  [write] .github/workflows/ci.yml" in out
    assert "  [.] uv init --package --no-workspace --name demo-app --python 3.12" in out
    assert f"  [.] {DEV_ADD.removesuffix(' | .')}" in out
    assert f"  [.] {RUNTIME_ADD.removesuffix(' | .')}" in out
    assert "  [.] uv run pre-commit install --hook-type pre-commit --hook-type pre-push" in out
    assert "No files were written and no commands were executed." in out


def test_dry_run_base_flags(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    project = _project(tmp_path)
    runner = _create(
        replace(
            BASE,
            dry_run=True,
            no_git=True,
            no_install_hooks=True,
            no_github_actions=True,
        ),
        project,
    )

    assert list(project.iterdir()) == []
    assert runner.calls == ["uv --version | ."]

    out = capsys.readouterr().out
    assert ".github/workflows/ci.yml" not in out
    assert "  [.] uv init --package --no-workspace --name demo-app --python 3.12 --vcs none" in out
    assert "pre-commit install" not in out


def test_dry_run_web(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    project = _project(tmp_path)
    runner = _create(replace(WEB, dry_run=True), project)

    assert list(project.iterdir()) == []
    assert runner.calls == ["uv --version | .", "node --version | ."]

    captured = capsys.readouterr()
    assert captured.err == ""
    out = captured.out
    assert (
        "Dry run: Creating web project: demo-app (FastAPI backend, React TypeScript frontend)"
    ) in out
    assert f"Target: {project}" in out
    assert "Names: project=demo-app, package=demo_app, backend_package=demo_app_backend" in out
    assert "  [write] backend/src/demo_app_backend/__init__.py" in out
    assert "  [append] backend/pyproject.toml" in out
    assert "  [append] .gitignore" in out
    assert "  [write] frontend/package.json" in out
    assert "  [write] .github/workflows/ci.yml" in out
    assert f"  [.] {WEB_INIT.removesuffix(' | .')}" in out
    assert "  [.] git init" in out
    assert f"  [backend] {WEB_RUNTIME_ADD.removesuffix(' | backend')}" in out
    assert f"  [backend] {DEV_ADD.removesuffix(' | .').replace('--frozen ', '')}" in out
    assert "  [frontend] npm install --no-audit --legacy-peer-deps" in out
    assert (
        "  [.] uv --project backend run pre-commit install "
        "--hook-type pre-commit --hook-type pre-push"
    ) in out


def test_dry_run_web_no_git_omits_git_and_hooks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _project(tmp_path)
    runner = _create(replace(WEB, dry_run=True, no_git=True), project)

    assert list(project.iterdir()) == []
    assert runner.calls == ["uv --version | .", "node --version | ."]

    out = capsys.readouterr().out
    assert "  [.] git init" not in out
    assert "pre-commit install" not in out
    assert "  [frontend] npm install --no-audit --legacy-peer-deps" in out


def test_dry_run_web_no_install_hooks_and_no_github_actions(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _project(tmp_path)
    runner = _create(
        replace(WEB, dry_run=True, no_install_hooks=True, no_github_actions=True),
        project,
    )

    assert list(project.iterdir()) == []
    assert runner.calls == ["uv --version | .", "node --version | ."]

    out = capsys.readouterr().out
    assert ".github/workflows/ci.yml" not in out
    assert "  [.] git init" in out
    assert "pre-commit install" not in out


def test_dry_run_web_missing_git_omits_git_and_hooks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _project(tmp_path)
    runner = FakeRunner(project, missing=["git"])
    create(replace(WEB, dry_run=True), runner, project, tmp_path / "home")

    assert list(project.iterdir()) == []
    assert runner.calls == ["uv --version | .", "node --version | ."]

    out = capsys.readouterr().out
    assert "  [.] git init" not in out
    assert "pre-commit install" not in out


def test_dry_run_game_includes_playwright(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _project(tmp_path)
    runner = _create(replace(GAME, dry_run=True), project)

    assert list(project.iterdir()) == []
    assert runner.calls == ["uv --version | .", "node --version | ."]

    out = capsys.readouterr().out
    assert "  [frontend] npm install --no-audit --legacy-peer-deps" in out
    assert "  [frontend] npm exec playwright install chromium" in out


def test_dry_run_preflight_and_pin_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _project(tmp_path)
    (project / "pyproject.toml").write_text("", encoding="utf-8")
    monkeypatch.chdir(project)
    assert main(["--dry-run"]) == 1
    captured = capsys.readouterr()
    assert "Target directory is not empty (pyproject.toml)." in captured.err
    assert "incomplete" not in captured.err

    fresh = _project(tmp_path / "fresh")
    versions = bundled_versions()
    del versions["PY_RUFF"]
    monkeypatch.setattr(reposeed.create, "bundled_versions", lambda: versions)
    with pytest.raises(VersionsError, match=r"versions\.env is missing PY_RUFF\."):
        _create(replace(BASE, dry_run=True), fresh)
    assert list(fresh.iterdir()) == []


def test_dry_run_template_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = _project(tmp_path)
    monkeypatch.setattr(reposeed.create, "read_template", lambda _name: "__MISSING_TOKEN__")
    with pytest.raises(TemplateError, match="__MISSING_TOKEN__"):
        _create(replace(BASE, dry_run=True), project)


def test_target_directory_mode_creates_folder_and_prints_cd_hint(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = workspace / "my-app"
    runner = FakeRunner(target)
    options = replace(BASE, name="my-app", target=Path("my-app"))
    create(options, runner, workspace, tmp_path / "home")

    assert target.is_dir()
    assert (target / "pyproject.toml").is_file()
    assert (target / "src/my_app/__init__.py").is_file()
    captured = capsys.readouterr()
    assert captured.out.endswith("\nDone. Next: cd my-app && uv run scripts/check.py\n")


def test_target_directory_with_spaces_quotes_cd_hint(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = workspace / "My App"
    runner = FakeRunner(target)
    options = replace(BASE, name="My App", target=Path("My App"))
    create(options, runner, workspace, tmp_path / "home")

    captured = capsys.readouterr()
    assert captured.out.endswith('\nDone. Next: cd "My App" && uv run scripts/check.py\n')


def test_dot_target_uses_standard_done_hint(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _project(tmp_path)
    runner = FakeRunner(project)
    create(replace(BASE, target=Path(".")), runner, project, tmp_path / "home")
    assert capsys.readouterr().out.endswith("\nDone. Next: uv run scripts/check.py\n")


@pytest.mark.parametrize("profile", sorted(PROFILES))
@pytest.mark.parametrize(
    ("existing_rel", "expected_entry"),
    [
        ("README.md", "README.md"),
        (".editorconfig", ".editorconfig"),
        (".github/workflows/ci.yml", ".github"),
        ("src/existing.py", "src"),
    ],
)
def test_refuses_non_empty_folder_for_all_profiles(
    tmp_path: Path, profile: str, existing_rel: str, expected_entry: str
) -> None:
    project = _project(tmp_path)
    existing = project / existing_rel
    existing.parent.mkdir(parents=True, exist_ok=True)
    existing.write_text("keep me", encoding="utf-8")

    runner = FakeRunner(project)
    with pytest.raises(SetupError) as info:
        create(replace(BASE, profile=profile), runner, project, tmp_path / "home")
    assert expected_entry in str(info.value)
    assert "reposeed my-app" in str(info.value)
    assert runner.calls == []
    assert existing.read_text(encoding="utf-8") == "keep me"


def test_refuses_non_empty_folder_truncates_sample_entries(tmp_path: Path) -> None:
    project = _project(tmp_path)
    for idx in range(7):
        (project / f"file{idx}.txt").write_text("x", encoding="utf-8")
    runner = FakeRunner(project)
    with pytest.raises(SetupError) as info:
        create(BASE, runner, project, tmp_path / "home")
    assert "file0.txt, file1.txt, file2.txt, file3.txt, file4.txt (+2 more)" in str(info.value)


def test_refuses_existing_file_as_target_or_parent(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    blocker = workspace / "not-a-dir"
    blocker.write_text("data", encoding="utf-8")

    runner = FakeRunner(blocker)
    with pytest.raises(SetupError, match="not a directory"):
        create(replace(BASE, target=Path("not-a-dir")), runner, workspace, tmp_path / "home")
    with pytest.raises(SetupError, match="Parent path is not a directory"):
        create(replace(BASE, target=Path("not-a-dir/sub")), runner, workspace, tmp_path / "home")
    assert blocker.read_text(encoding="utf-8") == "data"


@pytest.mark.parametrize("profile", ["web", "game"])
@pytest.mark.parametrize("keep_on_error", [False, True])
def test_split_profile_failed_uv_init_leaves_no_git_dir(
    tmp_path: Path, profile: str, keep_on_error: bool
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = workspace / "my-app"

    class FailingUvInitRunner(FakeRunner):
        def run(self, command: Sequence[str], cwd: Path) -> None:
            if list(command[:2]) == ["uv", "init"]:
                raise CommandError(command, 2)
            super().run(command, cwd)

    runner = FailingUvInitRunner(target)
    options = replace(
        BASE, name="my-app", profile=profile, target=Path("my-app"), keep_on_error=keep_on_error
    )
    with pytest.raises(ScaffoldError) as info:
        create(options, runner, workspace, tmp_path / "home")

    assert isinstance(info.value.cause, CommandError)
    assert not any(call.startswith("git init") for call in runner.calls)
    assert not (target / ".git").exists()
    if keep_on_error:
        assert target.is_dir()
        assert info.value.cleanup_status == "kept"
    else:
        assert not target.exists()
        assert info.value.cleanup_status == "cleaned"


@pytest.mark.parametrize(
    "error",
    [
        CommandError(["uv", "add", "ruff"], 7),
        KeyboardInterrupt(),
        PermissionError(13, "disk full"),
    ],
    ids=["command-error", "interrupt", "oserror"],
)
def test_cleanup_removes_newly_created_target_including_readonly_git_files(
    tmp_path: Path, error: BaseException
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = workspace / "nested" / "my-app"

    class FailingAddRunner(FakeRunner):
        def run(self, command: Sequence[str], cwd: Path) -> None:
            if list(command[:2]) == ["uv", "add"]:
                # Simulate Windows-style read-only git object created during uv init.
                obj = cwd / ".git" / "objects" / "readonly"
                obj.parent.mkdir(parents=True, exist_ok=True)
                obj.write_text("blob", encoding="utf-8")
                obj.chmod(stat.S_IREAD)
                raise error
            super().run(command, cwd)

    runner = FailingAddRunner(target)
    options = replace(BASE, name="my-app", target=Path("nested/my-app"))
    with pytest.raises(ScaffoldError) as info:
        create(options, runner, workspace, tmp_path / "home")

    assert info.value.cause is error
    assert info.value.created_root is True
    assert info.value.cleanup_status == "cleaned"
    assert not target.exists()
    assert not (workspace / "nested").exists()


def test_keep_on_error_preserves_newly_created_target(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = workspace / "my-app"

    class FailingAddRunner(FakeRunner):
        def run(self, command: Sequence[str], cwd: Path) -> None:
            if list(command[:2]) == ["uv", "add"]:
                raise CommandError(command, 3)
            super().run(command, cwd)

    runner = FailingAddRunner(target)
    options = replace(BASE, name="my-app", target=Path("my-app"), keep_on_error=True)
    with pytest.raises(ScaffoldError) as info:
        create(options, runner, workspace, tmp_path / "home")

    assert info.value.cleanup_status == "kept"
    assert target.is_dir()
    assert (target / "pyproject.toml").is_file()


def test_cleanup_in_existing_empty_folder_keeps_folder_removes_created_entries(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)

    class FailingAddRunner(FakeRunner):
        def run(self, command: Sequence[str], cwd: Path) -> None:
            if list(command[:2]) == ["uv", "add"]:
                raise CommandError(command, 5)
            super().run(command, cwd)

    runner = FailingAddRunner(project)
    with pytest.raises(ScaffoldError) as info:
        create(BASE, runner, project, tmp_path / "home")

    assert info.value.created_root is False
    assert info.value.cleanup_status == "cleaned"
    assert project.is_dir()
    assert list(project.iterdir()) == []


def test_cleanup_failure_reports_failed_status_and_exact_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = workspace / "my-app"

    class FailingAddRunner(FakeRunner):
        def run(self, command: Sequence[str], cwd: Path) -> None:
            if list(command[:2]) == ["uv", "add"]:
                raise CommandError(command, 4)
            super().run(command, cwd)

    def locked_remove(_path: Path) -> None:
        raise PermissionError(13, "file is in use")

    monkeypatch.setattr(reposeed.create, "_remove_tree", locked_remove)
    runner = FailingAddRunner(target)
    options = replace(BASE, name="my-app", target=Path("my-app"))
    with pytest.raises(ScaffoldError) as info:
        create(options, runner, workspace, tmp_path / "home")

    assert info.value.target == target
    assert info.value.created_root is True
    assert info.value.cleanup_status == "failed"
    assert isinstance(info.value.cleanup_error, PermissionError)
    assert target.is_dir()


def _snapshot_tree(root: Path) -> dict[str, bytes | None]:
    """Snapshot every file (bytes) and directory (None) below ``root`` including dotfiles."""
    result: dict[str, bytes | None] = {}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        base = Path(dirpath)
        for name in dirnames:
            rel = (base / name).relative_to(root).as_posix()
            result[rel] = None
        for name in filenames:
            path = base / name
            rel = path.relative_to(root).as_posix()
            result[rel] = path.read_bytes()
    return result


class FailingRunner(FakeRunner):
    """FakeRunner that injects an error on a matching command prefix."""

    def __init__(
        self,
        root: Path,
        *,
        fail_on: tuple[str, ...],
        error: BaseException,
        create_before_fail: bool = False,
        readonly_git: bool = False,
    ) -> None:
        super().__init__(root)
        self.fail_on = fail_on
        self.error = error
        self.create_before_fail = create_before_fail
        self.readonly_git = readonly_git

    def run(self, command: Sequence[str], cwd: Path) -> None:
        if tuple(command[: len(self.fail_on)]) == self.fail_on:
            if self.create_before_fail:
                (cwd / ".partial-artifact").write_text("partial\n", encoding="utf-8")
            raise self.error
        super().run(command, cwd)
        if self.readonly_git and (self.root / ".git").is_dir():
            pack_dir = self.root / ".git" / "objects" / "pack"
            pack_dir.mkdir(parents=True, exist_ok=True)
            pack_file = pack_dir / "pack-test.idx"
            pack_file.write_bytes(b"readonly-git-object")
            os.chmod(pack_file, stat.S_IREAD)


@pytest.mark.parametrize("profile", ["base", "desktop", "web", "game"])
@pytest.mark.parametrize(
    "error",
    [
        CommandError(["uv", "add"], 2),
        KeyboardInterrupt(),
        PermissionError(13, "Permission denied"),
    ],
    ids=["command", "interrupt", "oserror"],
)
def test_rollback_restores_empty_folder_across_profiles(
    tmp_path: Path, profile: str, error: BaseException
) -> None:
    project = _project(tmp_path)
    before = _snapshot_tree(project)
    runner = FailingRunner(project, fail_on=("uv", "add"), error=error, create_before_fail=True)
    with pytest.raises(ScaffoldError) as info:
        create(replace(BASE, profile=profile), runner, project, tmp_path / "home")
    assert isinstance(info.value.cause, type(error))
    assert info.value.cleanup_status == "cleaned"
    assert _snapshot_tree(project) == before
    assert not (project / MARKER_NAME).exists()


@pytest.mark.parametrize(
    ("profile", "fail_on"),
    [
        ("base", ("uv", "init")),
        ("base", ("uv", "add")),
        ("base", ("uv", "run", "pre-commit")),
        ("web", ("git", "init")),
        ("web", ("npm", "install")),
        ("game", ("npm", "exec", "playwright")),
        ("game", ("uv", "--project", "backend", "run", "pre-commit")),
    ],
)
def test_rollback_at_every_command_step(
    tmp_path: Path, profile: str, fail_on: tuple[str, ...]
) -> None:
    project = _project(tmp_path)
    before = _snapshot_tree(project)
    runner = FailingRunner(
        project,
        fail_on=fail_on,
        error=CommandError(list(fail_on), 3),
        create_before_fail=True,
    )
    with pytest.raises(ScaffoldError) as info:
        create(replace(BASE, profile=profile), runner, project, tmp_path / "home")
    assert isinstance(info.value.cause, CommandError)
    assert info.value.cause.code == 3
    assert _snapshot_tree(project) == before


def test_rollback_on_write_files_oserror(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = _project(tmp_path)
    (project / "LICENSE").write_text("MIT License\n", encoding="utf-8")
    (project / ".gitignore").write_text("custom.log\n", encoding="utf-8")
    before = _snapshot_tree(project)

    real_write = reposeed.create.write_file
    calls = 0

    def flaky_write(path: Path, text: str, *, root: Path | None = None) -> None:
        nonlocal calls
        calls += 1
        if calls == 3:
            raise OSError("disk full")
        real_write(path, text, root=root)

    monkeypatch.setattr(reposeed.create, "write_file", flaky_write)
    runner = FakeRunner(project)
    with pytest.raises(ScaffoldError) as info:
        create(replace(BASE, force=True), runner, project, tmp_path / "home")
    assert isinstance(info.value.cause, OSError)
    assert "disk full" in str(info.value.cause)
    assert _snapshot_tree(project) == before


@pytest.mark.parametrize("profile", ["base", "web"])
def test_rollback_preserves_preexisting_files_and_gitignore(tmp_path: Path, profile: str) -> None:
    project = _project(tmp_path)
    (project / "LICENSE").write_text("MIT\n", encoding="utf-8")
    (project / ".gitignore").write_text("# user rules\nsecret.env\n", encoding="utf-8")
    (project / "notes").mkdir()
    (project / "notes" / "todo.txt").write_text("keep me\n", encoding="utf-8")
    before = _snapshot_tree(project)

    fail_on = ("uv", "run", "pre-commit") if profile == "base" else ("npm", "install")
    runner = FailingRunner(project, fail_on=fail_on, error=CommandError(list(fail_on), 1))
    with pytest.raises(ScaffoldError) as info:
        create(replace(BASE, profile=profile, force=True), runner, project, tmp_path / "home")
    assert isinstance(info.value.cause, CommandError)

    assert _snapshot_tree(project) == before


def test_retry_succeeds_immediately_after_failed_run(tmp_path: Path) -> None:
    project = _project(tmp_path)
    (project / "LICENSE").write_text("MIT\n", encoding="utf-8")
    failing = FailingRunner(
        project,
        fail_on=("npm", "install"),
        error=CommandError(["npm", "install"], 1),
    )
    with pytest.raises(ScaffoldError) as info:
        create(replace(WEB, force=True), failing, project, tmp_path / "home")
    assert isinstance(info.value.cause, CommandError)

    assert not (project / MARKER_NAME).exists()
    assert not (project / "backend").exists()
    assert not (project / "frontend").exists()

    # Retry succeeds with --force while preserving pre-existing unrelated files.
    _create(replace(WEB, force=True), project)
    assert (project / "backend/pyproject.toml").is_file()
    assert (project / "frontend/package.json").is_file()
    assert (project / "LICENSE").read_text(encoding="utf-8") == "MIT\n"
    assert not (project / MARKER_NAME).exists()


def test_rollback_removes_readonly_git_files(tmp_path: Path) -> None:
    project = _project(tmp_path)
    before = _snapshot_tree(project)
    runner = FailingRunner(
        project,
        fail_on=("uv", "add"),
        error=CommandError(["uv", "add"], 1),
        readonly_git=True,
    )
    with pytest.raises(ScaffoldError) as info:
        create(BASE, runner, project, tmp_path / "home")
    assert isinstance(info.value.cause, CommandError)
    assert _snapshot_tree(project) == before


def test_marker_removed_on_success(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _create(BASE, project)
    assert not (project / MARKER_NAME).exists()


def test_refuses_incomplete_marker_without_force(tmp_path: Path) -> None:
    project = _project(tmp_path)
    (project / MARKER_NAME).write_text('{"created": []}\n', encoding="utf-8")
    runner = FakeRunner(project)
    with pytest.raises(SetupError) as info:
        create(BASE, runner, project, tmp_path / "home")
    assert MARKER_NAME in str(info.value)
    assert "--force" in str(info.value)
    assert runner.calls == []


def test_force_recovers_from_fresh_paths_and_incomplete_marker(tmp_path: Path) -> None:
    project = _project(tmp_path)
    (project / "LICENSE").write_text("MIT\n", encoding="utf-8")
    (project / "pyproject.toml").write_text("stale\n", encoding="utf-8")
    (project / "leftover_dir").mkdir()
    (project / "leftover_dir" / "partial.txt").write_text("stale\n", encoding="utf-8")
    (project / MARKER_NAME).write_text(
        json.dumps({"created": ["leftover_dir", "leftover_dir/partial.txt"]}) + "\n",
        encoding="utf-8",
    )

    _create(replace(BASE, force=True), project)

    assert not (project / MARKER_NAME).exists()
    assert not (project / "leftover_dir").exists()
    assert (project / "LICENSE").read_text(encoding="utf-8") == "MIT\n"
    assert (
        (project / "pyproject.toml")
        .read_text(encoding="utf-8")
        .startswith('[project]\nname = "demo-app"\n')
    )


def test_force_handles_corrupt_marker_and_split_fresh_paths(tmp_path: Path) -> None:
    project = _project(tmp_path)
    (project / "LICENSE").write_text("MIT\n", encoding="utf-8")
    (project / "backend").mkdir()
    (project / "backend" / "stale.py").write_text("old\n", encoding="utf-8")
    (project / "frontend").mkdir()
    (project / MARKER_NAME).write_text("not-valid-json", encoding="utf-8")

    _create(replace(WEB, force=True), project)

    assert not (project / MARKER_NAME).exists()
    assert not (project / "backend" / "stale.py").exists()
    assert (project / "backend/pyproject.toml").is_file()
    assert (project / "frontend/package.json").is_file()
    assert (project / "LICENSE").read_text(encoding="utf-8") == "MIT\n"


def test_force_still_refuses_home(tmp_path: Path) -> None:
    runner = FakeRunner(tmp_path)
    with pytest.raises(SetupError) as info:
        create(replace(BASE, force=True), runner, tmp_path, tmp_path)
    assert str(info.value) == (
        f"Refusing to scaffold directly in HOME: {tmp_path.resolve()}. "
        "Create and enter a project directory first."
    )
    assert runner.calls == []
    assert list(tmp_path.iterdir()) == []


def test_rollback_failure_leaves_marker_and_preserves_original_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path)
    real_remove = reposeed.rollback._remove_entry

    def locked_remove(path: Path) -> None:
        if path.name == "pyproject.toml":
            raise PermissionError(13, "file is locked")
        real_remove(path)

    monkeypatch.setattr(reposeed.rollback, "_remove_entry", locked_remove)
    runner = FailingRunner(project, fail_on=("uv", "add"), error=CommandError(["uv", "add"], 9))
    with pytest.raises(ScaffoldError) as info:
        create(BASE, runner, project, tmp_path / "home")
    assert isinstance(info.value.cause, CommandError)
    assert info.value.cause.code == 9
    assert info.value.cleanup_status == "failed"
    assert (project / MARKER_NAME).is_file()
    assert (project / "pyproject.toml").is_file()


def test_rollback_tracker_prunes_new_dirs_and_skips_redundant_marker_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path)
    tracker = RollbackTracker(project)
    writes = 0
    real_write = tracker._write_marker

    def counting_write(created: Sequence[str]) -> None:
        nonlocal writes
        writes += 1
        real_write(created)

    monkeypatch.setattr(tracker, "_write_marker", counting_write)
    tracker.start()
    assert writes == 1

    # No new entries: sync() should not rewrite the marker.
    tracker.sync()
    assert writes == 1

    # Newly created directories should be recorded only at their top-level root.
    nested = project / ".venv" / "lib" / "site-packages" / "pkg"
    nested.mkdir(parents=True)
    (nested / "mod.py").write_text("x = 1\n", encoding="utf-8")
    (project / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    tracker.sync()
    assert writes == 2

    recorded = json.loads((project / MARKER_NAME).read_text(encoding="utf-8"))["created"]
    assert recorded == [".venv", "pyproject.toml"]

    # Adding more files inside an already-tracked directory should not rewrite the marker.
    (nested / "extra.py").write_text("y = 2\n", encoding="utf-8")
    tracker.sync()
    assert writes == 2

    assert tracker.rollback() is True
    assert list(project.iterdir()) == []


def test_rollback_tracker_preserves_preexisting_dir_and_removes_new_inner_paths(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    notes = project / "notes"
    notes.mkdir()
    (notes / "keep.txt").write_text("keep\n", encoding="utf-8")
    before = _snapshot_tree(project)

    tracker = RollbackTracker(project)
    tracker.start()

    # Add a new file and a new nested directory inside the pre-existing directory.
    (notes / "added.txt").write_text("remove me\n", encoding="utf-8")
    sub = notes / "new_sub" / "deep"
    sub.mkdir(parents=True)
    (sub / "leaf.txt").write_text("remove tree\n", encoding="utf-8")
    tracker.sync()

    recorded = json.loads((project / MARKER_NAME).read_text(encoding="utf-8"))["created"]
    assert recorded == ["notes/added.txt", "notes/new_sub"]

    assert tracker.rollback() is True
    assert _snapshot_tree(project) == before


def test_rollback_tracker_deletes_readonly_tree_and_directory_symlink_safely(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    external = tmp_path / "external_target"
    external.mkdir()
    external_file = external / "important.txt"
    external_file.write_text("do not delete\n", encoding="utf-8")

    tracker = RollbackTracker(project)
    tracker.start()

    # Create a nested read-only directory tree.
    ro_dir = project / "readonly_tree" / "inner"
    ro_dir.mkdir(parents=True)
    ro_file = ro_dir / "locked.txt"
    ro_file.write_text("readonly\n", encoding="utf-8")
    os.chmod(ro_file, stat.S_IREAD)
    os.chmod(ro_dir, stat.S_IREAD | stat.S_IEXEC)

    # Create a symlink to an external directory when the platform permits symlinks.
    link = project / "ext_link"
    created_symlink = False
    try:
        link.symlink_to(external, target_is_directory=True)
        created_symlink = True
    except OSError:
        created_symlink = False

    tracker.sync()
    assert tracker.rollback() is True
    assert list(project.iterdir()) == []
    if created_symlink:
        assert external_file.read_text(encoding="utf-8") == "do not delete\n"


def test_create_skips_tracker_when_created_root_is_true(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = workspace / "my-app"

    def fail_if_called(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("RollbackTracker should not be created when created_root is True")

    monkeypatch.setattr(reposeed.create, "RollbackTracker", fail_if_called)
    runner = FakeRunner(target)
    options = replace(BASE, name="my-app", target=Path("my-app"))
    create(options, runner, workspace, tmp_path / "home")
    assert (target / "pyproject.toml").is_file()
    assert not (target / MARKER_NAME).exists()


def test_create_skips_redundant_final_sync_before_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path)
    sync_calls = 0
    real_sync = RollbackTracker.sync

    def counting_sync(self: RollbackTracker) -> None:
        nonlocal sync_calls
        sync_calls += 1
        real_sync(self)

    monkeypatch.setattr(RollbackTracker, "sync", counting_sync)
    _create(BASE, project)
    # _init_python + 2 uv_adds + _write_files = 4 (no 5th sync after hooks).
    assert sync_calls == 4


@pytest.mark.parametrize("name", sorted(PROFILES))
def test_uv_add_defers_sync_and_merges_hooks(tmp_path: Path, name: str) -> None:
    runner = _create(replace(BASE, profile=name), _project(tmp_path))
    uv_adds = [call for call in runner.calls if call.startswith("uv add ")]
    assert len(uv_adds) == 2
    assert all(" --frozen " in call for call in uv_adds[:-1])
    assert " --frozen " not in uv_adds[-1]
    if name == "desktop":
        assert pin("PY_PYTHON_DOTENV") in uv_adds[-1]
        assert pin("PY_PYSIDE6") in uv_adds[-1]
    hook_calls = [call for call in runner.calls if "pre-commit install" in call]
    assert len(hook_calls) == 1
    if name in ("base", "desktop"):
        assert hook_calls == [HOOKS_INSTALL]


@pytest.mark.parametrize("name", sorted(PROFILES))
def test_ci_workflow_has_readonly_permissions(tmp_path: Path, name: str) -> None:
    project = _project(tmp_path)
    _create(replace(BASE, profile=name), project)
    ci = (project / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "\npermissions:\n  contents: read\n" in ci


@pytest.mark.parametrize("name", sorted(PROFILES))
def test_ci_triggers_and_concurrency(tmp_path: Path, name: str) -> None:
    project = _project(tmp_path)
    _create(replace(BASE, profile=name), project)
    ci = (project / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "on:\n  push:\n    branches: [main]\n  pull_request:\n" in ci
    assert (
        "concurrency:\n"
        "  group: ${{ github.workflow }}-${{ github.ref }}\n"
        "  cancel-in-progress: ${{ github.event_name == 'pull_request' }}\n"
    ) in ci


@pytest.mark.parametrize("name", sorted(PROFILES))
def test_ci_job_layout(tmp_path: Path, name: str) -> None:
    project = _project(tmp_path)
    _create(replace(BASE, profile=name), project)
    ci = (project / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    if name in ("base", "desktop"):
        assert "jobs:\n  check:\n" in ci
        assert "  backend:\n" not in ci
        assert "  frontend:\n" not in ci
        return

    assert "jobs:\n  backend:\n" in ci
    assert "\n  frontend:\n    runs-on: ubuntu-latest\n" in ci
    assert "\n  contract:\n    runs-on: ubuntu-latest\n" in ci
    assert "  check:\n" not in ci
    assert "needs:" not in ci
    assert ci.count("- uses: actions/checkout@v6") == 3
    assert (
        "      - name: Install Python\n"
        "        working-directory: backend\n"
        "        run: uv python install\n"
    ) in ci


@pytest.mark.parametrize("profile", ["web", "game"])
def test_split_installs_overlap_and_preserve_file_ordering(tmp_path: Path, profile: str) -> None:
    project = _project(tmp_path)
    barrier = threading.Barrier(2, timeout=5.0)
    observations: dict[str, bool] = {}
    prefixes_seen: list[tuple[str, tuple[str, ...]]] = []

    class BarrierRunner(FakeRunner):
        def run_prefixed(self, command: Sequence[str], cwd: Path, prefix: str) -> None:
            with self._lock:
                prefixes_seen.append((prefix, tuple(command[:2])))
            if list(command[:2]) == ["uv", "add"] and "--frozen" in command:
                pyproject = (self.root / "backend" / "pyproject.toml").read_text(encoding="utf-8")
                observations["ruff_not_appended_yet"] = "[tool.ruff]" not in pyproject
                barrier.wait()
            elif list(command[:2]) == ["npm", "install"]:
                observations["package_json_ready"] = (
                    self.root / "frontend" / "package.json"
                ).is_file()
                barrier.wait()
            super().run(command, cwd)

    runner = BarrierRunner(project)
    create(replace(BASE, profile=profile), runner, project, tmp_path / "home")

    assert observations == {"ruff_not_appended_yet": True, "package_json_ready": True}
    assert ("backend", ("uv", "add")) in prefixes_seen
    assert ("frontend", ("npm", "install")) in prefixes_seen
    final_pyproject = (project / "backend" / "pyproject.toml").read_text(encoding="utf-8")
    assert "[tool.ruff]" in final_pyproject


@pytest.mark.parametrize("created_root", [False, True], ids=["in-place-rollback", "new-target"])
def test_split_install_waits_for_sibling_before_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, created_root: bool
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    if created_root:
        target = workspace / "my-app"
        options = replace(WEB, name="my-app", target=Path("my-app"))
        cwd = workspace
    else:
        target = _project(tmp_path)
        options = WEB
        cwd = target

    sibling_started = threading.Event()
    sibling_finished = threading.Event()
    sibling_done_at_cleanup: list[bool] = []

    class SlowSiblingRunner(FakeRunner):
        def run(self, command: Sequence[str], cwd: Path) -> None:
            if list(command[:2]) == ["npm", "install"]:
                sibling_started.set()
                time.sleep(0.08)
                (cwd / "slow-artifact.txt").write_text("done\n", encoding="utf-8")
                sibling_finished.set()
                super().run(command, cwd)
                return
            if list(command[:2]) == ["uv", "add"]:
                assert sibling_started.wait(timeout=5.0)
                raise CommandError(command, 2)
            super().run(command, cwd)

    if created_root:
        real_cleanup = reposeed.create._cleanup_target

        def checked_cleanup(root: Path, created_dirs: Sequence[Path]) -> None:
            sibling_done_at_cleanup.append(sibling_finished.is_set())
            real_cleanup(root, created_dirs)

        monkeypatch.setattr(reposeed.create, "_cleanup_target", checked_cleanup)
    else:
        real_rollback = reposeed.rollback.RollbackTracker.rollback

        def checked_rollback(self: reposeed.rollback.RollbackTracker) -> bool:
            sibling_done_at_cleanup.append(sibling_finished.is_set())
            return real_rollback(self)

        monkeypatch.setattr(reposeed.rollback.RollbackTracker, "rollback", checked_rollback)

    runner = SlowSiblingRunner(target)
    with pytest.raises(ScaffoldError) as info:
        create(options, runner, cwd, tmp_path / "home")

    assert isinstance(info.value.cause, CommandError)
    assert info.value.cleanup_status == "cleaned"
    assert sibling_done_at_cleanup == [True]
    if created_root:
        assert not target.exists()
    else:
        assert list(target.iterdir()) == []


def test_split_install_both_fail_surfaces_first_error_after_both_finish(tmp_path: Path) -> None:
    project = _project(tmp_path)
    frontend_failed = threading.Event()
    backend_finished = threading.Event()

    class DualFailRunner(FakeRunner):
        def run(self, command: Sequence[str], cwd: Path) -> None:
            if list(command[:2]) == ["npm", "install"]:
                frontend_failed.set()
                raise CommandError(command, 11)
            if list(command[:2]) == ["uv", "add"]:
                assert frontend_failed.wait(timeout=5.0)
                time.sleep(0.05)
                backend_finished.set()
                raise CommandError(command, 22)
            super().run(command, cwd)

    runner = DualFailRunner(project)
    with pytest.raises(ScaffoldError) as info:
        create(WEB, runner, project, tmp_path / "home")

    assert backend_finished.is_set()
    assert isinstance(info.value.cause, CommandError)
    assert info.value.cause.code == 11
    assert info.value.cleanup_status == "cleaned"
    assert list(project.iterdir()) == []


def test_split_install_backend_failure_terminates_and_skips_playwright(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _project(tmp_path)
    npm_started = threading.Event()
    terminated = threading.Event()

    class CancellingGameRunner(FakeRunner):
        def run(self, command: Sequence[str], cwd: Path) -> None:
            if list(command[:2]) == ["npm", "install"]:
                npm_started.set()
                assert terminated.wait(timeout=5.0)
                super().run(command, cwd)
                return
            if list(command[:2]) == ["uv", "add"]:
                assert npm_started.wait(timeout=5.0)
                raise CommandError(command, 5, output_tail=["backend failed"])
            super().run(command, cwd)

        def terminate_active(self) -> None:
            terminated.set()

    runner = CancellingGameRunner(project)
    with pytest.raises(ScaffoldError) as info:
        create(GAME, runner, project, tmp_path / "home")

    assert terminated.is_set()
    assert isinstance(info.value.cause, CommandError)
    assert info.value.cause.code == 5
    assert info.value.cause.output_tail == ("backend failed",)
    assert not any("playwright" in call for call in runner.calls)
    out = capsys.readouterr().out
    assert "Installing Playwright Chromium..." not in out
    assert "Adding backend dev tooling..." not in out
    assert info.value.cleanup_status == "cleaned"
    assert list(project.iterdir()) == []


def test_split_install_frontend_failure_skips_second_uv_add(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _project(tmp_path)
    uv_started = threading.Event()
    terminated = threading.Event()

    class CancellingWebRunner(FakeRunner):
        def run(self, command: Sequence[str], cwd: Path) -> None:
            if list(command[:2]) == ["uv", "add"] and "--frozen" in command:
                uv_started.set()
                assert terminated.wait(timeout=5.0)
                super().run(command, cwd)
                return
            if list(command[:2]) == ["npm", "install"]:
                assert uv_started.wait(timeout=5.0)
                raise CommandError(command, 6, output_tail=["npm ERR! E404"])
            super().run(command, cwd)

        def terminate_active(self) -> None:
            terminated.set()

    runner = CancellingWebRunner(project)
    with pytest.raises(ScaffoldError) as info:
        create(WEB, runner, project, tmp_path / "home")

    assert terminated.is_set()
    assert isinstance(info.value.cause, CommandError)
    assert info.value.cause.code == 6
    uv_adds = [call for call in runner.calls if call.startswith("uv add ")]
    assert len(uv_adds) == 1
    out = capsys.readouterr().out
    assert "Adding backend dev tooling..." not in out
    assert info.value.cleanup_status == "cleaned"
    assert list(project.iterdir()) == []


def test_split_install_subprocess_failure_terminates_sibling_and_preserves_tail(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import sys

    from reposeed.tools import SubprocessRunner

    project = _project(tmp_path)
    sibling_ready = tmp_path / "sibling.ready"
    real_runner = SubprocessRunner()

    class HybridSplitRunner(FakeRunner):
        def run_prefixed(self, command: Sequence[str], cwd: Path, prefix: str) -> None:
            if list(command[:2]) == ["npm", "install"]:
                script = (
                    "import pathlib, sys, time\n"
                    "pathlib.Path(sys.argv[1]).write_text('ready', encoding='utf-8')\n"
                    "print('npm working...', flush=True)\n"
                    "time.sleep(30)\n"
                )
                real_runner.run_prefixed(
                    [sys.executable, "-c", script, str(sibling_ready)], cwd, prefix
                )
                return
            if list(command[:2]) == ["uv", "add"]:
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline and not sibling_ready.exists():
                    time.sleep(0.02)
                script = (
                    "import sys\n"
                    "print('resolving packages...', flush=True)\n"
                    "print('error: Failed to download fastapi', file=sys.stderr, flush=True)\n"
                    "sys.exit(4)\n"
                )
                real_runner.run_prefixed([sys.executable, "-c", script], cwd, prefix)
                return
            super().run(command, cwd)

        def terminate_active(self) -> None:
            real_runner.terminate_active()

        def write_line(self, line: str) -> None:
            real_runner.write_line(line)

    started = time.monotonic()
    with pytest.raises(ScaffoldError) as info:
        create(GAME, HybridSplitRunner(project), project, tmp_path / "home")
    elapsed = time.monotonic() - started

    assert elapsed < 5.0
    assert isinstance(info.value.cause, CommandError)
    assert info.value.cause.code == 4
    assert info.value.cause.output_tail == (
        "resolving packages...",
        "error: Failed to download fastapi",
    )
    out = capsys.readouterr().out
    assert "Installing Playwright Chromium..." not in out
    assert "[backend] error: Failed to download fastapi\n" in out
    assert info.value.cleanup_status == "cleaned"
    assert list(project.iterdir()) == []


def test_split_install_keyboard_interrupt_cancels_terminates_and_waits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path)
    both_started = threading.Barrier(2, timeout=5.0)
    terminated = threading.Event()
    workers_done = [False, False]
    done_at_rollback: list[list[bool]] = []

    class InterruptibleRunner(FakeRunner):
        def run(self, command: Sequence[str], cwd: Path) -> None:
            if list(command[:2]) == ["uv", "add"]:
                both_started.wait()
                assert terminated.wait(timeout=5.0)
                workers_done[0] = True
                super().run(command, cwd)
                return
            if list(command[:2]) == ["npm", "install"]:
                both_started.wait()
                assert terminated.wait(timeout=5.0)
                workers_done[1] = True
                super().run(command, cwd)
                return
            super().run(command, cwd)

        def terminate_active(self) -> None:
            terminated.set()

    real_wait = reposeed.create.wait
    interrupted = False

    def interrupting_wait(*args: object, **kwargs: object) -> object:
        nonlocal interrupted
        if not interrupted:
            interrupted = True
            raise KeyboardInterrupt
        return real_wait(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(reposeed.create, "wait", interrupting_wait)
    real_rollback = reposeed.rollback.RollbackTracker.rollback

    def checked_rollback(self: reposeed.rollback.RollbackTracker) -> bool:
        done_at_rollback.append(list(workers_done))
        return real_rollback(self)

    monkeypatch.setattr(reposeed.rollback.RollbackTracker, "rollback", checked_rollback)

    runner = InterruptibleRunner(project)
    with pytest.raises(ScaffoldError) as info:
        create(GAME, runner, project, tmp_path / "home")

    assert terminated.is_set()
    assert isinstance(info.value.cause, KeyboardInterrupt)
    assert done_at_rollback == [[True, True]]
    assert not any("playwright" in call for call in runner.calls)
    assert info.value.cleanup_status == "cleaned"
    assert list(project.iterdir()) == []


def test_web_with_playwright_installs_and_wires_e2e(tmp_path: Path) -> None:
    project = _project(tmp_path)
    runner = _create(replace(WEB, playwright=True), project)
    frontend_calls = [call for call in runner.calls if call.endswith(" | frontend")]
    assert frontend_calls == [NPM_INSTALL, PLAYWRIGHT_INSTALL]

    assert (project / "frontend/playwright.config.ts").is_file()
    spec = (project / "frontend/tests/web-smoke.spec.ts").read_text(encoding="utf-8")
    assert "/api/health" in spec
    assert "demo-app" in spec
    assert "__PROJECT_NAME__" not in spec

    package = (project / "frontend/package.json").read_text(encoding="utf-8")
    assert '"test:e2e": "playwright test",' in package
    assert f'"@playwright/test": "{VERSIONS["NPM_PLAYWRIGHT_TEST"]}",' in package
    assert "__" not in package

    vite = (project / "frontend/vite.config.ts").read_text(encoding="utf-8")
    assert 'include: ["src/**/*.{test,spec}.{ts,tsx}"]' in vite
    assert "__" not in vite

    eslint = (project / "frontend/eslint.config.js").read_text(encoding="utf-8")
    assert "playwright-report" in eslint
    assert "globals.node" in eslint
    assert "react-hooks/rules-of-hooks" in eslint
    assert "__" not in eslint

    gitignore = (project / ".gitignore").read_text(encoding="utf-8")
    assert "playwright-report/" in gitignore
    assert "test-results/" in gitignore
    assert "__GITIGNORE_PLAYWRIGHT__" not in gitignore

    readme = (project / "README.md").read_text(encoding="utf-8")
    assert "    npm --prefix frontend exec playwright install chromium\n" in readme

    ci = (project / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "actions/cache@v4" in ci
    assert "~/.cache/ms-playwright" in ci
    assert "playwright-${{ runner.os }}-${{ hashFiles('frontend/package-lock.json') }}" in ci
    assert "Install Playwright Chromium" in ci
    assert "npx playwright install --with-deps chromium" in ci
    assert "npx playwright install-deps chromium" in ci
    assert "npm run test" in ci
    assert "npm run test:e2e" in ci

    script_runner = normalize_lf(read_template(SCRIPT_RUNNER_TEMPLATE)).rstrip("\n")
    assert (project / "scripts/check.py").read_text(encoding="utf-8") == render(
        read_template("scripts/game/check.py"),
        {"SCRIPT_RUNNER": script_runner},
        source="scripts/game/check.py",
    )
    assert (project / "scripts/fix.py").read_text(encoding="utf-8") == render(
        read_template("scripts/game/fix.py"),
        {"SCRIPT_RUNNER": script_runner},
        source="scripts/game/fix.py",
    )


def test_game_without_playwright_omits_e2e(tmp_path: Path) -> None:
    project = _project(tmp_path)
    runner = _create(replace(GAME, playwright=False), project)
    frontend_calls = [call for call in runner.calls if call.endswith(" | frontend")]
    assert frontend_calls == [NPM_INSTALL]

    assert not (project / "frontend/playwright.config.ts").exists()
    assert not (project / "frontend/tests/game-smoke.spec.ts").exists()

    package = (project / "frontend/package.json").read_text(encoding="utf-8")
    assert "test:e2e" not in package
    assert "@playwright/test" not in package
    assert "__" not in package

    readme = (project / "README.md").read_text(encoding="utf-8")
    assert "playwright" not in readme

    ci = (project / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "actions/cache@v4" not in ci
    assert "~/.cache/ms-playwright" not in ci
    assert "Install Playwright Chromium" not in ci
    assert "test:e2e" not in ci

    gitignore = (project / ".gitignore").read_text(encoding="utf-8")
    assert "playwright-report/" not in gitignore
    assert "test-results/" not in gitignore
    assert "__GITIGNORE_PLAYWRIGHT__" not in gitignore

    eslint = (project / "frontend/eslint.config.js").read_text(encoding="utf-8")
    assert "playwright-report" not in eslint
    assert "globals.node" not in eslint
    assert "__" not in eslint


@pytest.mark.parametrize("profile", ["base", "desktop"])
@pytest.mark.parametrize("playwright", [True, False])
def test_playwright_flag_rejected_on_single_layout_profiles(
    tmp_path: Path, profile: str, playwright: bool
) -> None:
    project = _project(tmp_path)
    options = replace(BASE, profile=profile, playwright=playwright)
    with pytest.raises(SetupError, match="--playwright/--no-playwright"):
        create(options, FakeRunner(project), project, tmp_path / "home")


def test_dry_run_web_with_playwright_includes_chromium(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _project(tmp_path)
    create(replace(WEB, playwright=True, dry_run=True), FakeRunner(project), project, tmp_path)
    out = capsys.readouterr().out
    assert "  [frontend] npm exec playwright install chromium" in out
    assert "  [write] frontend/playwright.config.ts" in out
    assert "  [write] frontend/tests/web-smoke.spec.ts" in out


def test_skip_if_exists_preserves_existing_repo_files_base(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _project(tmp_path)
    (project / ".git").mkdir()
    (project / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (project / "LICENSE").write_text("MIT License\n", encoding="utf-8")
    (project / "README.md").write_text("# Existing Repo\n", encoding="utf-8")
    (project / ".gitignore").write_text("# custom ignore\nsecrets.txt\n", encoding="utf-8")
    (project / ".python-version").write_text("3.12.5\n", encoding="utf-8")

    _create(replace(BASE, skip_if_exists=True), project)

    assert not (project / MARKER_NAME).exists()
    assert (project / ".git" / "HEAD").read_text(encoding="utf-8") == "ref: refs/heads/main\n"
    assert (project / "LICENSE").read_text(encoding="utf-8") == "MIT License\n"
    assert (project / "README.md").read_text(encoding="utf-8") == "# Existing Repo\n"
    assert (project / ".gitignore").read_text(encoding="utf-8") == "# custom ignore\nsecrets.txt\n"
    assert (project / ".python-version").read_text(encoding="utf-8") == "3.12.5\n"

    pyproject = (project / "pyproject.toml").read_text(encoding="utf-8")
    assert pyproject.startswith('[project]\nname = "demo-app"\n')
    assert "[tool.ruff]\n" in pyproject
    assert "[tool.pyright]\n" in pyproject
    assert (project / "src/demo_app/__init__.py").read_text(encoding="utf-8") == (
        'def project_name() -> str:\n    return "demo-app"\n'
    )
    assert (project / "tests/test_smoke.py").is_file()
    assert (project / "scripts/check.py").is_file()

    out = capsys.readouterr().out
    assert "Skipping existing file: README.md" in out
    assert "Skipping existing file: .gitignore" in out
    assert "Skipping existing file: pyproject.toml" not in out
    assert "Skipping existing file: src/demo_app/__init__.py" not in out


def test_skip_if_exists_web_preserves_files_and_skips_git_init(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _project(tmp_path)
    (project / ".git").mkdir()
    (project / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (project / "LICENSE").write_text("Apache-2.0\n", encoding="utf-8")
    (project / "README.md").write_text("# Existing Web Repo\n", encoding="utf-8")
    (project / ".gitignore").write_text("*.log\n", encoding="utf-8")

    runner = _create(replace(WEB, skip_if_exists=True), project)

    assert "git init | ." not in runner.calls
    assert any("pre-commit install" in call for call in runner.calls)
    assert not (project / MARKER_NAME).exists()
    assert (project / ".git" / "HEAD").read_text(encoding="utf-8") == "ref: refs/heads/main\n"
    assert (project / "LICENSE").read_text(encoding="utf-8") == "Apache-2.0\n"
    assert (project / "README.md").read_text(encoding="utf-8") == "# Existing Web Repo\n"
    assert (project / ".gitignore").read_text(encoding="utf-8") == "*.log\n"
    assert (project / "backend/pyproject.toml").is_file()
    assert (project / "backend/src/demo_app_backend/__init__.py").is_file()
    assert (project / "frontend/package.json").is_file()

    out = capsys.readouterr().out
    assert "Skipping existing file: README.md" in out
    assert "Skipping existing file: .gitignore" in out


def test_skip_if_exists_still_rejects_home_non_dir_and_marker(tmp_path: Path) -> None:
    # HOME is still rejected.
    runner = FakeRunner(tmp_path)
    with pytest.raises(SetupError, match="Refusing to scaffold directly in HOME"):
        create(replace(BASE, skip_if_exists=True), runner, tmp_path, tmp_path)
    assert runner.calls == []

    # Non-directory target is still rejected.
    file_target = tmp_path / "not-a-dir"
    file_target.write_text("file\n", encoding="utf-8")
    with pytest.raises(SetupError, match="not a directory"):
        create(
            replace(BASE, target=file_target, skip_if_exists=True),
            FakeRunner(file_target),
            tmp_path,
            tmp_path / "home",
        )

    # Leftover incomplete marker is still rejected.
    project = _project(tmp_path)
    (project / MARKER_NAME).write_text('{"created": []}\n', encoding="utf-8")
    marker_runner = FakeRunner(project)
    with pytest.raises(SetupError, match=MARKER_NAME):
        create(replace(BASE, skip_if_exists=True), marker_runner, project, tmp_path / "home")
    assert marker_runner.calls == []


def test_dry_run_skip_if_exists_shows_skip_and_omits_git_init(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _project(tmp_path)
    (project / ".git").mkdir()
    (project / "README.md").write_text("# Keep me\n", encoding="utf-8")
    (project / ".gitignore").write_text("secret.env\n", encoding="utf-8")

    runner = _create(replace(BASE, dry_run=True, skip_if_exists=True), project)
    assert runner.calls == ["uv --version | ."]
    out = capsys.readouterr().out
    assert "  [skip] README.md" in out
    assert "  [skip] .gitignore" in out
    assert "  [append] pyproject.toml" in out
    assert "  [write] src/demo_app/__init__.py" in out
    assert (project / "README.md").read_text(encoding="utf-8") == "# Keep me\n"
    assert (project / ".gitignore").read_text(encoding="utf-8") == "secret.env\n"
    assert not (project / "pyproject.toml").exists()

    web_runner = _create(replace(WEB, dry_run=True, skip_if_exists=True), project)
    assert web_runner.calls == ["uv --version | .", "node --version | ."]
    web_out = capsys.readouterr().out
    assert "  [skip] README.md" in web_out
    assert "  [skip] .gitignore" in web_out
    assert "  [.] git init" not in web_out


@pytest.mark.parametrize("profile", ["base", "web"])
def test_skip_if_exists_rollback_on_failure_preserves_preexisting_files(
    tmp_path: Path, profile: str
) -> None:
    project = _project(tmp_path)
    (project / ".git").mkdir()
    (project / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (project / "LICENSE").write_text("MIT\n", encoding="utf-8")
    (project / "README.md").write_text("# Existing\n", encoding="utf-8")
    (project / ".gitignore").write_text("# user rules\n", encoding="utf-8")
    (project / "notes").mkdir()
    (project / "notes" / "todo.txt").write_text("keep me\n", encoding="utf-8")
    before = _snapshot_tree(project)

    fail_on = ("uv", "add") if profile == "base" else ("npm", "install")
    runner = FailingRunner(project, fail_on=fail_on, error=CommandError(list(fail_on), 1))
    with pytest.raises(ScaffoldError) as info:
        create(
            replace(BASE, profile=profile, skip_if_exists=True),
            runner,
            project,
            tmp_path / "home",
        )
    assert isinstance(info.value.cause, CommandError)
    assert info.value.cleanup_status == "cleaned"
    assert not (project / MARKER_NAME).exists()
    assert _snapshot_tree(project) == before


def test_rollback_tracker_is_preexisting_and_restore_backups(tmp_path: Path) -> None:
    project = _project(tmp_path)
    existing = project / "README.md"
    existing.write_text("original\n", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n", encoding="utf-8")

    tracker = RollbackTracker(project)
    tracker.start()
    tracker.backup(existing)

    new_file = project / "pyproject.toml"
    new_file.write_text("new\n", encoding="utf-8")
    existing.write_text("overwritten by uv init\n", encoding="utf-8")

    assert tracker.is_preexisting(existing) is True
    assert tracker.is_preexisting(new_file) is False
    assert tracker.is_preexisting(outside) is False

    tracker.restore_backups()
    assert existing.read_text(encoding="utf-8") == "original\n"
    assert new_file.read_text(encoding="utf-8") == "new\n"


def _symlink_or_skip(link: Path, target: Path, *, target_is_directory: bool = False) -> None:
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except OSError:
        pytest.skip("symlinks are not supported in this environment")


@pytest.mark.parametrize(
    ("rel_name", "kind"),
    [
        (".editorconfig", "file"),
        (".gitignore", "file"),
        (METADATA_FILE, "file"),
        (".editorconfig", "broken"),
        ("scripts", "dir"),
    ],
)
def test_force_rejects_symlinks_pointing_outside_root(
    tmp_path: Path, rel_name: str, kind: str
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    project = _project(tmp_path)

    canary_file = outside / "canary.txt"
    outside_dir = outside / "scripts_target"
    if kind == "file":
        canary_file.write_text("original canary\n", encoding="utf-8")
        _symlink_or_skip(project / rel_name, canary_file)
    elif kind == "broken":
        _symlink_or_skip(project / rel_name, canary_file)
    else:
        outside_dir.mkdir()
        _symlink_or_skip(project / rel_name, outside_dir, target_is_directory=True)

    options = replace(
        BASE,
        force=True,
        no_git=True,
        no_install_hooks=True,
        no_github_actions=True,
    )
    with pytest.raises(ScaffoldError) as info:
        create(options, FakeRunner(project), project, tmp_path / "home")

    assert isinstance(info.value.cause, UnsafePathError)
    assert info.value.cleanup_status == "cleaned"
    if kind == "file":
        assert canary_file.read_text(encoding="utf-8") == "original canary\n"
    elif kind == "broken":
        assert not canary_file.exists()
    else:
        assert list(outside_dir.iterdir()) == []


def test_write_metadata_rejects_symlink_pointing_outside_root(tmp_path: Path) -> None:
    outside = tmp_path / "metadata_canary.json"
    outside.write_text('{"canary": true}\n', encoding="utf-8")
    project = _project(tmp_path)
    _symlink_or_skip(project / METADATA_FILE, outside)

    with pytest.raises(UnsafePathError):
        write_metadata(project, PROFILES["base"], BASE, VERSIONS)
    assert outside.read_text(encoding="utf-8") == '{"canary": true}\n'


@pytest.mark.parametrize("profile", ["web", "game"])
@pytest.mark.parametrize("dangling", [False, True])
def test_split_skip_if_exists_rejects_backend_symlink(
    tmp_path: Path, profile: str, dangling: bool
) -> None:
    outside_backend = tmp_path / "outside_backend"
    if not dangling:
        outside_backend.mkdir()
    project = _project(tmp_path)
    _symlink_or_skip(project / "backend", outside_backend, target_is_directory=True)

    options = replace(
        BASE,
        profile=profile,
        skip_if_exists=True,
        no_git=True,
        no_install_hooks=True,
        no_github_actions=True,
        version_format="0.0.0",
    )
    runner = FakeRunner(project)
    with pytest.raises(ScaffoldError) as info:
        create(options, runner, project, tmp_path / "home")

    assert isinstance(info.value.cause, UnsafePathError)
    assert not any("uv init" in call for call in runner.calls)
    if dangling:
        assert not outside_backend.exists()
    else:
        assert list(outside_backend.iterdir()) == []


@pytest.mark.parametrize("dangling", [False, True])
def test_split_skip_if_exists_rejects_git_symlink(tmp_path: Path, dangling: bool) -> None:
    outside_git = tmp_path / "outside_git"
    if not dangling:
        outside_git.mkdir()
    project = _project(tmp_path)
    _symlink_or_skip(project / ".git", outside_git, target_is_directory=True)

    options = replace(
        BASE,
        profile="web",
        skip_if_exists=True,
        no_git=False,
        no_install_hooks=True,
        no_github_actions=True,
    )
    runner = FakeRunner(project)
    with pytest.raises(ScaffoldError) as info:
        create(options, runner, project, tmp_path / "home")

    assert isinstance(info.value.cause, UnsafePathError)
    assert not any("uv init" in call for call in runner.calls)
    assert not any("git init" in call for call in runner.calls)
    if dangling:
        assert not outside_git.exists()
    else:
        assert list(outside_git.iterdir()) == []


@pytest.mark.parametrize("dangling", [False, True])
def test_install_frontend_rejects_frontend_symlink(tmp_path: Path, dangling: bool) -> None:
    outside_frontend = tmp_path / "outside_frontend"
    if not dangling:
        outside_frontend.mkdir()
    project = _project(tmp_path)
    _symlink_or_skip(project / "frontend", outside_frontend, target_is_directory=True)

    runner = FakeRunner(project)
    split = reposeed.create._SplitContext(
        prefix="frontend",
        cancel=threading.Event(),
        output_lock=threading.Lock(),
    )
    with pytest.raises(UnsafePathError):
        reposeed.create._install_frontend(
            PROFILES["web"],
            runner,
            project,
            playwright=False,
            split=split,
        )

    assert runner.calls == []
    if dangling:
        assert not outside_frontend.exists()
    else:
        assert list(outside_frontend.iterdir()) == []


def test_set_initial_pyproject_version_rejects_symlink_before_reading(tmp_path: Path) -> None:
    outside = tmp_path / "outside_pyproject.toml"
    outside.write_text('[project]\nname = "x"\nversion = "0.1.0"\n', encoding="utf-8")
    project = _project(tmp_path)
    pyproject = project / "pyproject.toml"
    _symlink_or_skip(pyproject, outside)

    with pytest.raises(UnsafePathError):
        reposeed.create._set_initial_pyproject_version(pyproject, "0.0.0", root=project)

    assert 'version = "0.1.0"' in outside.read_text(encoding="utf-8")


def test_split_create_allows_symlinked_root_ancestor(tmp_path: Path) -> None:
    real_parent = tmp_path / "real_parent"
    real_parent.mkdir()
    link_parent = tmp_path / "link_parent"
    _symlink_or_skip(link_parent, real_parent, target_is_directory=True)

    project = link_parent / "project"
    project.mkdir()
    _create(replace(BASE, profile="web", no_install_hooks=True), project)

    assert (project / "backend" / "pyproject.toml").is_file()
    assert (project / "frontend" / "package.json").is_file()


@pytest.mark.parametrize("docker", [True, False])
def test_desktop_rejects_docker_flags(tmp_path: Path, docker: bool) -> None:
    project = _project(tmp_path)
    runner = FakeRunner(project)
    with pytest.raises(SetupError, match="--docker/--no-docker"):
        create(replace(DESKTOP, docker=docker), runner, project, tmp_path / "home")
    assert runner.calls == []
    assert list(project.iterdir()) == []


def test_base_docker_files(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _create(replace(BASE, docker=True), project)

    dockerfile = (project / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM python:3.12-slim AS builder" in dockerfile
    assert f"COPY --from=ghcr.io/astral-sh/uv:{VERSIONS['DOCKER_UV']} /uv /uvx /bin/" in dockerfile
    assert "uv sync --locked --no-install-project --no-dev" in dockerfile
    assert "COPY README.md ./" in dockerfile
    assert "uv sync --locked --no-dev --no-editable" in dockerfile
    assert "FROM python:3.12-slim AS runtime" in dockerfile
    assert "USER app" in dockerfile
    assert 'CMD ["python", "-m", "demo_app"]' in dockerfile
    assert "__" not in dockerfile

    dockerignore = (project / ".dockerignore").read_text(encoding="utf-8")
    assert ".venv" in dockerignore
    assert ".env" in dockerignore
    assert "README.md" not in dockerignore.splitlines()

    ci = (project / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "  docker:\n" in ci
    assert "docker build ." in ci
    assert "__" not in ci

    readme = (project / "README.md").read_text(encoding="utf-8")
    assert "## Docker" in readme
    assert "docker build -t demo-app ." in readme
    assert "docker run --rm demo-app" in readme
    assert "__" not in readme


def test_base_docker_unparseable_python_falls_back_to_3_12(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _create(replace(BASE, python="latest", docker=True), project)
    dockerfile = (project / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM python:3.12-slim AS builder" in dockerfile
    assert "FROM python:3.12-slim AS runtime" in dockerfile
    assert "latest" not in dockerfile


@pytest.mark.parametrize(
    ("profile", "test_file"), [("web", "test_health.py"), ("game", "test_game_api.py")]
)
def test_web_and_game_docker_files(tmp_path: Path, profile: str, test_file: str) -> None:
    project = _project(tmp_path)
    _create(replace(BASE, profile=profile, docker=True), project)

    dockerfile = (project / "Dockerfile").read_text(encoding="utf-8")
    assert f"FROM node:{VERSIONS['DOCKER_NODE']}-slim AS frontend-builder" in dockerfile
    assert "FROM python:3.12-slim AS backend-builder" in dockerfile
    assert f"COPY --from=ghcr.io/astral-sh/uv:{VERSIONS['DOCKER_UV']} /uv /uvx /bin/" in dockerfile
    assert "uv sync --locked --no-dev --no-editable" in dockerfile
    assert "FROM python:3.12-slim AS runtime" in dockerfile
    assert "STATIC_DIR=/app/static" in dockerfile
    assert "USER app" in dockerfile
    assert "EXPOSE 8000" in dockerfile
    assert "HEALTHCHECK" in dockerfile
    assert "urllib.request.urlopen('http://127.0.0.1:8000/api/health'" in dockerfile
    assert (
        'CMD ["uvicorn", "demo_app_backend.main:app", "--host", "0.0.0.0", "--port", "8000"]'
        in dockerfile
    )
    assert "__" not in dockerfile

    dockerignore = (project / ".dockerignore").read_text(encoding="utf-8")
    assert "frontend/node_modules" in dockerignore
    assert "backend/.venv" in dockerignore
    assert "!backend/README.md" in dockerignore

    config = (project / "backend/src/demo_app_backend/config.py").read_text(encoding="utf-8")
    assert "static_dir: str | None = None" in config
    assert "__" not in config

    main_py = (project / "backend/src/demo_app_backend/main.py").read_text(encoding="utf-8")
    assert "def resolve_static_file(" in main_py
    assert "include_in_schema=False" in main_py
    assert "__" not in main_py

    test_py = (project / "backend/tests" / test_file).read_text(encoding="utf-8")
    assert "resolve_static_file" in test_py
    assert "test_resolve_static_file_serves_assets_and_spa_fallback" in test_py
    assert "test_resolve_static_file_rejects_unknown_api_and_missing_index" in test_py
    assert "__" not in test_py

    ci = (project / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "  docker:\n" in ci
    assert "docker build ." in ci
    assert "__" not in ci

    readme = (project / "README.md").read_text(encoding="utf-8")
    assert "## Docker" in readme
    assert "docker build -t demo-app ." in readme
    assert "docker run --rm -p 8000:8000 demo-app" in readme
    assert "__" not in readme


def test_docker_respects_no_github_actions(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _create(replace(BASE, docker=True, no_github_actions=True), project)
    assert (project / "Dockerfile").is_file()
    assert (project / ".dockerignore").is_file()
    assert not (project / ".github").exists()


def _populate_existing_repo(project: Path, *, depth: int = 2, files_per_dir: int = 2) -> None:
    """Populate ``project`` with unrelated trees that must never be walked or modified."""
    trees = ("src", "tests", "docs", ".git/objects", "node_modules", ".venv")
    for subtree in trees:
        current = project / subtree
        for level in range(depth):
            current = current / f"lvl_{level}"
            current.mkdir(parents=True, exist_ok=True)
            for idx in range(files_per_dir):
                (current / f"existing_{idx}.txt").write_text(
                    f"{subtree}:{level}:{idx}\n", encoding="utf-8"
                )
    hooks = project / ".git" / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    (hooks / "pre-commit.sample").write_text("# sample\n", encoding="utf-8")
    (project / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (project / "README.md").write_text("# Existing Repo\n", encoding="utf-8")
    (project / ".gitignore").write_text("# user rules\n", encoding="utf-8")
    (project / "LICENSE").write_text("MIT\n", encoding="utf-8")


class _HookFailingRunner(FailingRunner):
    """FailingRunner that creates a git hook file before failing on pre-commit."""

    def run(self, command: Sequence[str], cwd: Path) -> None:
        if tuple(command[: len(self.fail_on)]) == self.fail_on and "pre-commit" in command:
            hooks_dir = self.root / ".git" / "hooks"
            hooks_dir.mkdir(parents=True, exist_ok=True)
            (hooks_dir / "pre-commit").write_text("#!/bin/sh\n", encoding="utf-8")
            (hooks_dir / "pre-push").write_text("#!/bin/sh\n", encoding="utf-8")
        super().run(command, cwd)


@pytest.mark.parametrize(
    ("profile", "fail_on"),
    [
        ("base", ("uv", "init")),
        ("base", ("uv", "add")),
        ("web", ("npm", "install")),
        ("base", ("uv", "run", "pre-commit")),
        ("web", ("uv", "--project", "backend", "run", "pre-commit")),
    ],
    ids=[
        "init_python",
        "install_backend",
        "install_frontend",
        "install_hooks_single",
        "install_hooks_split",
    ],
)
def test_rollback_in_prepopulated_repo_at_command_phases(
    tmp_path: Path, profile: str, fail_on: tuple[str, ...]
) -> None:
    project = _project(tmp_path)
    _populate_existing_repo(project)
    before = _snapshot_tree(project)

    runner = _HookFailingRunner(
        project,
        fail_on=fail_on,
        error=CommandError(list(fail_on), 1),
        create_before_fail=True,
    )
    with pytest.raises(ScaffoldError) as info:
        create(
            replace(BASE, profile=profile, skip_if_exists=True),
            runner,
            project,
            tmp_path / "home",
        )

    assert isinstance(info.value.cause, CommandError)
    assert info.value.cleanup_status == "cleaned"
    assert not (project / MARKER_NAME).exists()
    assert _snapshot_tree(project) == before


def test_rollback_in_prepopulated_repo_on_write_files_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path)
    _populate_existing_repo(project)
    before = _snapshot_tree(project)

    real_write = reposeed.create.write_file
    calls = 0

    def flaky_write(path: Path, text: str, *, root: Path | None = None) -> None:
        nonlocal calls
        calls += 1
        if calls == 4:
            raise OSError("disk full")
        real_write(path, text, root=root)

    monkeypatch.setattr(reposeed.create, "write_file", flaky_write)
    with pytest.raises(ScaffoldError) as info:
        create(
            replace(BASE, skip_if_exists=True),
            FakeRunner(project),
            project,
            tmp_path / "home",
        )

    assert isinstance(info.value.cause, OSError)
    assert info.value.cleanup_status == "cleaned"
    assert not (project / MARKER_NAME).exists()
    assert _snapshot_tree(project) == before


@pytest.mark.parametrize("profile", ["base", "web"])
def test_in_place_create_scandir_count_constant_as_preexisting_repo_grows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, profile: str
) -> None:
    real_scandir = os.scandir

    def run_and_measure(name: str, *, depth: int, files_per_dir: int) -> tuple[int, list[Path]]:
        project = tmp_path / name
        project.mkdir()
        _populate_existing_repo(project, depth=depth, files_per_dir=files_per_dir)
        scanned: list[Path] = []

        def tracking_scandir(path: str | os.PathLike[str] = ".") -> object:
            scanned.append(Path(path))
            return real_scandir(os.fspath(path))

        monkeypatch.setattr(reposeed.rollback.os, "scandir", tracking_scandir)
        _create(replace(BASE, profile=profile, skip_if_exists=True), project)
        return len(scanned), [p.relative_to(project) for p in scanned]

    small_count, small_paths = run_and_measure("small", depth=2, files_per_dir=2)
    large_count, large_paths = run_and_measure("large", depth=6, files_per_dir=15)

    assert small_count == large_count
    forbidden = {"src", "tests", "docs", "objects", "node_modules", ".venv"}
    for rel in (*small_paths, *large_paths):
        assert not (set(rel.parts) & forbidden), f"Unexpectedly scanned {rel}"
