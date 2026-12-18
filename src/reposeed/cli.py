"""Command-line interface."""

import argparse
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from reposeed import __version__
from reposeed.profiles import PROFILES
from reposeed.render import TemplateError
from reposeed.rollback import MARKER_NAME
from reposeed.tools import CommandError, SetupError, SubprocessRunner
from reposeed.versions import VersionsError

TYPE_MODES = ("off", "basic", "standard", "strict")


@dataclass(frozen=True)
class Options:
    name: str
    python: str
    type_mode: str
    profile: str
    no_git: bool
    no_install_hooks: bool
    no_github_actions: bool
    force: bool = False


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="reposeed",
        allow_abbrev=False,
        description="Seed a clean, checked, agent-ready repo from the current directory.",
    )
    parser.add_argument("--name", help="Project name. Defaults to the current directory name.")
    parser.add_argument(
        "--python", default="3.12", help="Python version for uv init. Defaults to 3.12."
    )
    parser.add_argument(
        "--type-mode",
        choices=TYPE_MODES,
        default="standard",
        help="Pyright mode. Defaults to standard.",
    )
    parser.add_argument(
        "--profile",
        choices=tuple(PROFILES),
        default="base",
        help="Scaffold profile. Defaults to base.",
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
    parser.add_argument(
        "--force",
        action="store_true",
        help="Clean up leftover scaffold files and overwrite existing project paths.",
    )
    parser.add_argument("--version", action="version", version=f"reposeed {__version__}")
    return parser


def parse_args(argv: Sequence[str] | None = None) -> Options:
    namespace = _parser().parse_args(argv)
    name: str | None = namespace.name
    return Options(
        name=name if name is not None else Path.cwd().name,
        python=namespace.python,
        type_mode=namespace.type_mode,
        profile=namespace.profile,
        no_git=namespace.no_git,
        no_install_hooks=namespace.no_install_hooks,
        no_github_actions=namespace.no_github_actions,
        force=namespace.force,
    )


ROLLED_BACK = "Partial files were rolled back. Run reposeed again to retry."
INCOMPLETE = "Could not clean up all partial files; delete them manually or run reposeed --force."


def _cleanup_failed(cwd: Path) -> bool:
    try:
        return (cwd / MARKER_NAME).exists()
    except OSError:
        return True


def _fail(
    code: int,
    error: BaseException | None = None,
    *,
    rolled_back: bool = False,
    incomplete: bool = False,
) -> int:
    """Print ``error: <error>`` and, after a failed scaffold, rollback or cleanup guidance."""
    if error is not None:
        print(f"error: {error}", file=sys.stderr)
    if incomplete:
        print(INCOMPLETE, file=sys.stderr)
    elif rolled_back:
        print(ROLLED_BACK, file=sys.stderr)
    return code


def main(argv: Sequence[str] | None = None) -> int:
    try:
        # Path.cwd() fails when the working folder was deleted; nothing is written yet.
        options = parse_args(argv)
        cwd, home = Path.cwd(), Path.home()
    except KeyboardInterrupt:
        return 130
    except OSError as error:
        return _fail(1, error)

    from reposeed.create import create  # imported late so tests can replace it

    try:
        create(options, SubprocessRunner(), cwd, home)
    except (SetupError, VersionsError, TemplateError) as error:
        return _fail(1, error)
    except CommandError as error:
        incomplete = _cleanup_failed(cwd)
        return _fail(error.code, error, rolled_back=not incomplete, incomplete=incomplete)
    except KeyboardInterrupt:
        incomplete = _cleanup_failed(cwd)
        return _fail(130, rolled_back=not incomplete, incomplete=incomplete)
    except OSError as error:
        incomplete = _cleanup_failed(cwd)
        return _fail(1, error, rolled_back=not incomplete, incomplete=incomplete)
    return 0
