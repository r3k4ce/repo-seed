"""Command-line interface."""

import argparse
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from reposeed import __version__
from reposeed.config import (
    DEFAULT_PROFILE,
    DEFAULT_PYTHON,
    DEFAULT_TYPE_MODE,
    TYPE_MODES,
    ConfigError,
    resolve_defaults,
)
from reposeed.profiles import PROFILES
from reposeed.prompt import (
    prompt_link_options,
    prompt_options,
    prompt_reconfigure,
    prompt_update_review,
)
from reposeed.render import TemplateError
from reposeed.tools import CommandError, SetupError, SubprocessRunner
from reposeed.versions import VersionsError

if TYPE_CHECKING:
    from reposeed.create import ScaffoldError
    from reposeed.update import UpdateRollbackError

VERSION_FORMATS = ("0.0.0", "0.0")
DEFAULT_VERSION_FORMAT = "0.0.0"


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
    version_format: str = DEFAULT_VERSION_FORMAT
    skip_if_exists: bool = False
    docker: bool | None = None
    exclude: tuple[str, ...] = ()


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


def _add_toggle_flags(parser: argparse.ArgumentParser) -> None:
    toggles = (
        (
            "no_git",
            "--no-git",
            "Skip git initialization.",
            "--git",
            "Initialize a git repository (overrides config/env).",
        ),
        (
            "no_install_hooks",
            "--no-install-hooks",
            "Skip pre-commit and pre-push hook installation.",
            "--install-hooks",
            "Install pre-commit and pre-push hooks (overrides config/env).",
        ),
        (
            "no_github_actions",
            "--no-github-actions",
            "Skip GitHub Actions workflow generation.",
            "--github-actions",
            "Generate GitHub Actions workflow (overrides config/env).",
        ),
    )
    for dest, neg_flag, neg_help, pos_flag, pos_help in toggles:
        group = parser.add_mutually_exclusive_group()
        group.add_argument(neg_flag, dest=dest, action="store_true", default=None, help=neg_help)
        group.add_argument(pos_flag, dest=dest, action="store_false", default=None, help=pos_help)


def _add_config_flags(parser: argparse.ArgumentParser) -> None:
    config_group = parser.add_mutually_exclusive_group()
    config_group.add_argument(
        "--config",
        metavar="PATH",
        default=None,
        help="Load default options from a JSON config file instead of the user config file.",
    )
    config_group.add_argument(
        "--no-config",
        action="store_true",
        help="Ignore the default user config file.",
    )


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
            "  reposeed link [PATH]    Link an existing repository by generating .reposeed.json.\n"
            "  reposeed recopy [PATH]  Re-apply managed templates from scratch (update --force).\n"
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
        "--version-format",
        choices=VERSION_FORMATS,
        default=None,
        help=(
            "Initial version format for CHANGELOG.md and pyproject.toml "
            "(0.0.0 or 0.0). Defaults to 0.0.0."
        ),
    )
    parser.add_argument(
        "--profile",
        choices=tuple(PROFILES),
        default=None,
        help="Scaffold profile (see profiles below). Defaults to base.",
    )
    _add_toggle_flags(parser)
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
    docker_group = parser.add_mutually_exclusive_group()
    docker_group.add_argument(
        "--docker",
        dest="docker",
        action="store_true",
        default=None,
        help="Include a Dockerfile and .dockerignore (base/web/game profiles; default off).",
    )
    docker_group.add_argument(
        "--no-docker",
        dest="docker",
        action="store_false",
        default=None,
        help="Skip Dockerfile generation (base/web/game profiles).",
    )
    _add_config_flags(parser)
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
    prompt_group = parser.add_mutually_exclusive_group()
    prompt_group.add_argument(
        "--defaults",
        action="store_true",
        help="Use default options without interactive prompts.",
    )
    prompt_group.add_argument(
        "--no-input",
        action="store_true",
        help="Disable interactive prompts and use default options.",
    )
    prompt_group.add_argument(
        "-i",
        "--interactive",
        action="store_true",
        help="Force the interactive setup wizard for all options (requires a terminal).",
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="PATTERN",
        help=(
            "Record managed paths, directory prefixes, or globs to exclude from future "
            "check, diff, and update runs (repeatable)."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview planned files and commands without modifying disk or running tools.",
    )
    parser.add_argument("--version", action="version", version=f"reposeed {__version__}")
    return parser


def _resolve_option(cli_value: str | None, config_value: str | None, fallback: str) -> str:
    if cli_value is not None:
        return cli_value
    if config_value is not None:
        return config_value
    return fallback


def _resolve_bool_option(cli_value: bool | None, config_value: bool | None) -> bool:
    if cli_value is not None:
        return cli_value
    if config_value is not None:
        return config_value
    return False


def _options_from_namespace(
    namespace: argparse.Namespace,
    cwd: Path,
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Options:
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
    version_format: str | None = namespace.version_format

    raw_config: str | None = namespace.config
    config_path: Path | None = None
    if raw_config is not None:
        candidate = Path(raw_config)
        config_path = candidate if candidate.is_absolute() else cwd / candidate

    raw_exclude: list[str] = namespace.exclude
    exclude: tuple[str, ...] = ()
    if raw_exclude:
        from reposeed.metadata import MetadataError, normalize_exclude_patterns

        try:
            exclude = normalize_exclude_patterns(raw_exclude, source="--exclude")
        except MetadataError as error:
            raise ConfigError(str(error)) from error

    defaults = resolve_defaults(
        config_path=config_path,
        no_config=bool(namespace.no_config),
        env=env,
        home=home,
    )
    return Options(
        name=resolved_name,
        python=_resolve_option(namespace.python, defaults.python, DEFAULT_PYTHON),
        type_mode=_resolve_option(namespace.type_mode, defaults.type_mode, DEFAULT_TYPE_MODE),
        profile=_resolve_option(namespace.profile, defaults.profile, DEFAULT_PROFILE),
        no_git=_resolve_bool_option(namespace.no_git, defaults.no_git),
        no_install_hooks=_resolve_bool_option(
            namespace.no_install_hooks, defaults.no_install_hooks
        ),
        no_github_actions=_resolve_bool_option(
            namespace.no_github_actions, defaults.no_github_actions
        ),
        target=target,
        keep_on_error=bool(namespace.keep_on_error),
        force=bool(namespace.force),
        name_from_cwd=name is None,
        dry_run=bool(namespace.dry_run),
        playwright=namespace.playwright,
        version_format=version_format if version_format is not None else DEFAULT_VERSION_FORMAT,
        skip_if_exists=bool(namespace.skip_if_exists),
        docker=namespace.docker,
        exclude=exclude,
    )


def _explicit_fields(namespace: argparse.Namespace) -> frozenset[str]:
    candidates = (
        ("name", namespace.name is not None),
        ("profile", namespace.profile is not None),
        ("python", namespace.python is not None),
        ("type_mode", namespace.type_mode is not None),
        ("version_format", namespace.version_format is not None),
        ("no_git", namespace.no_git is not None),
        ("no_install_hooks", namespace.no_install_hooks is not None),
        ("no_github_actions", namespace.no_github_actions is not None),
        ("playwright", namespace.playwright is not None),
        ("docker", namespace.docker is not None),
    )
    return frozenset(field for field, supplied in candidates if supplied)


def _promptable_fields(options: Options, explicit_fields: frozenset[str]) -> frozenset[str]:
    fields = {
        "name",
        "profile",
        "python",
        "type_mode",
        "version_format",
        "no_git",
        "no_github_actions",
    }
    if not ("no_git" in explicit_fields and options.no_git):
        fields.add("no_install_hooks")
    profile_spec = PROFILES[options.profile]
    if profile_spec.needs_node:
        fields.add("playwright")
    if profile_spec.supports_docker:
        fields.add("docker")
    return frozenset(fields)


def _should_prompt(
    namespace: argparse.Namespace,
    options: Options,
    explicit_fields: frozenset[str],
) -> bool:
    if namespace.defaults or namespace.no_input:
        return False
    if namespace.interactive:
        return True
    return not (_promptable_fields(options, explicit_fields) <= explicit_fields)


def _is_interactive() -> bool:
    return bool(sys.stdin and sys.stdout and sys.stdin.isatty() and sys.stdout.isatty())


def parse_args(argv: Sequence[str] | None = None) -> Options:
    namespace = _parser().parse_args(argv)
    return _options_from_namespace(namespace, Path.cwd(), home=Path.home())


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


def _update_recovery_message(
    target: Path,
    *,
    cleanup_status: str,
    cleanup_error: OSError | None,
    backup_dir: Path | None,
) -> str:
    from reposeed.rollback import MARKER_NAME

    if cleanup_status == "cleaned":
        return f"Rolled back update changes in: {target}"
    backup_note = f" Backup snapshots remain at {backup_dir}." if backup_dir is not None else ""
    return (
        f"Rollback failed in {target} ({cleanup_error}). "
        f"Check {target / MARKER_NAME} and restore affected files before retrying."
        f"{backup_note}"
    )


def _report_update_rollback_error(failure: "UpdateRollbackError") -> int:
    cause = failure.cause
    code = 130 if isinstance(cause, KeyboardInterrupt) else 1
    if not isinstance(cause, KeyboardInterrupt):
        print(f"error: {cause}", file=sys.stderr)
    print(
        _update_recovery_message(
            failure.target,
            cleanup_status=failure.cleanup_status,
            cleanup_error=failure.cleanup_error,
            backup_dir=failure.backup_dir,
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
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="PATTERN",
        help=(
            "Skip matching managed paths, directory prefixes, or globs for this run (repeatable)."
        ),
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Include starter files when paired with --only.",
    )
    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Emit machine-readable JSON output (schema_version 1).",
    )
    if command == "diff":
        parser.add_argument(
            "-e",
            "--exit-code",
            action="store_true",
            help="Exit with status 1 when drift is detected (0 when clean).",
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
        exclude: list[str] = namespace.exclude
        force = bool(namespace.force)
        json_output = bool(namespace.json_output)
        exit_code = bool(namespace.exit_code) if command == "diff" else False
    except KeyboardInterrupt:
        return 130

    from reposeed.check import FilterError, InspectOptions, run_check, run_diff
    from reposeed.metadata import MetadataError

    inspect_options = InspectOptions(
        only=tuple(only),
        exclude=tuple(exclude),
        include_starter=force,
        json_output=json_output,
        exit_code=exit_code,
    )
    try:
        if command == "check":
            return run_check(target, inspect_options)
        return run_diff(target, inspect_options)
    except (MetadataError, FilterError) as error:
        return _fail(2, error)
    except (VersionsError, TemplateError, OSError) as error:
        return _fail(1, error)
    except KeyboardInterrupt:
        return 130


def _add_update_common_args(parser: argparse.ArgumentParser, *, action_label: str) -> None:
    parser.add_argument(
        "path",
        nargs="?",
        default=Path("."),
        type=Path,
        metavar="PATH",
        help=f"Project directory to {action_label}. Defaults to the current directory.",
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
            f"Limit {action_label} to matching managed paths, directory prefixes, or globs "
            "(repeatable)."
        ),
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="PATTERN",
        help=(
            f"Skip matching managed paths, directory prefixes, or globs during {action_label} "
            "(repeatable)."
        ),
    )
    parser.add_argument(
        "--save-exclude",
        action="store_true",
        help=f"Merge CLI --exclude patterns into .reposeed.json when applying the {action_label}.",
    )
    parser.add_argument(
        "--allow-dirty",
        action="store_true",
        help=f"Allow running {action_label} on a git repository with uncommitted changes.",
    )
    parser.add_argument(
        "--no-sync-deps",
        action="store_true",
        help="Skip running 'uv add' for changed Python pins and keep recorded pins unchanged.",
    )
    parser.add_argument(
        "--python",
        default=None,
        help="Override the saved Python version (for example, 3.13 or 3.13.1).",
    )
    parser.add_argument(
        "--type-mode",
        choices=TYPE_MODES,
        default=None,
        help="Override the saved Pyright type-checking strictness.",
    )
    parser.add_argument(
        "--version-format",
        choices=VERSION_FORMATS,
        default=None,
        help="Override the saved initial version format (0.0.0 or 0.0).",
    )
    gh_group = parser.add_mutually_exclusive_group()
    gh_group.add_argument(
        "--github-actions",
        dest="no_github_actions",
        action="store_false",
        default=None,
        help="Enable GitHub Actions workflow generation.",
    )
    gh_group.add_argument(
        "--no-github-actions",
        dest="no_github_actions",
        action="store_true",
        default=None,
        help="Disable GitHub Actions workflow generation and remove unmodified workflow files.",
    )
    pw_group = parser.add_mutually_exclusive_group()
    pw_group.add_argument(
        "--playwright",
        dest="playwright",
        action="store_true",
        default=None,
        help="Enable Playwright E2E tests (web/game profiles).",
    )
    pw_group.add_argument(
        "--no-playwright",
        dest="playwright",
        action="store_false",
        default=None,
        help="Disable Playwright E2E tests and remove unmodified Playwright files (web/game).",
    )
    parser.add_argument(
        "-i",
        "--reconfigure",
        action="store_true",
        help="Interactively reconfigure mutable project options before updating.",
    )
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="Apply planned updates without interactive confirmation.",
    )
    parser.add_argument(
        "--no-input",
        action="store_true",
        help="Disable interactive confirmation prompts.",
    )


def _update_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="reposeed update",
        allow_abbrev=False,
        description="Apply template and pin updates to a RepoSeed-generated project.",
    )
    _add_update_common_args(parser, action_label="update")
    parser.add_argument(
        "--force",
        action="store_true",
        help=(
            "Overwrite conflicting write-mode files, reconcile modified append-mode blocks, "
            "delete modified deactivated files, and allow targeting starter files with --only."
        ),
    )
    parser.add_argument(
        "--conflict",
        choices=("inline", "rej", "skip"),
        default="inline",
        help=(
            "How to handle 3-way merge conflicts: inline markers, .rej patch files, or skip "
            "(default: inline)."
        ),
    )
    return parser


def _recopy_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="reposeed recopy",
        allow_abbrev=False,
        description=(
            "Re-apply managed templates from scratch, overwriting managed write-mode files, "
            "reconciling append-mode blocks, and deleting deactivated files."
        ),
    )
    _add_update_common_args(parser, action_label="recopy")
    return parser


def _resolve_update_target_options(
    target: Path,
    namespace: argparse.Namespace,
    *,
    reconfigure: bool,
) -> Options | None:
    from reposeed.metadata import load_metadata
    from reposeed.update import OptionOverrides, UpdateError, resolve_target_options

    overrides = OptionOverrides(
        python=namespace.python,
        type_mode=namespace.type_mode,
        version_format=namespace.version_format,
        no_github_actions=namespace.no_github_actions,
        playwright=namespace.playwright,
    )
    if reconfigure and not _is_interactive():
        raise UpdateError("--reconfigure requires an interactive terminal.")
    if not overrides.has_any and not reconfigure:
        return None
    metadata = load_metadata(target)
    target_options = resolve_target_options(metadata, overrides)
    if reconfigure:
        return prompt_reconfigure(target_options, TYPE_MODES, VERSION_FORMATS)
    return target_options


def _execute_update_namespace(
    namespace: argparse.Namespace,
    *,
    force: bool,
    conflict: str = "inline",
) -> int:
    target: Path = namespace.path
    dry_run = bool(namespace.dry_run)
    only: list[str] = namespace.only
    exclude: list[str] = namespace.exclude
    save_exclude = bool(namespace.save_exclude)
    allow_dirty = bool(namespace.allow_dirty)
    sync_deps = not bool(namespace.no_sync_deps)
    reconfigure = bool(namespace.reconfigure)
    no_prompt = bool(namespace.yes or namespace.no_input or dry_run)

    from reposeed.check import FilterError
    from reposeed.metadata import MetadataError
    from reposeed.update import (
        ConflictMode,
        UpdateError,
        UpdateOptions,
        UpdateRollbackError,
        run_update,
    )

    resolved_conflict: ConflictMode
    if conflict == "rej":
        resolved_conflict = "rej"
    elif conflict == "skip":
        resolved_conflict = "skip"
    else:
        resolved_conflict = "inline"

    try:
        target_options = _resolve_update_target_options(target, namespace, reconfigure=reconfigure)
        review_plan = prompt_update_review if (not no_prompt and _is_interactive()) else None
        return run_update(
            target,
            UpdateOptions(
                only=tuple(only),
                exclude=tuple(exclude),
                save_exclude=save_exclude,
                dry_run=dry_run,
                allow_dirty=allow_dirty,
                force=force,
                conflict=resolved_conflict,
                sync_deps=sync_deps,
                target_options=target_options,
            ),
            review_plan=review_plan,
        )
    except (MetadataError, FilterError) as error:
        return _fail(2, error)
    except UpdateRollbackError as failure:
        return _report_update_rollback_error(failure)
    except (UpdateError, VersionsError, TemplateError, OSError) as error:
        return _fail(1, error)
    except (KeyboardInterrupt, EOFError):
        return 130


def _run_update(args: Sequence[str]) -> int:
    try:
        namespace = _update_parser().parse_args(args)
    except KeyboardInterrupt:
        return 130
    return _execute_update_namespace(
        namespace,
        force=bool(namespace.force),
        conflict=str(namespace.conflict),
    )


def _run_recopy(args: Sequence[str]) -> int:
    try:
        namespace = _recopy_parser().parse_args(args)
    except KeyboardInterrupt:
        return 130
    return _execute_update_namespace(namespace, force=True)


def _link_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="reposeed link",
        allow_abbrev=False,
        description=(
            "Link an existing repository by auto-detecting options and writing .reposeed.json."
        ),
    )
    parser.add_argument(
        "path",
        nargs="?",
        default=Path("."),
        type=Path,
        metavar="PATH",
        help="Existing project directory to link. Defaults to the current directory.",
    )
    parser.add_argument(
        "--profile",
        choices=tuple(PROFILES),
        default=None,
        help="Override the detected scaffold profile.",
    )
    parser.add_argument("--name", default=None, help="Override the detected project name.")
    parser.add_argument("--python", default=None, help="Override the detected Python version.")
    parser.add_argument(
        "--type-mode",
        choices=TYPE_MODES,
        default=None,
        help="Override the detected Pyright type-checking mode.",
    )
    parser.add_argument(
        "--version-format",
        choices=VERSION_FORMATS,
        default=None,
        help="Override the detected initial version format (0.0.0 or 0.0).",
    )
    _add_toggle_flags(parser)
    playwright_group = parser.add_mutually_exclusive_group()
    playwright_group.add_argument(
        "--playwright",
        dest="playwright",
        action="store_true",
        default=None,
        help="Record Playwright E2E support as enabled.",
    )
    playwright_group.add_argument(
        "--no-playwright",
        dest="playwright",
        action="store_false",
        default=None,
        help="Record Playwright E2E support as disabled.",
    )
    docker_group = parser.add_mutually_exclusive_group()
    docker_group.add_argument(
        "--docker",
        dest="docker",
        action="store_true",
        default=None,
        help="Record Docker support as enabled.",
    )
    docker_group.add_argument(
        "--no-docker",
        dest="docker",
        action="store_false",
        default=None,
        help="Record Docker support as disabled.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite an existing .reposeed.json file.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the formatted .reposeed.json metadata without writing to disk.",
    )
    parser.add_argument(
        "--defaults",
        action="store_true",
        help="Accept detected options without interactive confirmation.",
    )
    parser.add_argument(
        "--no-input",
        action="store_true",
        help="Disable interactive confirmation prompts.",
    )
    return parser


def _run_link(args: Sequence[str]) -> int:
    try:
        namespace = _link_parser().parse_args(args)
        target: Path = namespace.path
        dry_run = bool(namespace.dry_run)
        force = bool(namespace.force)
        no_prompt = bool(namespace.no_input or namespace.defaults or dry_run)
    except KeyboardInterrupt:
        return 130

    from reposeed.link import (
        LinkError,
        LinkOverrides,
        detect_options,
        run_link,
        validate_link_target,
    )

    overrides = LinkOverrides(
        profile=namespace.profile,
        name=namespace.name,
        python=namespace.python,
        type_mode=namespace.type_mode,
        no_git=namespace.no_git,
        no_install_hooks=namespace.no_install_hooks,
        no_github_actions=namespace.no_github_actions,
        playwright=namespace.playwright,
        docker=namespace.docker,
        version_format=namespace.version_format,
    )

    try:
        validate_link_target(target, force=force, dry_run=dry_run)
        options = detect_options(target, overrides)
        if not no_prompt and _is_interactive():
            confirmed = prompt_link_options(options, TYPE_MODES, VERSION_FORMATS)
            if confirmed is None:
                print("Aborted.")
                return 130
            options = confirmed
        return run_link(target, options, dry_run=dry_run, force=force)
    except LinkError as error:
        return _fail(2, error)
    except (VersionsError, TemplateError, OSError) as error:
        return _fail(1, error)
    except (KeyboardInterrupt, EOFError):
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


def _run_interactive_prompt(
    namespace: argparse.Namespace,
    options: Options,
    explicit_fields: frozenset[str],
    cwd: Path,
    home: Path,
) -> Options | None:
    from reposeed.create import validate_profile_tools, validate_target_folder, validate_uv

    runner = SubprocessRunner()
    validate_target_folder(options, cwd, home)
    versions = validate_uv(runner)
    skip_fields = frozenset[str]() if namespace.interactive else explicit_fields
    return prompt_options(
        options,
        TYPE_MODES,
        VERSION_FORMATS,
        skip_fields=skip_fields,
        check_profile_tools=lambda spec: validate_profile_tools(spec, runner, versions),
    )


def _dispatch_subcommand(raw_args: Sequence[str]) -> int | None:
    if not raw_args:
        return None
    cmd, rest = raw_args[0], raw_args[1:]
    if cmd in ("check", "diff"):
        return _run_inspect(cmd, rest)
    handlers = {
        "link": _run_link,
        "recopy": _run_recopy,
        "update": _run_update,
    }
    handler = handlers.get(cmd)
    return None if handler is None else handler(rest)


def main(argv: Sequence[str] | None = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    subcommand_code = _dispatch_subcommand(raw_args)
    if subcommand_code is not None:
        return subcommand_code

    try:
        # Path.cwd() fails when the working folder was deleted; nothing is written yet.
        namespace = _parser().parse_args(raw_args)
        cwd, home = Path.cwd(), Path.home()
        options = _options_from_namespace(namespace, cwd, home=home)
        if namespace.interactive and not _is_interactive():
            return _fail(2, SetupError("-i/--interactive requires an interactive terminal (TTY)."))
        explicit_fields = _explicit_fields(namespace)
        if _should_prompt(namespace, options, explicit_fields) and _is_interactive():
            prompted = _run_interactive_prompt(namespace, options, explicit_fields, cwd, home)
            if prompted is None:
                print("Aborted.")
                return 130
            options = prompted
    except (KeyboardInterrupt, EOFError):
        return 130
    except ConfigError as error:
        return _fail(2, error)
    except (SetupError, VersionsError, OSError) as error:
        return _fail(1, error)

    return _run_create(options, cwd, home)
