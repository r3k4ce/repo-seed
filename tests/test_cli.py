import json
import sys
from pathlib import Path

import pytest

import reposeed.cli
import reposeed.create
from reposeed.cli import Options, _is_interactive, main, parse_args
from reposeed.config import ConfigError
from reposeed.create import ScaffoldError
from reposeed.profiles import PROFILES
from reposeed.render import TemplateError
from reposeed.tools import CommandError, SetupError
from reposeed.versions import VersionsError
from tests.fakes import FakeRunner


def test_parse_args_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "My App"
    folder.mkdir()
    monkeypatch.chdir(folder)
    assert parse_args([]) == Options(
        name="My App",
        python="3.12",
        type_mode="strict",
        profile="base",
        no_git=False,
        no_install_hooks=False,
        no_github_actions=False,
        target=None,
        keep_on_error=False,
        force=False,
        name_from_cwd=True,
        dry_run=False,
    )


def test_parse_args_target_defaults_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    options = parse_args(["nested/My App"])
    assert options.target == Path("nested/My App")
    assert options.name == "My App"


def test_parse_args_dot_target_uses_cwd_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "demo-dir"
    folder.mkdir()
    monkeypatch.chdir(folder)
    options = parse_args(["."])
    assert options.target == Path(".")
    assert options.name == "demo-dir"


def test_parse_args_target_with_explicit_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    options = parse_args(["my-folder", "--name", "custom-name"])
    assert options.target == Path("my-folder")
    assert options.name == "custom-name"


def test_parse_args_all_options() -> None:
    options = parse_args(
        [
            "my-app",
            "--name",
            "demo",
            "--python",
            "3.13",
            "--type-mode",
            "standard",
            "--profile",
            "desktop",
            "--no-git",
            "--no-install-hooks",
            "--no-github-actions",
            "--keep-on-error",
            "--force",
            "--dry-run",
        ]
    )
    assert options == Options(
        "demo",
        "3.13",
        "standard",
        "desktop",
        True,
        True,
        True,
        Path("my-app"),
        True,
        True,
        False,
        True,
    )
    assert Options("demo", "3.13", "standard", "desktop", True, True, True).dry_run is False


@pytest.mark.parametrize("profile", list(PROFILES))
def test_parse_args_profiles(profile: str) -> None:
    assert parse_args(["--profile", profile]).profile == profile


def test_parse_args_skip_if_exists() -> None:
    assert parse_args([]).skip_if_exists is False
    options = parse_args(["--skip-if-exists"])
    assert options.skip_if_exists is True
    assert options.force is False


@pytest.mark.parametrize(
    "argv",
    [
        ["--profile", "nope"],
        ["--type-mode", "loose"],
        ["-Profile", "web"],
        ["--bogus"],
        ["--prof", "web"],
        ["--playwright", "--no-playwright"],
        ["--docker", "--no-docker"],
        ["--git", "--no-git"],
        ["--install-hooks", "--no-install-hooks"],
        ["--github-actions", "--no-github-actions"],
        ["--config", "preset.json", "--no-config"],
        ["--force", "--skip-if-exists"],
        ["--defaults", "-i"],
        ["--defaults", "--interactive"],
        ["--no-input", "-i"],
        ["--no-input", "--interactive"],
        ["--defaults", "--no-input"],
        ["a", "b"],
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
    assert "target" in out
    assert "--no-github-actions" in out
    assert "--git" in out
    assert "--install-hooks" in out
    assert "--github-actions" in out
    assert "--config" in out
    assert "--no-config" in out
    assert "--playwright" in out
    assert "--no-playwright" in out
    assert "--docker" in out
    assert "--no-docker" in out
    assert "--keep-on-error" in out
    assert "--force" in out
    assert "--skip-if-exists" in out
    assert "--dry-run" in out
    assert "--profile {base,desktop,web,game}" in out
    assert "Pyright type-checking strictness (from off to strict)." in out
    assert "profiles:" in out
    for profile in PROFILES.values():
        assert profile.name in out
        assert profile.summary in out
    assert "examples:" in out
    assert "  reposeed --profile desktop" in out
    assert "  reposeed --profile game --python 3.13 --type-mode standard" in out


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
            "error: 'uv add --dev pytest==9.1.1' failed with exit code 7\n",
        ),
        (KeyboardInterrupt(), 130, ""),
        (
            FileNotFoundError(2, "No such file or directory", "frontend"),
            1,
            "error: [Errno 2] No such file or directory: 'frontend'\n",
        ),
        (
            PermissionError(13, "Permission denied"),
            1,
            "error: [Errno 13] Permission denied\n",
        ),
    ],
    ids=[
        "setup",
        "versions",
        "template",
        "command",
        "preflight-interrupt",
        "preflight-missing-file",
        "preflight-permission",
    ],
)
def test_main_maps_preflight_errors_without_incomplete_hint(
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
    assert "Traceback" not in captured.err
    assert "incomplete" not in captured.err.lower()


@pytest.mark.parametrize(
    ("failure", "code", "expected_lines"),
    [
        (
            ScaffoldError(
                CommandError(["uv", "add", "ruff"], 7),
                Path("/work/my-app"),
                created_root=True,
                cleanup_status="cleaned",
            ),
            7,
            [
                "error: 'uv add ruff' failed with exit code 7",
                f"Cleaned up partial project directory: {Path('/work/my-app')}",
            ],
        ),
        (
            ScaffoldError(
                KeyboardInterrupt(),
                Path("/work/existing"),
                created_root=False,
                cleanup_status="cleaned",
            ),
            130,
            [f"Cleaned up partial files in: {Path('/work/existing')}"],
        ),
        (
            ScaffoldError(
                PermissionError(13, "Permission denied"),
                Path("/work/my-app"),
                created_root=True,
                cleanup_status="kept",
            ),
            1,
            [
                "error: [Errno 13] Permission denied",
                f"Partial files remain at {Path('/work/my-app')} (--keep-on-error was set).",
            ],
        ),
        (
            ScaffoldError(
                CommandError(["uv", "init"], 2),
                Path("/work/my-app"),
                created_root=True,
                cleanup_status="failed",
                cleanup_error=PermissionError(13, "file locked"),
            ),
            2,
            [
                "error: 'uv init' failed with exit code 2",
                (
                    f"Partial files remain at {Path('/work/my-app')} "
                    "(cleanup failed: [Errno 13] file locked). "
                    f"Remove {Path('/work/my-app')} before retrying."
                ),
            ],
        ),
        (
            ScaffoldError(
                CommandError(["uv", "init"], 2),
                Path("/work/existing"),
                created_root=False,
                cleanup_status="failed",
                cleanup_error=PermissionError(13, "file locked"),
            ),
            2,
            [
                "error: 'uv init' failed with exit code 2",
                (
                    f"Partial files remain in {Path('/work/existing')} "
                    "(cleanup failed: [Errno 13] file locked). "
                    f"Remove the created files inside {Path('/work/existing')} "
                    "or run reposeed --force before retrying."
                ),
            ],
        ),
    ],
    ids=[
        "cleaned-new-dir",
        "cleaned-existing-dir-interrupt",
        "kept-on-error",
        "cleanup-failed-new-dir",
        "cleanup-failed-existing-dir",
    ],
)
def test_main_reports_scaffold_recovery_messages(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: ScaffoldError,
    code: int,
    expected_lines: list[str],
) -> None:
    def failing_create(options: Options, runner: object, cwd: Path, home: Path) -> None:
        raise failure

    monkeypatch.setattr(reposeed.create, "create", failing_create)
    assert main([]) == code
    captured = capsys.readouterr()
    assert captured.err == "\n".join(expected_lines) + "\n"
    assert captured.out == ""
    assert "delete it" not in captured.err.lower()


@pytest.mark.parametrize(
    ("profile", "tool", "error", "expected_code"),
    [
        ("base", "uv", KeyboardInterrupt(), 130),
        ("base", "uv", PermissionError(13, "cannot execute uv"), 1),
        ("web", "node", KeyboardInterrupt(), 130),
        ("web", "node", OSError("cannot execute node"), 1),
    ],
    ids=["uv-interrupt", "uv-oserror", "node-interrupt", "node-oserror"],
)
def test_main_preflight_tool_check_errors_have_no_incomplete_hint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    profile: str,
    tool: str,
    error: BaseException,
    expected_code: int,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.chdir(workspace)

    class FailingPreflightRunner(FakeRunner):
        def output(self, command: list[str] | tuple[str, ...]) -> str:  # type: ignore[override]
            if command[0] == tool:
                raise error
            return super().output(command)

    monkeypatch.setattr(
        reposeed.cli, "SubprocessRunner", lambda: FailingPreflightRunner(workspace / "my-app")
    )
    code = main(["my-app", "--profile", profile])
    assert code == expected_code
    assert not (workspace / "my-app").exists()
    captured = capsys.readouterr()
    assert "incomplete" not in captured.err.lower()
    assert "partial" not in captured.err.lower()
    assert "cleaned" not in captured.err.lower()
    if isinstance(error, KeyboardInterrupt):
        assert captured.err == ""
    else:
        assert captured.err == f"error: {error}\n"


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
    assert "incomplete" not in captured.err.lower()
    assert captured.out == ""


def test_main_prints_command_error_tail_above_recovery_message(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    failure = ScaffoldError(
        CommandError(
            ["uv", "add", "fastapi==0.136.0"],
            2,
            output_tail=["  error: Failed to download fastapi", "Caused by: network timeout"],
        ),
        Path("/work/my-app"),
        created_root=True,
        cleanup_status="cleaned",
    )

    def failing_create(options: Options, runner: object, cwd: Path, home: Path) -> None:
        raise failure

    monkeypatch.setattr(reposeed.create, "create", failing_create)
    assert main([]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "error: 'uv add fastapi==0.136.0' failed with exit code 2\n"
        "    error: Failed to download fastapi\n"
        "  Caused by: network timeout\n"
        f"Cleaned up partial project directory: {Path('/work/my-app')}\n"
    )


def test_main_prints_command_error_tail_cp1252_stderr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io

    buffer = io.BytesIO()
    stream = io.TextIOWrapper(buffer, encoding="cp1252", errors="strict", newline="\n")
    monkeypatch.setattr(sys, "stderr", stream)

    failure = ScaffoldError(
        CommandError(["npm", "install"], 1, output_tail=["failed \u2717 \u25a0"]),
        Path("/work/my-app"),
        created_root=True,
        cleanup_status="cleaned",
    )

    def failing_create(options: Options, runner: object, cwd: Path, home: Path) -> None:
        raise failure

    monkeypatch.setattr(reposeed.create, "create", failing_create)
    assert main([]) == 1
    stream.flush()
    decoded = buffer.getvalue().decode("cp1252")
    assert "error: 'npm install' failed with exit code 1\n" in decoded
    assert "  failed ? ?\n" in decoded
    assert f"Cleaned up partial project directory: {Path('/work/my-app')}\n" in decoded


def _set_tty(monkeypatch: pytest.MonkeyPatch, *, stdin: bool, stdout: bool) -> None:
    monkeypatch.setattr(sys.stdin, "isatty", lambda: stdin)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: stdout)


def _set_fake_runner(
    monkeypatch: pytest.MonkeyPatch,
    root: Path,
    *,
    missing: tuple[str, ...] = (),
    outputs: dict[str, str] | None = None,
) -> None:
    monkeypatch.setattr(
        reposeed.cli,
        "SubprocessRunner",
        lambda: FakeRunner(root, missing=missing, outputs=outputs),
    )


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
        type_mode="strict",
        profile="base",
        no_git=False,
        no_install_hooks=False,
        no_github_actions=False,
        target=None,
        keep_on_error=False,
        force=False,
        name_from_cwd=True,
    )


def test_help_lists_non_interactive_flags(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as info:
        parse_args(["-h"])
    assert info.value.code == 0
    out = capsys.readouterr().out
    assert "--defaults" in out
    assert "--no-input" in out
    assert "-i" in out
    assert "--interactive" in out


def test_main_tty_accepts_defaults_on_empty_input(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder = tmp_path / "My App"
    folder.mkdir()
    monkeypatch.chdir(folder)
    _set_tty(monkeypatch, stdin=True, stdout=True)
    _set_fake_runner(monkeypatch, folder)

    answers = iter(["", "", "", "", "", "", "", "", "", ""])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))

    seen: list[Options] = []
    monkeypatch.setattr(reposeed.create, "create", lambda options, _r, _c, _h: seen.append(options))

    assert main([]) == 0
    assert seen == [
        Options(
            name="My App",
            python="3.12",
            type_mode="strict",
            profile="base",
            no_git=False,
            no_install_hooks=False,
            no_github_actions=False,
            target=None,
            keep_on_error=False,
            force=False,
            name_from_cwd=True,
            version_format="0.0.0",
            docker=False,
        )
    ]
    out = capsys.readouterr().out
    for profile_name, spec in PROFILES.items():
        assert profile_name in out
        assert spec.summary in out
    assert "Summary:" in out
    assert "Version format: 0.0.0" in out
    assert "Docker:         no" in out


def test_main_tty_custom_selections(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder = tmp_path / "starter"
    folder.mkdir()
    monkeypatch.chdir(folder)
    _set_tty(monkeypatch, stdin=True, stdout=True)
    _set_fake_runner(monkeypatch, folder)

    prompts: list[str] = []
    answers = iter(["WEB", "my-web", "3.13", "STRICT", "0.0", "n", "N", "y", "y", "yes"])

    def fake_input(prompt: str = "") -> str:
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", fake_input)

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
            target=None,
            keep_on_error=False,
            force=False,
            name_from_cwd=False,
            playwright=True,
            version_format="0.0",
            docker=True,
        )
    ]
    assert not any("Install pre-commit hooks?" in p for p in prompts)
    out = capsys.readouterr().out
    assert "Pre-commit:     skipped (git disabled)" in out
    assert "Pre-commit:     yes" not in out


@pytest.mark.parametrize(
    ("profile", "answer", "expected", "expected_hint"),
    [
        ("web", "", False, "[y/N]"),
        ("web", "y", True, "[y/N]"),
        ("game", "", True, "[Y/n]"),
        ("game", "n", False, "[Y/n]"),
    ],
)
def test_main_tty_playwright_prompt_defaults_and_summary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    profile: str,
    answer: str,
    expected: bool,
    expected_hint: str,
) -> None:
    folder = tmp_path / "starter"
    folder.mkdir()
    monkeypatch.chdir(folder)
    _set_tty(monkeypatch, stdin=True, stdout=True)
    _set_fake_runner(monkeypatch, folder)

    prompts: list[str] = []
    answers = iter([profile, "", "", "", "", "", "", "", answer, "", ""])

    def fake_input(prompt: str = "") -> str:
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", fake_input)

    seen: list[Options] = []
    monkeypatch.setattr(reposeed.create, "create", lambda options, _r, _c, _h: seen.append(options))

    assert main([]) == 0
    assert len(seen) == 1
    assert seen[0].playwright is expected
    assert any(f"Add Playwright E2E tests? {expected_hint}" in p for p in prompts)
    out = capsys.readouterr().out
    assert f"Playwright E2E: {'yes' if expected else 'no'}" in out


def test_parse_args_playwright_flags() -> None:
    assert parse_args(["--profile", "web"]).playwright is None
    assert parse_args(["--profile", "web", "--playwright"]).playwright is True
    assert parse_args(["--profile", "game", "--no-playwright"]).playwright is False


def test_parse_args_docker_flags() -> None:
    assert parse_args(["--profile", "base"]).docker is None
    assert parse_args(["--profile", "base", "--docker"]).docker is True
    assert parse_args(["--profile", "web", "--no-docker"]).docker is False


@pytest.mark.parametrize(
    ("profile", "raw_answers", "expected_docker"),
    [
        ("base", ["base", "", "", "", "", "", "", "", "y", ""], True),
        ("web", ["web", "", "", "", "", "", "", "", "", "", ""], False),
        ("game", ["game", "", "", "", "", "", "", "", "", "y", ""], True),
        ("desktop", ["desktop", "", "", "", "", "", "", "", ""], None),
    ],
)
def test_main_tty_docker_prompt_for_supported_profiles_and_skipped_for_desktop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    profile: str,
    raw_answers: list[str],
    expected_docker: bool | None,
) -> None:
    folder = tmp_path / "starter"
    folder.mkdir()
    monkeypatch.chdir(folder)
    _set_tty(monkeypatch, stdin=True, stdout=True)
    _set_fake_runner(monkeypatch, folder)

    prompts: list[str] = []
    answers = iter(raw_answers)

    def fake_input(prompt: str = "") -> str:
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", fake_input)

    seen: list[Options] = []
    monkeypatch.setattr(reposeed.create, "create", lambda options, _r, _c, _h: seen.append(options))

    assert main([]) == 0
    assert len(seen) == 1
    assert seen[0].docker is expected_docker
    out = capsys.readouterr().out
    if expected_docker is None:
        assert not any("Add Docker support?" in p for p in prompts)
        assert "Docker:" not in out
    else:
        assert any("Add Docker support? [y/N]" in p for p in prompts)
        assert f"Docker:         {'yes' if expected_docker else 'no'}" in out


def test_parse_args_version_format_flags() -> None:
    assert parse_args(["--profile", "base"]).version_format == "0.0.0"
    assert parse_args(["--profile", "base", "--version-format", "0.0"]).version_format == "0.0"
    assert parse_args(["--profile", "base", "--version-format", "0.0.0"]).version_format == "0.0.0"


def test_main_tty_reprompts_on_invalid_inputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder = tmp_path / "retry-app"
    folder.mkdir()
    monkeypatch.chdir(folder)
    _set_tty(monkeypatch, stdin=True, stdout=True)
    _set_fake_runner(monkeypatch, folder)

    answers = iter(
        [
            "invalid-profile",  # invalid profile
            "desktop",  # valid profile
            "",  # name -> default
            "not-a-version",  # invalid python
            "3.11",  # valid python
            "loose",  # invalid type mode
            "basic",  # valid type mode
            "1.0",  # invalid version format
            "0.0",  # valid version format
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
            target=None,
            keep_on_error=False,
            force=False,
            name_from_cwd=True,
            version_format="0.0",
        )
    ]
    out = capsys.readouterr().out
    assert "Invalid choice 'invalid-profile'. Choose one of: base, desktop, web, game." in out
    assert "Invalid Python version 'not-a-version'." in out
    assert "Invalid choice 'loose'. Choose one of: off, basic, standard, strict." in out
    assert "Invalid choice '1.0'. Choose one of: 0.0.0, 0.0." in out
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
    _set_fake_runner(monkeypatch, folder)

    answers = iter(["", "", "", "", "", "", "", "", "", "n"])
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
        ["my-app", "--defaults"],
        ["my-app", "--profile", "web", "--no-input"],
        [
            "--name",
            "demo",
            "--profile",
            "desktop",
            "--python",
            "3.13",
            "--type-mode",
            "standard",
            "--version-format",
            "0.0",
            "--git",
            "--install-hooks",
            "--github-actions",
        ],
        [
            "--name",
            "demo",
            "--profile",
            "base",
            "--python",
            "3.12",
            "--type-mode",
            "strict",
            "--version-format",
            "0.0.0",
            "--no-git",
            "--github-actions",
            "--no-docker",
        ],
        [
            "--name",
            "demo",
            "--profile",
            "web",
            "--python",
            "3.12",
            "--type-mode",
            "strict",
            "--version-format",
            "0.0.0",
            "--git",
            "--install-hooks",
            "--github-actions",
            "--playwright",
            "--docker",
        ],
    ],
)
def test_main_tty_skips_prompts_for_bypass_or_fully_specified_flags(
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
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: BaseException,
) -> None:
    folder = tmp_path / "cancel-app"
    folder.mkdir()
    monkeypatch.chdir(folder)
    _set_tty(monkeypatch, stdin=True, stdout=True)
    _set_fake_runner(monkeypatch, folder)

    def cancelled_input(_prompt: str = "") -> str:
        raise error

    monkeypatch.setattr("builtins.input", cancelled_input)

    def unexpected_create(options: Options, runner: object, cwd: Path, home: Path) -> None:
        raise AssertionError("create must not run")

    monkeypatch.setattr(reposeed.create, "create", unexpected_create)

    assert main([]) == 130
    captured = capsys.readouterr()
    assert "incomplete" not in captured.err.lower()
    assert captured.err == ""


def test_parse_args_uses_user_default_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "my-app"
    folder.mkdir()
    monkeypatch.chdir(folder)

    xdg = tmp_path / "xdg"
    config_file = xdg / "reposeed" / "config.json"
    config_file.parent.mkdir(parents=True)
    config_file.write_text(
        json.dumps(
            {
                "profile": "desktop",
                "python": "3.13",
                "type_mode": "standard",
                "no_git": True,
                "no_install_hooks": True,
                "no_github_actions": True,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    monkeypatch.setenv("APPDATA", str(xdg))

    options = parse_args([])
    assert options.profile == "desktop"
    assert options.python == "3.13"
    assert options.type_mode == "standard"
    assert options.no_git is True
    assert options.no_install_hooks is True
    assert options.no_github_actions is True


def test_parse_args_full_precedence_and_positive_boolean_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "my-app"
    folder.mkdir()
    monkeypatch.chdir(folder)

    preset = tmp_path / "team.json"
    preset.write_text(
        json.dumps(
            {
                "profile": "desktop",
                "python": "3.11",
                "type_mode": "off",
                "no_git": True,
                "no_install_hooks": True,
                "no_github_actions": True,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("REPOSEED_PROFILE", "web")
    monkeypatch.setenv("REPOSEED_PYTHON", "3.13")
    monkeypatch.setenv("REPOSEED_NO_GIT", "true")
    monkeypatch.setenv("REPOSEED_NO_INSTALL_HOOKS", "true")

    options = parse_args(
        [
            "--config",
            str(preset),
            "--profile",
            "game",
            "--git",
            "--install-hooks",
            "--github-actions",
        ]
    )
    # CLI wins over env and config
    assert options.profile == "game"
    assert options.no_git is False
    assert options.no_install_hooks is False
    assert options.no_github_actions is False
    # Env wins over config
    assert options.python == "3.13"
    # Config wins over built-in default
    assert options.type_mode == "off"


def test_parse_args_explicit_config_ignores_malformed_user_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    xdg = tmp_path / "xdg"
    broken_user_config = xdg / "reposeed" / "config.json"
    broken_user_config.parent.mkdir(parents=True)
    broken_user_config.write_text("{broken json", encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    monkeypatch.setenv("APPDATA", str(xdg))

    explicit = tmp_path / "explicit.json"
    explicit.write_text(json.dumps({"profile": "web"}), encoding="utf-8")

    options = parse_args(["--config", str(explicit)])
    assert options.profile == "web"


def test_parse_args_no_config_ignores_malformed_user_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    xdg = tmp_path / "xdg"
    broken_user_config = xdg / "reposeed" / "config.json"
    broken_user_config.parent.mkdir(parents=True)
    broken_user_config.write_text("{broken json", encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    monkeypatch.setenv("APPDATA", str(xdg))

    options = parse_args(["--no-config"])
    assert options.profile == "base"
    assert options.python == "3.12"
    assert options.type_mode == "strict"


def test_parse_args_relative_config_path_resolves_from_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    preset = tmp_path / "preset.json"
    preset.write_text(json.dumps({"python": "3.13"}), encoding="utf-8")
    assert parse_args(["--config", "preset.json"]).python == "3.13"


def test_parse_args_invalid_config_raises_config_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="Config file not found"):
        parse_args(["--config", str(tmp_path / "missing.json")])


def test_main_tty_seeds_interactive_prompts_from_config_and_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    folder = tmp_path / "seeded-app"
    folder.mkdir()
    monkeypatch.chdir(folder)
    _set_tty(monkeypatch, stdin=True, stdout=True)
    _set_fake_runner(monkeypatch, folder)

    xdg = tmp_path / "xdg"
    config_file = xdg / "reposeed" / "config.json"
    config_file.parent.mkdir(parents=True)
    config_file.write_text(
        json.dumps(
            {
                "profile": "desktop",
                "python": "3.13",
                "type_mode": "standard",
                "no_git": True,
                "no_install_hooks": True,
                "no_github_actions": False,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    monkeypatch.setenv("APPDATA", str(xdg))
    monkeypatch.setenv("REPOSEED_NO_GITHUB_ACTIONS", "true")

    prompts: list[str] = []
    answers = iter(["", "", "", "", "", "", "", ""])

    def fake_input(prompt: str = "") -> str:
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", fake_input)

    seen: list[Options] = []
    monkeypatch.setattr(reposeed.create, "create", lambda options, _r, _c, _h: seen.append(options))

    assert main([]) == 0
    assert seen == [
        Options(
            name="seeded-app",
            python="3.13",
            type_mode="standard",
            profile="desktop",
            no_git=True,
            no_install_hooks=True,
            no_github_actions=True,
            target=None,
            keep_on_error=False,
            force=False,
            name_from_cwd=True,
        )
    ]
    assert any("[desktop]" in p for p in prompts)
    assert any("[3.13]" in p for p in prompts)
    assert any("[standard]" in p for p in prompts)
    assert any("Initialize git repository? [y/N]" in p for p in prompts)
    assert not any("Install pre-commit hooks?" in p for p in prompts)
    assert any("Generate GitHub Actions workflow? [y/N]" in p for p in prompts)


def test_main_config_flag_prompts_on_tty_and_skips_with_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "cfg-app"
    folder.mkdir()
    monkeypatch.chdir(folder)
    _set_tty(monkeypatch, stdin=True, stdout=True)
    _set_fake_runner(monkeypatch, folder)

    preset = tmp_path / "team.json"
    preset.write_text(json.dumps({"profile": "desktop"}), encoding="utf-8")

    prompts: list[str] = []
    answers = iter(["", "", "", "", "", "", "", "", ""])

    def fake_input(prompt: str = "") -> str:
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", fake_input)

    seen: list[Options] = []
    monkeypatch.setattr(reposeed.create, "create", lambda options, _r, _c, _h: seen.append(options))

    assert main(["--config", str(preset)]) == 0
    assert seen[-1].profile == "desktop"
    assert any("[desktop]" in p for p in prompts)

    def unexpected_input(_prompt: str = "") -> str:
        raise AssertionError("input must not be called")

    monkeypatch.setattr("builtins.input", unexpected_input)
    assert main(["--config", str(preset), "--defaults"]) == 0
    assert seen[-1].profile == "desktop"


@pytest.mark.parametrize(
    ("argv", "env", "expected_error"),
    [
        (["--config", "missing.json"], {}, "Config file not found"),
        ([], {"REPOSEED_PROFILE": "bogus"}, "REPOSEED_PROFILE"),
        ([], {"REPOSEED_NO_GIT": "maybe"}, "REPOSEED_NO_GIT"),
    ],
    ids=["missing-config", "invalid-env-profile", "invalid-env-bool"],
)
def test_main_reports_config_errors_before_scaffolding(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    env: dict[str, str],
    expected_error: str,
) -> None:
    monkeypatch.chdir(tmp_path)
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    def unexpected_create(options: Options, runner: object, cwd: Path, home: Path) -> None:
        raise AssertionError("create must not run")

    monkeypatch.setattr(reposeed.create, "create", unexpected_create)

    assert main(argv) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("error: ")
    assert expected_error in captured.err
    assert "Traceback" not in captured.err


def test_main_exclude_flag_normalizes_and_skips_prompts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_tty(monkeypatch, stdin=True, stdout=True)
    monkeypatch.chdir(tmp_path)

    def unexpected_input(_prompt: str = "") -> str:
        raise AssertionError("input must not be called")

    monkeypatch.setattr("builtins.input", unexpected_input)

    seen: list[Options] = []
    monkeypatch.setattr(reposeed.create, "create", lambda options, _r, _c, _h: seen.append(options))

    assert main(["--defaults", "--exclude", "./Dockerfile", "--exclude", r"scripts\*.py"]) == 0
    assert seen[0].exclude == ("Dockerfile", "scripts/*.py")


@pytest.mark.parametrize("bad_pattern", ["", "   ", "../secret.txt"])
def test_main_rejects_invalid_exclude_flag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    bad_pattern: str,
) -> None:
    monkeypatch.chdir(tmp_path)

    def unexpected_create(options: Options, runner: object, cwd: Path, home: Path) -> None:
        raise AssertionError("create must not run")

    monkeypatch.setattr(reposeed.create, "create", unexpected_create)

    assert main(["--exclude", bad_pattern]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("error: ")


def test_main_tty_target_opens_wizard_with_target_name_prefilled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    _set_tty(monkeypatch, stdin=True, stdout=True)
    _set_fake_runner(monkeypatch, tmp_path / "my-app")

    prompts: list[str] = []
    answers = iter(["", "", "", "", "", "", "", "", "", ""])

    def fake_input(prompt: str = "") -> str:
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", fake_input)

    seen: list[Options] = []
    monkeypatch.setattr(reposeed.create, "create", lambda options, _r, _c, _h: seen.append(options))

    assert main(["my-app"]) == 0
    assert len(seen) == 1
    assert seen[0].target == Path("my-app")
    assert seen[0].name == "my-app"
    assert seen[0].name_from_cwd is True
    assert any("Project name [my-app]:" in p for p in prompts)


def test_main_tty_partial_flags_skip_supplied_prompts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    _set_tty(monkeypatch, stdin=True, stdout=True)
    _set_fake_runner(monkeypatch, tmp_path / "my-web")

    prompts: list[str] = []
    # Skips profile & python; prompts name, type_mode, version_format, git, hooks, gha, pw, docker
    answers = iter(["", "", "", "", "", "", "y", "n", ""])

    def fake_input(prompt: str = "") -> str:
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", fake_input)

    seen: list[Options] = []
    monkeypatch.setattr(reposeed.create, "create", lambda options, _r, _c, _h: seen.append(options))

    assert main(["my-web", "--profile", "web", "--python", "3.13"]) == 0
    assert len(seen) == 1
    assert seen[0].profile == "web"
    assert seen[0].python == "3.13"
    assert seen[0].playwright is True
    assert seen[0].docker is False
    assert not any(p.startswith("Profile ") for p in prompts)
    assert not any(p.startswith("Python version ") for p in prompts)
    assert any("Add Playwright E2E tests?" in p for p in prompts)
    assert any("Add Docker support?" in p for p in prompts)
    out = capsys.readouterr().out
    assert "Available profiles:" not in out
    assert "Summary:" in out


def test_main_tty_partial_flags_skip_name_and_hooks_when_supplied(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    folder = tmp_path / "starter"
    folder.mkdir()
    monkeypatch.chdir(folder)
    _set_tty(monkeypatch, stdin=True, stdout=True)
    _set_fake_runner(monkeypatch, folder)

    prompts: list[str] = []
    # Skips name & hooks; prompts profile, python, type_mode, version_format, git, gha, docker
    answers = iter(["base", "", "", "", "y", "", "", ""])

    def fake_input(prompt: str = "") -> str:
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", fake_input)

    seen: list[Options] = []
    monkeypatch.setattr(reposeed.create, "create", lambda options, _r, _c, _h: seen.append(options))

    assert main(["--name", "custom-app", "--no-install-hooks"]) == 0
    assert len(seen) == 1
    assert seen[0].name == "custom-app"
    assert seen[0].name_from_cwd is False
    assert seen[0].no_git is False
    assert seen[0].no_install_hooks is True
    assert not any(p.startswith("Project name ") for p in prompts)
    assert not any("Install pre-commit hooks?" in p for p in prompts)


@pytest.mark.parametrize("flag", ["-i", "--interactive"])
def test_main_tty_interactive_flag_forces_all_prompts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flag: str,
) -> None:
    folder = tmp_path / "demo"
    folder.mkdir()
    monkeypatch.chdir(folder)
    _set_tty(monkeypatch, stdin=True, stdout=True)
    _set_fake_runner(monkeypatch, folder)

    prompts: list[str] = []
    answers = iter(["", "", "", "", "", "", "", "", ""])

    def fake_input(prompt: str = "") -> str:
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", fake_input)

    seen: list[Options] = []
    monkeypatch.setattr(reposeed.create, "create", lambda options, _r, _c, _h: seen.append(options))

    argv = [
        flag,
        "--name",
        "demo",
        "--profile",
        "desktop",
        "--python",
        "3.13",
        "--type-mode",
        "standard",
        "--version-format",
        "0.0",
        "--git",
        "--install-hooks",
        "--github-actions",
    ]
    assert main(argv) == 0
    assert len(seen) == 1
    assert seen[0].profile == "desktop"
    assert seen[0].name == "demo"
    assert any(p.startswith("Profile ") and "[desktop]" in p for p in prompts)
    assert any("Project name [demo]:" in p for p in prompts)
    assert any("Python version [3.13]:" in p for p in prompts)
    out = capsys.readouterr().out
    assert "Available profiles:" in out


@pytest.mark.parametrize("flag", ["-i", "--interactive"])
def test_main_interactive_flag_fails_without_tty(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flag: str,
) -> None:
    _set_tty(monkeypatch, stdin=False, stdout=False)

    def unexpected_input(_prompt: str = "") -> str:
        raise AssertionError("input must not be called")

    def unexpected_create(options: Options, runner: object, cwd: Path, home: Path) -> None:
        raise AssertionError("create must not run")

    monkeypatch.setattr("builtins.input", unexpected_input)
    monkeypatch.setattr(reposeed.create, "create", unexpected_create)

    assert main([flag]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("error: ")
    assert "TTY" in captured.err


@pytest.mark.parametrize(
    ("scenario", "expected_error"),
    [
        ("home", "Refusing to scaffold directly in HOME"),
        ("non-empty", "Target directory is not empty"),
        ("incomplete", ".reposeed-incomplete exists from an incomplete run"),
        ("missing-uv", "uv was not found on PATH"),
        ("old-uv", "uv 0.1.0 is too old"),
    ],
)
def test_main_tty_preflight_fails_before_first_prompt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    scenario: str,
    expected_error: str,
) -> None:
    folder = tmp_path / "work"
    folder.mkdir()
    monkeypatch.chdir(folder)
    _set_tty(monkeypatch, stdin=True, stdout=True)

    missing: tuple[str, ...] = ()
    outputs: dict[str, str] | None = None
    if scenario == "home":
        monkeypatch.setattr(Path, "home", staticmethod(lambda: folder))
    elif scenario == "non-empty":
        (folder / "existing.txt").write_text("hi", encoding="utf-8")
    elif scenario == "incomplete":
        (folder / ".reposeed-incomplete").write_text("{}", encoding="utf-8")
    elif scenario == "missing-uv":
        missing = ("uv",)
    elif scenario == "old-uv":
        outputs = {"uv": "uv 0.1.0"}

    _set_fake_runner(monkeypatch, folder, missing=missing, outputs=outputs)

    def unexpected_input(_prompt: str = "") -> str:
        raise AssertionError("input must not be called before preflight succeeds")

    def unexpected_create(options: Options, runner: object, cwd: Path, home: Path) -> None:
        raise AssertionError("create must not run")

    monkeypatch.setattr("builtins.input", unexpected_input)
    monkeypatch.setattr(reposeed.create, "create", unexpected_create)

    assert main([]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("error: ")
    assert expected_error in captured.err


@pytest.mark.parametrize(
    ("missing", "outputs", "expected_msg"),
    [
        (("node", "npm"), None, "node and npm were not found on PATH"),
        ((), {"node": "v18.0.0"}, "Node.js 18.0.0 is too old"),
    ],
    ids=["missing-node", "old-node"],
)
def test_main_tty_node_check_reprompts_profile_on_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    missing: tuple[str, ...],
    outputs: dict[str, str] | None,
    expected_msg: str,
) -> None:
    folder = tmp_path / "app"
    folder.mkdir()
    monkeypatch.chdir(folder)
    _set_tty(monkeypatch, stdin=True, stdout=True)
    _set_fake_runner(monkeypatch, folder, missing=missing, outputs=outputs)

    answers = iter(["web", "desktop", "", "", "", "", "", "", "", ""])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))

    seen: list[Options] = []
    monkeypatch.setattr(reposeed.create, "create", lambda options, _r, _c, _h: seen.append(options))

    assert main([]) == 0
    assert len(seen) == 1
    assert seen[0].profile == "desktop"
    out = capsys.readouterr().out
    assert expected_msg in out


def test_main_tty_skipped_profile_fails_fast_when_node_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    _set_tty(monkeypatch, stdin=True, stdout=True)
    _set_fake_runner(monkeypatch, tmp_path / "my-web", missing=("node", "npm"))

    def unexpected_input(_prompt: str = "") -> str:
        raise AssertionError("input must not be called when skipped profile lacks Node.js")

    monkeypatch.setattr("builtins.input", unexpected_input)

    assert main(["my-web", "--profile", "web"]) == 1
    captured = capsys.readouterr()
    assert "node and npm were not found on PATH" in captured.err


def test_main_tty_inline_project_name_validation_reprompts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder = tmp_path / "starter"
    folder.mkdir()
    monkeypatch.chdir(folder)
    _set_tty(monkeypatch, stdin=True, stdout=True)
    _set_fake_runner(monkeypatch, folder)

    answers = iter(
        [
            "base",
            "123app",
            "class",
            "pytest",
            "!!!",
            "valid-app",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
        ]
    )
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))

    seen: list[Options] = []
    monkeypatch.setattr(reposeed.create, "create", lambda options, _r, _c, _h: seen.append(options))

    assert main([]) == 0
    assert len(seen) == 1
    assert seen[0].name == "valid-app"
    assert seen[0].name_from_cwd is False
    out = capsys.readouterr().out
    assert '"123app" is not a valid Python package name' in out
    assert '"class" is not a valid Python package name' in out
    assert 'The project name "pytest" is also the name of a package RepoSeed installs.' in out
    assert '"!!!" contains no ASCII letters or digits.' in out
    assert "--name" not in out


def test_main_tty_default_non_alphanumeric_dir_shows_fallback_in_summary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder = tmp_path / "!!!"
    folder.mkdir()
    monkeypatch.chdir(folder)
    _set_tty(monkeypatch, stdin=True, stdout=True)
    _set_fake_runner(monkeypatch, folder)

    answers = iter(["", "", "", "", "", "", "", "", "", ""])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))

    seen: list[Options] = []
    monkeypatch.setattr(reposeed.create, "create", lambda options, _r, _c, _h: seen.append(options))

    assert main([]) == 0
    assert len(seen) == 1
    assert seen[0].name == "!!!"
    assert seen[0].name_from_cwd is True
    out = capsys.readouterr().out
    assert "python-project" in out


def test_main_tty_git_disabled_skips_hooks_prompt_and_updates_summary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder = tmp_path / "no-git-app"
    folder.mkdir()
    monkeypatch.chdir(folder)
    _set_tty(monkeypatch, stdin=True, stdout=True)
    _set_fake_runner(monkeypatch, folder)

    prompts: list[str] = []
    answers = iter(["base", "", "", "", "", "n", "", "", ""])

    def fake_input(prompt: str = "") -> str:
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", fake_input)

    seen: list[Options] = []
    monkeypatch.setattr(reposeed.create, "create", lambda options, _r, _c, _h: seen.append(options))

    assert main([]) == 0
    assert len(seen) == 1
    assert seen[0].no_git is True
    assert seen[0].no_install_hooks is True
    assert not any("Install pre-commit hooks?" in p for p in prompts)
    out = capsys.readouterr().out
    assert "Pre-commit:     skipped (git disabled)" in out
    assert "Pre-commit:     yes" not in out
