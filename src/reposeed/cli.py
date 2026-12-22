"""Command-line interface."""

import argparse
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from reposeed import __version__
from reposeed.profiles import PROFILES
from reposeed.prompt import prompt_options
from reposeed.render import TemplateError
from reposeed.tools import CommandError, SetupError, SubprocessRunner
from reposeed.versions import VersionsError

if TYPE_CHECKING:
    from reposeed.create import ScaffoldError

TYPE_MODES = ("off", "basic", "standard", "strict")
DEFAULT_PYTHON = "3.12"
DEFAULT_TYPE_MODE = "strict"
DEFAULT_PROFILE = "base"


@dataclass(frozen=True)
class Options:
    name: str
    python: str
    type_mode: str
    profile: str
    no_git: bool
    no_install_hooks: bool
    no_github_actions: bool
    target: Path | None = None
    keep_on_error: bool = False
    force: bool = False
    name_from_cwd: bool = False
    dry_run: bool = False
    playwright: bool | None = None
    skip_if_exists: bool = False


def _help_epilog() -> str:
    width = max(len(name) for name in PROFILES)
    profiles = "\n".join(
        f"  {profile.name:<{width}}  {profile.summary}" for profile in PROFILES.values()
    )
    examples = "\n".join(
        (
            "  reposeed",
            "  reposeed --name my-app",
            "  reposeed --profile desktop",
            "  reposeed --profile web",
            "  reposeed --profile game --python 3.13 --type-mode standard",
            "  reposeed --no-git --no-install-hooks --no-github-actions",
        )
    )
    return f"profiles:\n{profiles}\n\nexamples:\n{examples}"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="reposeed",
        allow_abbrev=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Seed a clean, checked, agent-ready repo into a target directory.",
        epilog=(
            f"{_help_epilog()}\n\n"
            "subcommands:\n"
            "  reposeed check [PATH]   Check a generated project for template and pin drift.\n"
            "  reposeed diff [PATH]    Show unified diffs and pin deltas for a generated project.\n"
            "  reposeed update [PATH]  Apply template and pin updates to a generated project."
        ),
    )
    parser.add_argument(
        "target",
        nargs="?",
        default=None,
        help="Target project directory. Defaults to the current directory.",
    )
    parser.add_argument("--name", help="Project name. Defaults to the target directory name.")
    parser.add_argument(
        "--python",
        default=None,
        help=f"Python version for uv init. Defaults to {DEFAULT_PYTHON}.",
    )
    parser.add_argument(
        "--type-mode",
        choices=TYPE_MODES,
        default=None,
        help="Pyright type-checking strictness (from off to strict). Defaults to strict.",
    )
    parser.add_argument(
        "--profile",
        choices=tuple(PROFILES),
        default=None,
        help="Scaffold profile (see profiles below). Defaults to base.",
    )
    parser.add_argument("--no-git", action="store_true", help="Skip git initialization.")
    parser.add_argument(
        "--no-install-hooks",
        action="store_true",
        help="Skip pre-commit and pre-push hook installation.",
    )
    parser.add_argument(
        "--no-github-actions",
        action="store_true",
        help="Skip GitHub Actions workflow generation.",
    )
    playwright_group = parser.add_mutually_exclusive_group()
    playwright_group.add_argument(
        "--playwright",
        dest="playwright",
        action="store_true",
        default=None,
        help="Include Playwright E2E tests (web/game profiles; default off for web, on for game).",
    )
    playwright_group.add_argument(
        "--no-playwright",
        dest="playwright",
        action="store_false",
        default=None,
        help="Skip Playwright E2E tests (web/game profiles).",
    )
    parser.add_argument(
        "--keep-on-error",
        action="store_true",
        help="Keep partial files if scaffolding fails.",
    )
    conflict_group = parser.add_mutually_exclusive_group()
    conflict_group.add_argument(
        "--force",
        action="store_true",
        help="Clean up leftover scaffold files and overwrite existing project paths.",
    )
    conflict_group.add_argument(
        "--skip-if-exists",
        action="store_true",
        help="Scaffold into a non-empty directory without overwriting pre-existing files.",
    )
    parser.add_argument(
        "--defaults",
        action="store_true",
        help="Use default options without interactive prompts.",
    )
    parser.add_argument(
        "--no-input",
        action="store_true",
        help="Disable interactive prompts and use default options.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview planned files and commands without modifying disk or running tools.",
    )
    parser.add_argument("--version", action="version", version=f"reposeed {__version__}")
    return parser


def _options_from_namespace(namespace: argparse.Namespace, cwd: Path) -> Options:
    name: str | None = namespace.name
    raw_target: str | None = namespace.target
    target = Path(raw_target) if raw_target is not None else None
    if name is not None:
        resolved_name = name
    elif target is not None:
        resolved_target = target if target.is_absolute() else cwd / target
        resolved_name = resolved_target.resolve().name
    else:
        resolved_name = cwd.name
    python: str | None = namespace.python
    type_mode: str | None = namespace.type_mode
    profile: str | None = namespace.profile
    return Options(
        name=resolved_name,
        python=python if python is not None else DEFAULT_PYTHON,
        type_mode=type_mode if type_mode is not None else DEFAULT_TYPE_MODE,
        profile=profile if profile is not None else DEFAULT_PROFILE,
        no_git=bool(namespace.no_git),
        no_install_hooks=bool(namespace.no_install_hooks),
        no_github_actions=bool(namespace.no_github_actions),
        target=target,
        keep_on_error=bool(namespace.keep_on_error),
        force=bool(namespace.force),
        name_from_cwd=name is None,
        dry_run=bool(namespace.dry_run),
        playwright=namespace.playwright,
        skip_if_exists=bool(namespace.skip_if_exists),
    )


def _should_prompt(namespace: argparse.Namespace) -> bool:
    if namespace.defaults or namespace.no_input:
        return False
    return not any(
        (
            namespace.target is not None,
            namespace.name is not None,
            namespace.python is not None,
            namespace.type_mode is not None,
            namespace.profile is not None,
            namespace.no_git,
            namespace.no_install_hooks,
            namespace.no_github_actions,
            namespace.playwright is not None,
            namespace.keep_on_error,
            namespace.force,
            namespace.skip_if_exists,
            namespace.dry_run,
        )
    )


def _is_interactive() -> bool:
    return bool(sys.stdin and sys.stdout and sys.stdin.isatty() and sys.stdout.isatty())


def parse_args(argv: Sequence[str] | None = None) -> Options:
    namespace = _parser().parse_args(argv)
    return _options_from_namespace(namespace, Path.cwd())


def _write_stderr(text: str) -> None:
    """Write ``text`` to ``sys.stderr``, replacing characters unencodable by legacy consoles."""
    try:
        sys.stderr.write(text)
    except UnicodeEncodeError:
        encoding = sys.stderr.encoding or "utf-8"
        safe = text.encode(encoding, errors="replace").decode(encoding)
        sys.stderr.write(safe)
    sys.stderr.flush()


def _print_command_tail(error: CommandError) -> None:
    for line in error.output_tail:
        _write_stderr(f"  {line}\n")


def _fail(code: int, error: BaseException | None = None) -> int:
    """Print ``error: <error>`` to stderr and return ``code``."""
    if error is not None:
        print(f"error: {error}", file=sys.stderr)
        if isinstance(error, CommandError) and error.output_tail:
            _print_command_tail(error)
    return code


def _recovery_message(
    target: Path,
    *,
    created_root: bool,
    cleanup_status: str,
    cleanup_error: OSError | None,
) -> str:
    if cleanup_status == "cleaned":
        if created_root:
            return f"Cleaned up partial project directory: {target}"
        return f"Cleaned up partial files in: {target}"
    if cleanup_status == "kept":
        return f"Partial files remain at {target} (--keep-on-error was set)."
    if created_root:
        return (
            f"Partial files remain at {target} (cleanup failed: {cleanup_error}). "
            f"Remove {target} before retrying."
        )
    return (
        f"Partial files remain in {target} (cleanup failed: {cleanup_error}). "
        f"Remove the created files inside {target} or run reposeed --force before retrying."
    )


def _report_scaffold_error(failure: "ScaffoldError") -> int:
    cause = failure.cause
    if isinstance(cause, CommandError):
        code = cause.code
    elif isinstance(cause, KeyboardInterrupt):
        code = 130
    else:
        code = 1
    if not isinstance(cause, KeyboardInterrupt):
        print(f"error: {cause}", file=sys.stderr)
        if isinstance(cause, CommandError) and cause.output_tail:
            _print_command_tail(cause)
    print(
        _recovery_message(
            failure.target,
            created_root=failure.created_root,
            cleanup_status=failure.cleanup_status,
            cleanup_error=failure.cleanup_error,
        ),
        file=sys.stderr,
    )
    return code


def _inspect_parser(command: str, description: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=f"reposeed {command}",
        allow_abbrev=False,
        description=description,
    )
    parser.add_argument(
        "path",
        nargs="?",
        default=Path("."),
        type=Path,
        help="Project directory to inspect. Defaults to the current directory.",
    )
    parser.add_argument(
        "--only",
        action="append",
        default=[],
        metavar="PATTERN",
        help=(
            "Limit inspection to matching managed paths, directory prefixes, or globs (repeatable)."
        ),
    )
    return parser


def _run_inspect(command: str, args: Sequence[str]) -> int:
    description = (
        "Check a RepoSeed-generated project for pin and template drift."
        if command == "check"
        else "Show unified diffs and pin deltas for a RepoSeed-generated project."
    )
    try:
        namespace = _inspect_parser(command, description).parse_args(args)
        target: Path = namespace.path
        only: list[str] = namespace.only
    except KeyboardInterrupt:
        return 130

    from reposeed.check import run_check, run_diff
    from reposeed.metadata import MetadataError

    try:
        if command == "check":
            return run_check(target, only=only)
        return run_diff(target, only=only)
    except MetadataError as error:
        return _fail(2, error)
    except (VersionsError, TemplateError, OSError) as error:
        return _fail(1, error)
    except KeyboardInterrupt:
        return 130


def _update_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="reposeed update",
        allow_abbrev=False,
        description="Apply template and pin updates to a RepoSeed-generated project.",
    )
    parser.add_argument(
        "path",
        nargs="?",
        default=Path("."),
        type=Path,
        metavar="PATH",
        help="Project directory to update. Defaults to the current directory.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview planned file updates, conflicts, and pin changes without modifying disk.",
    )
    parser.add_argument(
        "--only",
        action="append",
        default=[],
        metavar="PATTERN",
        help=(
            "Limit updates to matching managed paths, directory prefixes, or globs (repeatable)."
        ),
    )
    parser.add_argument(
        "--allow-dirty",
        action="store_true",
        help="Allow updating a git repository with uncommitted changes.",
    )
    return parser


def _run_update(args: Sequence[str]) -> int:
    try:
        namespace = _update_parser().parse_args(args)
        target: Path = namespace.path
        dry_run = bool(namespace.dry_run)
        only: list[str] = namespace.only
        allow_dirty = bool(namespace.allow_dirty)
    except KeyboardInterrupt:
        return 130

    from reposeed.metadata import MetadataError
    from reposeed.update import UpdateError, run_update

    try:
        return run_update(target, only=only, dry_run=dry_run, allow_dirty=allow_dirty)
    except MetadataError as error:
        return _fail(2, error)
    except (UpdateError, VersionsError, TemplateError, OSError) as error:
        return _fail(1, error)
    except KeyboardInterrupt:
        return 130


def _run_create(options: Options, cwd: Path, home: Path) -> int:
    from reposeed.create import ScaffoldError, create  # imported late so tests can replace it

    try:
        create(options, SubprocessRunner(), cwd, home)
    except ScaffoldError as failure:
        return _report_scaffold_error(failure)
    except (SetupError, VersionsError, TemplateError) as error:
        return _fail(1, error)
    except CommandError as error:
        return _fail(error.code, error)
    except KeyboardInterrupt:
        return 130
    except OSError as error:
        return _fail(1, error)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    if raw_args and raw_args[0] in ("check", "diff"):
        return _run_inspect(raw_args[0], raw_args[1:])
    if raw_args and raw_args[0] == "update":
        return _run_update(raw_args[1:])

    try:
        # Path.cwd() fails when the working folder was deleted; nothing is written yet.
        namespace = _parser().parse_args(raw_args)
        cwd, home = Path.cwd(), Path.home()
        options = _options_from_namespace(namespace, cwd)
        if _should_prompt(namespace) and _is_interactive():
            prompted = prompt_options(options, TYPE_MODES)
            if prompted is None:
                print("Aborted.")
                return 130
            options = prompted
    except (KeyboardInterrupt, EOFError):
        return 130
    except OSError as error:
        return _fail(1, error)

    return _run_create(options, cwd, home)
