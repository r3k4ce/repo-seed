import sys
from pathlib import Path

import pytest

import reposeed.create
from reposeed.cli import INCOMPLETE, ROLLED_BACK, Options, main, parse_args
from reposeed.profiles import PROFILES
from reposeed.render import TemplateError
from reposeed.rollback import MARKER_NAME
from reposeed.tools import CommandError, SetupError
from reposeed.versions import VersionsError


def test_parse_args_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "My App"
    folder.mkdir()
    monkeypatch.chdir(folder)
    assert parse_args([]) == Options(
        name="My App",
        python="3.12",
        type_mode="standard",
        profile="base",
        no_git=False,
        no_install_hooks=False,
        no_github_actions=False,
        force=False,
    )


def test_parse_args_all_options() -> None:
    options = parse_args(
        [
            "--name",
            "demo",
            "--python",
            "3.13",
            "--type-mode",
            "strict",
            "--profile",
            "desktop",
            "--no-git",
            "--no-install-hooks",
            "--no-github-actions",
            "--force",
        ]
    )
    assert options == Options("demo", "3.13", "strict", "desktop", True, True, True, True)


@pytest.mark.parametrize("profile", list(PROFILES))
def test_parse_args_profiles(profile: str) -> None:
    assert parse_args(["--profile", profile]).profile == profile


@pytest.mark.parametrize(
    "argv",
    [
        ["--profile", "nope"],
        ["--type-mode", "loose"],
        ["-Profile", "web"],
        ["--bogus"],
        ["--prof", "web"],
    ],
)
def test_parse_args_rejects_invalid(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as info:
        parse_args(argv)
    assert info.value.code == 2


def test_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as info:
        parse_args(["--version"])
    assert info.value.code == 0
    assert capsys.readouterr().out.strip() == "reposeed 0.2.0"


def test_help_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as info:
        parse_args(["-h"])
    assert info.value.code == 0
    out = capsys.readouterr().out
    assert "--no-github-actions" in out
    assert "--force" in out
    assert "--profile {base,desktop,web,game}" in out


def test_main_success(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Options] = []

    def fake_create(options: Options, runner: object, cwd: Path, home: Path) -> None:
        seen.append(options)
        assert cwd == Path.cwd()
        assert home == Path.home()

    monkeypatch.setattr(reposeed.create, "create", fake_create)
    assert main(["--name", "demo"]) == 0
    assert seen[0].name == "demo"


@pytest.mark.parametrize(
    ("error", "code", "message"),
    [
        (SetupError("uv was not found on PATH."), 1, "error: uv was not found on PATH.\n"),
        (VersionsError("bad line"), 1, "error: bad line\n"),
        (TemplateError("unfilled __X__"), 1, "error: unfilled __X__\n"),
        (
            CommandError(["uv", "add", "--dev", "pytest==9.1.1"], 7),
            7,
            f"error: 'uv add --dev pytest==9.1.1' failed with exit code 7\n{ROLLED_BACK}\n",
        ),
    ],
)
def test_main_maps_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: Exception,
    code: int,
    message: str,
) -> None:
    def failing_create(options: Options, runner: object, cwd: Path, home: Path) -> None:
        raise error

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(reposeed.create, "create", failing_create)
    assert main([]) == code
    captured = capsys.readouterr()
    assert captured.err == message
    assert captured.out == ""
    assert "Traceback" not in captured.err


@pytest.mark.parametrize(
    ("error", "code", "message"),
    [
        (KeyboardInterrupt(), 130, f"{ROLLED_BACK}\n"),
        (
            FileNotFoundError(2, "No such file or directory", "frontend"),
            1,
            f"error: [Errno 2] No such file or directory: 'frontend'\n{ROLLED_BACK}\n",
        ),
        (
            PermissionError(13, "Permission denied"),
            1,
            f"error: [Errno 13] Permission denied\n{ROLLED_BACK}\n",
        ),
    ],
    ids=["interrupt", "missing-file", "permission"],
)
def test_main_maps_interrupt_and_os_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: BaseException,
    code: int,
    message: str,
) -> None:
    def failing_create(options: Options, runner: object, cwd: Path, home: Path) -> None:
        raise error

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(reposeed.create, "create", failing_create)
    assert main([]) == code
    captured = capsys.readouterr()
    assert captured.err == message
    assert captured.out == ""


@pytest.mark.parametrize(
    ("error", "code", "prefix"),
    [
        (
            CommandError(["npm", "install"], 5),
            5,
            "error: 'npm install' failed with exit code 5\n",
        ),
        (KeyboardInterrupt(), 130, ""),
        (
            PermissionError(13, "Permission denied"),
            1,
            "error: [Errno 13] Permission denied\n",
        ),
    ],
    ids=["command", "interrupt", "oserror"],
)
def test_main_reports_incomplete_only_when_cleanup_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: BaseException,
    code: int,
    prefix: str,
) -> None:
    def failing_create_leaving_marker(
        options: Options, runner: object, cwd: Path, home: Path
    ) -> None:
        (cwd / MARKER_NAME).write_text('{"created": ["pyproject.toml"]}\n', encoding="utf-8")
        raise error

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(reposeed.create, "create", failing_create_leaving_marker)
    assert main([]) == code
    captured = capsys.readouterr()
    assert captured.err == f"{prefix}{INCOMPLETE}\n"
    assert "--force" in captured.err
    assert ROLLED_BACK not in captured.err
    assert captured.out == ""


@pytest.mark.skipif(sys.platform == "win32", reason="Windows cannot delete the current folder")
@pytest.mark.parametrize("argv", [[], ["--name", "demo"]])
def test_main_reports_missing_working_folder(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
) -> None:
    def unexpected_create(options: Options, runner: object, cwd: Path, home: Path) -> None:
        raise AssertionError("create must not run")

    monkeypatch.setattr(reposeed.create, "create", unexpected_create)
    folder = tmp_path / "gone"
    folder.mkdir()
    monkeypatch.chdir(folder)
    folder.rmdir()
    assert main(argv) == 1
    captured = capsys.readouterr()
    assert captured.err.startswith("error: [Errno 2] ")
    assert captured.err.count("\n") == 1
    assert INCOMPLETE not in captured.err
    assert ROLLED_BACK not in captured.err
    assert captured.out == ""
