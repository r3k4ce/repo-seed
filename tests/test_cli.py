import sys
from pathlib import Path

import pytest

import reposeed.create
from reposeed.cli import Options, _is_interactive, main, parse_args
from reposeed.profiles import PROFILES
from reposeed.render import TemplateError
from reposeed.tools import CommandError, SetupError
from reposeed.versions import VersionsError

INCOMPLETE = "The project folder is incomplete; delete it and run reposeed again."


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
        ]
    )
    assert options == Options("demo", "3.13", "strict", "desktop", True, True, True)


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
            f"error: 'uv add --dev pytest==9.1.1' failed with exit code 7\n{INCOMPLETE}\n",
        ),
    ],
)
def test_main_maps_errors(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: Exception,
    code: int,
    message: str,
) -> None:
    def failing_create(options: Options, runner: object, cwd: Path, home: Path) -> None:
        raise error

    monkeypatch.setattr(reposeed.create, "create", failing_create)
    assert main([]) == code
    captured = capsys.readouterr()
    assert captured.err == message
    assert captured.out == ""
    assert "Traceback" not in captured.err


@pytest.mark.parametrize(
    ("error", "code", "message"),
    [
        (KeyboardInterrupt(), 130, f"{INCOMPLETE}\n"),
        (
            FileNotFoundError(2, "No such file or directory", "frontend"),
            1,
            f"error: [Errno 2] No such file or directory: 'frontend'\n{INCOMPLETE}\n",
        ),
        (
            PermissionError(13, "Permission denied"),
            1,
            f"error: [Errno 13] Permission denied\n{INCOMPLETE}\n",
        ),
    ],
    ids=["interrupt", "missing-file", "permission"],
)
def test_main_maps_interrupt_and_os_errors(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: BaseException,
    code: int,
    message: str,
) -> None:
    def failing_create(options: Options, runner: object, cwd: Path, home: Path) -> None:
        raise error

    monkeypatch.setattr(reposeed.create, "create", failing_create)
    assert main([]) == code
    captured = capsys.readouterr()
    assert captured.err == message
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
    assert captured.out == ""


def _set_tty(monkeypatch: pytest.MonkeyPatch, *, stdin: bool, stdout: bool) -> None:
    monkeypatch.setattr(sys.stdin, "isatty", lambda: stdin)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: stdout)


@pytest.mark.parametrize(
    ("stdin_tty", "stdout_tty", "expected"),
    [
        (True, True, True),
        (True, False, False),
        (False, True, False),
        (False, False, False),
    ],
)
def test_is_interactive(
    monkeypatch: pytest.MonkeyPatch,
    stdin_tty: bool,
    stdout_tty: bool,
    expected: bool,
) -> None:
    _set_tty(monkeypatch, stdin=stdin_tty, stdout=stdout_tty)
    assert _is_interactive() is expected


@pytest.mark.parametrize("flag", ["--defaults", "--no-input"])
def test_parse_args_bypass_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flag: str
) -> None:
    folder = tmp_path / "demo"
    folder.mkdir()
    monkeypatch.chdir(folder)
    assert parse_args([flag]) == Options(
        name="demo",
        python="3.12",
        type_mode="standard",
        profile="base",
        no_git=False,
        no_install_hooks=False,
        no_github_actions=False,
    )


def test_help_lists_non_interactive_flags(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as info:
        parse_args(["-h"])
    assert info.value.code == 0
    out = capsys.readouterr().out
    assert "--defaults" in out
    assert "--no-input" in out


def test_main_tty_accepts_defaults_on_empty_input(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder = tmp_path / "My App"
    folder.mkdir()
    monkeypatch.chdir(folder)
    _set_tty(monkeypatch, stdin=True, stdout=True)

    answers = iter(["", "", "", "", "", "", "", ""])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))

    seen: list[Options] = []
    monkeypatch.setattr(reposeed.create, "create", lambda options, _r, _c, _h: seen.append(options))

    assert main([]) == 0
    assert seen == [
        Options(
            name="My App",
            python="3.12",
            type_mode="standard",
            profile="base",
            no_git=False,
            no_install_hooks=False,
            no_github_actions=False,
        )
    ]
    out = capsys.readouterr().out
    for profile_name, spec in PROFILES.items():
        assert profile_name in out
        assert spec.description in out
    assert "Summary:" in out


def test_main_tty_custom_selections(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    folder = tmp_path / "starter"
    folder.mkdir()
    monkeypatch.chdir(folder)
    _set_tty(monkeypatch, stdin=True, stdout=True)

    answers = iter(["my-web", "WEB", "3.13", "STRICT", "n", "no", "N", "yes"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))

    seen: list[Options] = []
    monkeypatch.setattr(reposeed.create, "create", lambda options, _r, _c, _h: seen.append(options))

    assert main([]) == 0
    assert seen == [
        Options(
            name="my-web",
            python="3.13",
            type_mode="strict",
            profile="web",
            no_git=True,
            no_install_hooks=True,
            no_github_actions=True,
        )
    ]


def test_main_tty_reprompts_on_invalid_inputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder = tmp_path / "retry-app"
    folder.mkdir()
    monkeypatch.chdir(folder)
    _set_tty(monkeypatch, stdin=True, stdout=True)

    answers = iter(
        [
            "",  # name -> default
            "invalid-profile",  # invalid profile
            "desktop",  # valid profile
            "not-a-version",  # invalid python
            "3.11",  # valid python
            "loose",  # invalid type mode
            "basic",  # valid type mode
            "maybe",  # invalid bool for git
            "y",  # valid git
            "",  # hooks -> default
            "",  # github actions -> default
            "",  # confirm -> default (yes)
        ]
    )
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))

    seen: list[Options] = []
    monkeypatch.setattr(reposeed.create, "create", lambda options, _r, _c, _h: seen.append(options))

    assert main([]) == 0
    assert seen == [
        Options(
            name="retry-app",
            python="3.11",
            type_mode="basic",
            profile="desktop",
            no_git=False,
            no_install_hooks=False,
            no_github_actions=False,
        )
    ]
    out = capsys.readouterr().out
    assert "Invalid choice 'invalid-profile'. Choose one of: base, desktop, web, game." in out
    assert "Invalid Python version 'not-a-version'." in out
    assert "Invalid choice 'loose'. Choose one of: off, basic, standard, strict." in out
    assert "Please answer 'y' or 'n'." in out


def test_main_tty_abort_on_decline_confirmation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder = tmp_path / "cancel-app"
    folder.mkdir()
    monkeypatch.chdir(folder)
    _set_tty(monkeypatch, stdin=True, stdout=True)

    answers = iter(["", "", "", "", "", "", "", "n"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))

    def unexpected_create(options: Options, runner: object, cwd: Path, home: Path) -> None:
        raise AssertionError("create must not run")

    monkeypatch.setattr(reposeed.create, "create", unexpected_create)

    assert main([]) == 130
    captured = capsys.readouterr()
    assert "Aborted." in captured.out
    assert captured.err == ""


@pytest.mark.parametrize(
    "argv",
    [
        ["--defaults"],
        ["--no-input"],
        ["--profile", "web"],
        ["--profile", "base"],
        ["--no-git"],
        ["--name", "demo"],
    ],
)
def test_main_tty_skips_prompts_for_bypass_or_explicit_flags(
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
) -> None:
    _set_tty(monkeypatch, stdin=True, stdout=True)

    def unexpected_input(_prompt: str = "") -> str:
        raise AssertionError("input must not be called")

    monkeypatch.setattr("builtins.input", unexpected_input)

    seen: list[Options] = []
    monkeypatch.setattr(reposeed.create, "create", lambda options, _r, _c, _h: seen.append(options))

    assert main(argv) == 0
    assert len(seen) == 1


@pytest.mark.parametrize(
    ("stdin_tty", "stdout_tty"),
    [(False, True), (True, False), (False, False)],
)
def test_main_non_tty_skips_prompts(
    monkeypatch: pytest.MonkeyPatch,
    stdin_tty: bool,
    stdout_tty: bool,
) -> None:
    _set_tty(monkeypatch, stdin=stdin_tty, stdout=stdout_tty)

    def unexpected_input(_prompt: str = "") -> str:
        raise AssertionError("input must not be called")

    monkeypatch.setattr("builtins.input", unexpected_input)

    seen: list[Options] = []
    monkeypatch.setattr(reposeed.create, "create", lambda options, _r, _c, _h: seen.append(options))

    assert main([]) == 0
    assert len(seen) == 1


@pytest.mark.parametrize("error", [KeyboardInterrupt(), EOFError()], ids=["sigint", "eof"])
def test_main_tty_cancel_during_prompts(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: BaseException,
) -> None:
    _set_tty(monkeypatch, stdin=True, stdout=True)

    def cancelled_input(_prompt: str = "") -> str:
        raise error

    monkeypatch.setattr("builtins.input", cancelled_input)

    def unexpected_create(options: Options, runner: object, cwd: Path, home: Path) -> None:
        raise AssertionError("create must not run")

    monkeypatch.setattr(reposeed.create, "create", unexpected_create)

    assert main([]) == 130
    captured = capsys.readouterr()
    assert INCOMPLETE not in captured.err
    assert captured.err == ""
