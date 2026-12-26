import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from reposeed.cli import Options, main, parse_args
from reposeed.create import create
from reposeed.link import (
    LinkError,
    LinkOverrides,
    _parse_pyproject_fallback,
    detect_options,
    parse_pyproject_toml,
)
from reposeed.metadata import METADATA_FILE, load_metadata
from reposeed.profiles import PROFILES
from tests.fakes import FakeRunner


def _set_tty(monkeypatch: pytest.MonkeyPatch, *, stdin: bool, stdout: bool) -> None:
    monkeypatch.setattr(sys.stdin, "isatty", lambda: stdin)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: stdout)


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _snapshot_tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_help_mentions_link_subcommand(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as info:
        parse_args(["-h"])
    assert info.value.code == 0
    assert "reposeed link [PATH]" in capsys.readouterr().out


def test_link_help_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as info:
        main(["link", "-h"])
    assert info.value.code == 0
    out = capsys.readouterr().out
    assert "--profile" in out
    assert "--dry-run" in out
    assert "--force" in out
    assert "--no-input" in out


def test_fallback_toml_parser_extracts_fields_and_ignores_array_tables() -> None:
    sample = """
# Top comment
[project]
name = "my-desktop-app" # inline comment
version = '0.0'
requires-python = ">=3.11"
dependencies = [
    "python-dotenv==1.1.0",  # comment with # hash
    'PySide6==6.9.0',
    "some-pkg # not a comment",
]

[tool.ruff]
target-version = "py311"

[tool.pyright]
typeCheckingMode = "standard"
pythonVersion = "3.11"

[[tool.pyright.executionEnvironments]]
root = "tests"
typeCheckingMode = "off"
"""
    fallback = _parse_pyproject_fallback(sample)
    parsed = parse_pyproject_toml(sample)

    for result in (fallback, parsed):
        project = result["project"]
        assert isinstance(project, dict)
        assert project["name"] == "my-desktop-app"
        assert project["version"] == "0.0"
        assert project["requires-python"] == ">=3.11"
        assert project["dependencies"] == [
            "python-dotenv==1.1.0",
            "PySide6==6.9.0",
            "some-pkg # not a comment",
        ]
        tool = result["tool"]
        assert isinstance(tool, dict)
        pyright = tool["pyright"]
        assert isinstance(pyright, dict)
        assert pyright["typeCheckingMode"] == "standard"
        assert pyright["pythonVersion"] == "3.11"
        ruff = tool["ruff"]
        assert isinstance(ruff, dict)
        assert ruff["target-version"] == "py311"


def test_detect_base_empty_directory_uses_defaults(tmp_path: Path) -> None:
    repo = tmp_path / "plain-folder"
    repo.mkdir()
    options = detect_options(repo)
    assert options == Options(
        name="plain-folder",
        python="3.12",
        type_mode="strict",
        profile="base",
        no_git=True,
        no_install_hooks=True,
        no_github_actions=True,
        playwright=None,
        version_format="0.0.0",
        docker=None,
    )


def test_detect_base_from_pyproject_and_markers(tmp_path: Path) -> None:
    repo = tmp_path / "folder-name"
    repo.mkdir()
    (repo / ".git").mkdir()
    _write(repo / ".pre-commit-config.yaml", "repos: []\n")
    _write(repo / ".github" / "workflows" / "ci.yml", "name: ci\n")
    _write(repo / ".python-version", "3.13.1\n")
    _write(repo / "Dockerfile", "FROM python:3.13-slim\n")
    _write(
        repo / "pyproject.toml",
        '[project]\nname = "custom-base"\nversion = "0.0"\n'
        'requires-python = ">=3.11"\n\n'
        '[tool.pyright]\ntypeCheckingMode = "basic"\npythonVersion = "3.11"\n',
    )

    options = detect_options(repo)
    assert options == Options(
        name="custom-base",
        python="3.13.1",
        type_mode="basic",
        profile="base",
        no_git=False,
        no_install_hooks=False,
        no_github_actions=False,
        playwright=None,
        version_format="0.0",
        docker=True,
    )


def test_detect_desktop_via_pyside6_dependency(tmp_path: Path) -> None:
    repo = tmp_path / "qt-app"
    repo.mkdir()
    _write(
        repo / "pyproject.toml",
        '[project]\nname = "qt-app"\ndependencies = ["python-dotenv==1.0.1", "PySide6>=6.7"]\n',
    )
    options = detect_options(repo)
    assert options.profile == "desktop"
    assert options.playwright is None
    assert options.docker is None


def test_detect_desktop_via_main_window_marker(tmp_path: Path) -> None:
    repo = tmp_path / "qt-marker"
    repo.mkdir()
    _write(repo / "src" / "qt_marker" / "ui" / "main_window.py", "class MainWindow: pass\n")
    options = detect_options(repo)
    assert options.profile == "desktop"


def test_detect_web_strips_backend_suffix_and_detects_playwright(tmp_path: Path) -> None:
    repo = tmp_path / "web-folder"
    (repo / "backend").mkdir(parents=True)
    (repo / "frontend").mkdir(parents=True)
    _write(
        repo / "backend" / "pyproject.toml",
        '[project]\nname = "my-web-backend"\nrequires-python = ">=3.13"\n'
        '[tool.pyright]\ntypeCheckingMode = "standard"\n',
    )
    _write(
        repo / "frontend" / "package.json",
        json.dumps({"name": "my-web-frontend", "dependencies": {"react": "19.0.0"}}),
    )

    without_pw = detect_options(repo)
    assert without_pw.profile == "web"
    assert without_pw.name == "my-web"
    assert without_pw.python == "3.13"
    assert without_pw.type_mode == "standard"
    assert without_pw.playwright is False

    _write(repo / "frontend" / "playwright.config.ts", "export default {};\n")
    with_pw_config = detect_options(repo)
    assert with_pw_config.playwright is True

    (repo / "frontend" / "playwright.config.ts").unlink()
    _write(
        repo / "frontend" / "package.json",
        json.dumps(
            {
                "name": "my-web-frontend",
                "devDependencies": {"@playwright/test": "1.63.0"},
            }
        ),
    )
    with_pw_dep = detect_options(repo)
    assert with_pw_dep.playwright is True


def test_detect_game_via_phaser_and_via_scene_file(tmp_path: Path) -> None:
    phaser_repo = tmp_path / "phaser-game"
    (phaser_repo / "backend").mkdir(parents=True)
    (phaser_repo / "frontend").mkdir(parents=True)
    _write(
        phaser_repo / "frontend" / "package.json",
        json.dumps({"dependencies": {"phaser": "4.2.1"}}),
    )
    assert detect_options(phaser_repo).profile == "game"

    scene_repo = tmp_path / "scene-game"
    (scene_repo / "backend").mkdir(parents=True)
    _write(scene_repo / "frontend" / "src" / "game" / "GameScene.ts", "export class GameScene {}\n")
    assert detect_options(scene_repo).profile == "game"


def test_detect_python_fallback_chain_and_malformed_files(tmp_path: Path) -> None:
    ruff_repo = tmp_path / "ruff-only"
    ruff_repo.mkdir()
    _write(ruff_repo / "pyproject.toml", '[tool.ruff]\ntarget-version = "py311"\n')
    assert detect_options(ruff_repo).python == "3.11"

    broken_repo = tmp_path / "broken"
    (broken_repo / "backend").mkdir(parents=True)
    (broken_repo / "frontend").mkdir(parents=True)
    _write(broken_repo / "backend" / "pyproject.toml", "[project\nnot valid toml")
    _write(broken_repo / "frontend" / "package.json", "{not valid json")
    detected = detect_options(broken_repo)
    assert detected.profile == "web"
    assert detected.name == "broken"
    assert detected.python == "3.12"
    assert detected.type_mode == "strict"


def test_detect_options_rejects_invalid_python_override(tmp_path: Path) -> None:
    with pytest.raises(LinkError, match="Invalid Python version"):
        detect_options(tmp_path, LinkOverrides(python="not-a-version"))


def test_cli_link_overrides_and_dry_run(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = tmp_path / "existing-repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    _write(repo / ".pre-commit-config.yaml", "repos: []\n")
    _write(repo / ".github" / "workflows" / "ci.yml", "name: ci\n")

    code = main(
        [
            "link",
            str(repo),
            "--dry-run",
            "--profile",
            "web",
            "--name",
            "override-app",
            "--python",
            "3.13",
            "--type-mode",
            "standard",
            "--no-git",
            "--no-install-hooks",
            "--no-github-actions",
            "--playwright",
            "--docker",
            "--version-format",
            "0.0",
        ]
    )
    assert code == 0
    assert not (repo / METADATA_FILE).exists()

    payload = json.loads(capsys.readouterr().out)
    assert payload["profile"] == "web"
    assert payload["options"] == {
        "docker": True,
        "name": "override-app",
        "no_git": True,
        "no_github_actions": True,
        "no_install_hooks": True,
        "playwright": True,
        "python": "3.13",
        "type_mode": "standard",
        "version_format": "0.0",
    }


def test_cli_link_refuses_overwrite_without_force_and_replaces_with_force(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "linked-repo"
    repo.mkdir()
    metadata_path = repo / METADATA_FILE
    metadata_path.write_text('{"custom": true}\n', encoding="utf-8")

    # Even in an interactive TTY, existing metadata must fail immediately without prompting.
    _set_tty(monkeypatch, stdin=True, stdout=True)
    monkeypatch.setattr(
        "builtins.input", lambda _p="": (_ for _ in ()).throw(AssertionError("must not prompt"))
    )

    code = main(["link", str(repo)])
    assert code == 2
    err = capsys.readouterr().err
    assert "--force" in err
    assert metadata_path.read_text(encoding="utf-8") == '{"custom": true}\n'

    code_force = main(["link", str(repo), "--force", "--no-input", "--name", "replaced"])
    assert code_force == 0
    loaded = load_metadata(repo)
    assert loaded.options.name == "replaced"


def test_cli_link_rejects_missing_and_non_directory_paths(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    missing = tmp_path / "does-not-exist"
    assert main(["link", str(missing), "--no-input"]) == 2
    assert "Directory does not exist" in capsys.readouterr().err

    file_path = tmp_path / "file.txt"
    file_path.write_text("hello", encoding="utf-8")
    assert main(["link", str(file_path), "--no-input"]) == 2
    assert "Not a directory" in capsys.readouterr().err


def test_cli_link_interactive_confirm_abort_and_edit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _set_tty(monkeypatch, stdin=True, stdout=True)

    # 1. Accept defaults on Enter
    repo_accept = tmp_path / "accept-repo"
    repo_accept.mkdir()
    answers_accept = iter(["invalid", ""])
    monkeypatch.setattr("builtins.input", lambda _p="": next(answers_accept))
    assert main(["link", str(repo_accept)]) == 0
    out = capsys.readouterr().out
    assert "Detected settings:" in out
    assert "Next: reposeed check" in out
    assert load_metadata(repo_accept).options.name == "accept-repo"

    # 2. Decline with 'n'
    repo_abort = tmp_path / "abort-repo"
    repo_abort.mkdir()
    monkeypatch.setattr("builtins.input", lambda _p="": "n")
    assert main(["link", str(repo_abort)]) == 130
    assert "Aborted." in capsys.readouterr().out
    assert not (repo_abort / METADATA_FILE).exists()

    # 3. Edit with 'e'
    repo_edit = tmp_path / "edit-repo"
    repo_edit.mkdir()
    answers_edit = iter(
        [
            "e",  # enter edit mode
            "desktop",  # profile
            "edited-name",  # project name
            "3.13",  # python version
            "standard",  # pyright type mode
            "0.0",  # version format
            "y",  # git
            "y",  # pre-commit
            "y",  # github actions
            "y",  # confirm write
        ]
    )
    monkeypatch.setattr("builtins.input", lambda _p="": next(answers_edit))
    assert main(["link", str(repo_edit)]) == 0
    meta = load_metadata(repo_edit)
    assert meta.profile == "desktop"
    assert meta.options.name == "edited-name"
    assert meta.options.python == "3.13"
    assert meta.options.type_mode == "standard"
    assert meta.options.version_format == "0.0"
    assert meta.options.no_git is False
    assert meta.options.no_install_hooks is False
    assert meta.options.no_github_actions is False


@pytest.mark.parametrize("flag", ["--no-input", "--defaults", "--dry-run"])
def test_cli_link_tty_bypass_flags_skip_prompts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    flag: str,
) -> None:
    repo = tmp_path / f"bypass-{flag.lstrip('-')}"
    repo.mkdir()
    _set_tty(monkeypatch, stdin=True, stdout=True)
    monkeypatch.setattr(
        "builtins.input", lambda _p="": (_ for _ in ()).throw(AssertionError("must not prompt"))
    )
    assert main(["link", str(repo), flag]) == 0


@pytest.mark.parametrize("error", [KeyboardInterrupt(), EOFError()], ids=["sigint", "eof"])
def test_cli_link_tty_cancel_returns_130(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: BaseException,
) -> None:
    repo = tmp_path / "cancel-repo"
    repo.mkdir()
    _set_tty(monkeypatch, stdin=True, stdout=True)
    monkeypatch.setattr("builtins.input", lambda _p="": (_ for _ in ()).throw(error))
    assert main(["link", str(repo)]) == 130
    assert not (repo / METADATA_FILE).exists()


@pytest.mark.parametrize("profile", list(PROFILES))
def test_link_adopted_scaffold_passes_check_and_diff_without_modifying_other_files(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    profile: str,
) -> None:
    project = tmp_path / f"demo-{profile}"
    project.mkdir()
    options = replace(
        Options(
            name="demo-app",
            python="3.12",
            type_mode="strict",
            profile=profile,
            no_git=True,
            no_install_hooks=True,
            no_github_actions=False,
        )
    )
    create(options, FakeRunner(project), project, tmp_path / "home")
    (project / METADATA_FILE).unlink()
    before_files = _snapshot_tree(project)

    assert main(["link", str(project), "--no-input"]) == 0
    capsys.readouterr()

    after_files = _snapshot_tree(project)
    assert METADATA_FILE in after_files
    after_without_meta = {k: v for k, v in after_files.items() if k != METADATA_FILE}
    assert after_without_meta == before_files

    loaded = load_metadata(project)
    assert loaded.profile == profile
    assert loaded.options.name == "demo-app"

    assert main(["check", str(project)]) == 0
    assert "No drift detected." in capsys.readouterr().out

    assert main(["diff", str(project)]) == 0
    assert capsys.readouterr().err == ""
