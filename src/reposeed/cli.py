"""Command-line interface."""

import argparse
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from reposeed import __version__
from reposeed.profiles import PROFILES
from reposeed.prompt import prompt_options
from reposeed.render import TemplateError
from reposeed.tools import CommandError, SetupError, SubprocessRunner
from reposeed.versions import VersionsError

TYPE_MODES = ("off", "basic", "standard", "strict")
DEFAULT_PYTHON = "3.12"
DEFAULT_TYPE_MODE = "standard"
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


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="reposeed",
        allow_abbrev=False,
        description="Seed a clean, checked, agent-ready repo from the current directory.",
    )
    parser.add_argument("--name", help="Project name. Defaults to the current directory name.")
    parser.add_argument(
        "--python",
        default=None,
        help=f"Python version for uv init. Defaults to {DEFAULT_PYTHON}.",
    )
    parser.add_argument(
        "--type-mode",
        choices=TYPE_MODES,
        default=None,
        help=f"Pyright mode. Defaults to {DEFAULT_TYPE_MODE}.",
    )
    parser.add_argument(
        "--profile",
        choices=tuple(PROFILES),
        default=None,
        help=f"Scaffold profile. Defaults to {DEFAULT_PROFILE}.",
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
        "--defaults",
        action="store_true",
        help="Use default options without interactive prompts.",
    )
    parser.add_argument(
        "--no-input",
        action="store_true",
        help="Disable interactive prompts and use default options.",
    )
    parser.add_argument("--version", action="version", version=f"reposeed {__version__}")
    return parser


def _options_from_namespace(namespace: argparse.Namespace, cwd: Path) -> Options:
    name: str | None = namespace.name
    python: str | None = namespace.python
    type_mode: str | None = namespace.type_mode
    profile: str | None = namespace.profile
    return Options(
        name=name if name is not None else cwd.name,
        python=python if python is not None else DEFAULT_PYTHON,
        type_mode=type_mode if type_mode is not None else DEFAULT_TYPE_MODE,
        profile=profile if profile is not None else DEFAULT_PROFILE,
        no_git=bool(namespace.no_git),
        no_install_hooks=bool(namespace.no_install_hooks),
        no_github_actions=bool(namespace.no_github_actions),
    )


def _should_prompt(namespace: argparse.Namespace) -> bool:
    if namespace.defaults or namespace.no_input:
        return False
    return not any(
        (
            namespace.name is not None,
            namespace.python is not None,
            namespace.type_mode is not None,
            namespace.profile is not None,
            namespace.no_git,
            namespace.no_install_hooks,
            namespace.no_github_actions,
        )
    )


def _is_interactive() -> bool:
    return bool(sys.stdin and sys.stdout and sys.stdin.isatty() and sys.stdout.isatty())


def parse_args(argv: Sequence[str] | None = None) -> Options:
    namespace = _parser().parse_args(argv)
    return _options_from_namespace(namespace, Path.cwd())


INCOMPLETE = "The project folder is incomplete; delete it and run reposeed again."


def _fail(code: int, error: BaseException | None = None, *, incomplete: bool = False) -> int:
    """Print ``error: <error>`` and, once files may exist, the incomplete-folder hint."""
    if error is not None:
        print(f"error: {error}", file=sys.stderr)
    if incomplete:
        print(INCOMPLETE, file=sys.stderr)
    return code


def main(argv: Sequence[str] | None = None) -> int:
    try:
        # Path.cwd() fails when the working folder was deleted; nothing is written yet.
        namespace = _parser().parse_args(argv)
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

    from reposeed.create import create  # imported late so tests can replace it

    try:
        create(options, SubprocessRunner(), cwd, home)
    except (SetupError, VersionsError, TemplateError) as error:
        return _fail(1, error)
    except CommandError as error:
        return _fail(error.code, error, incomplete=True)
    except KeyboardInterrupt:
        return _fail(130, incomplete=True)
    except OSError as error:
        return _fail(1, error, incomplete=True)
    return 0
