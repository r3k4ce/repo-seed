"""Project creation: runs one profile from ``profiles.py`` in a target folder."""

import keyword
import os
import stat
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol, runtime_checkable

from reposeed._paths import read_bytes_nofollow, validate_target_path
from reposeed.metadata import METADATA_FILE, write_metadata
from reposeed.naming import (
    DEFAULT_PROJECT_NAME,
    DEFAULT_RUFF_TARGET,
    normalize_project_name,
    package_name,
    parse_ruff_target,
    project_name,
)
from reposeed.profiles import (
    PIN_PACKAGES,
    PROFILES,
    Profile,
    UvAdd,
    active_files,
    docker_context,
    playwright_context,
    uses_docker,
    uses_playwright,
)
from reposeed.render import (
    TemplateError,
    append_file,
    normalize_lf,
    read_template,
    render,
    write_file,
)
from reposeed.rollback import MARKER_NAME, RollbackTracker, cleanup_incomplete
from reposeed.tools import CommandError, Runner, SetupError, require_node, require_uv
from reposeed.versions import VersionsError, bundled_versions

if TYPE_CHECKING:
    from reposeed.cli import Options

CleanupStatus = Literal["cleaned", "kept", "failed"]

# Folders of the split layout, relative to the project root.
BACKEND = "backend"
FRONTEND = "frontend"

# Shared runner helper rendered into scripts/check.py and scripts/fix.py.
SCRIPT_RUNNER_TEMPLATE = "scripts/_runner.py"

# Maximum number of blocking entries shown when refusing a non-empty folder.
_MAX_SAMPLE_ENTRIES = 5

# Message and commands (run from the project root) for each hook style.
_HOOKS: dict[str, tuple[str, tuple[tuple[str, ...], ...]]] = {
    "per_tool": (
        "Installing pre-commit and pre-push hooks...",
        (
            (
                "uv",
                "run",
                "pre-commit",
                "install",
                "--hook-type",
                "pre-commit",
                "--hook-type",
                "pre-push",
            ),
        ),
    ),
    "pre_push": (
        "Installing pre-commit and pre-push hooks...",
        (
            (
                "uv",
                "--project",
                BACKEND,
                "run",
                "pre-commit",
                "install",
                "--hook-type",
                "pre-commit",
                "--hook-type",
                "pre-push",
            ),
        ),
    ),
}


class ScaffoldError(Exception):
    """A failure that happened after scaffolding began mutating the target folder."""

    def __init__(
        self,
        cause: BaseException,
        target: Path,
        *,
        created_root: bool,
        cleanup_status: CleanupStatus,
        cleanup_error: OSError | None = None,
    ) -> None:
        self.cause = cause
        self.target = target
        self.created_root = created_root
        self.cleanup_status = cleanup_status
        self.cleanup_error = cleanup_error
        super().__init__(str(cause))


@dataclass(frozen=True)
class _Preflight:
    profile: Profile
    root: Path
    versions: Mapping[str, str]
    context: dict[str, str]
    header: str
    used_default_name: bool
    used_default_ruff_target: bool


def _say(message: str) -> None:
    # Flush so our lines stay in order with the output of the tools we run.
    print(message, flush=True)


def _warn(message: str) -> None:
    print(f"Warning: {message}", file=sys.stderr, flush=True)


def _pin(versions: Mapping[str, str], key: str) -> str:
    if key not in versions:
        raise VersionsError(f"versions.env is missing {key}.")
    return versions[key]


def validate_project_name(
    raw_name: str,
    profile: Profile,
    *,
    allow_default_fallback: bool = False,
    interactive: bool = False,
) -> tuple[str, bool]:
    """Normalize and validate ``raw_name`` against ``profile`` rules.

    Returns ``(normalized_project_name, used_default_name)``.
    """
    normalized = normalize_project_name(raw_name)
    if normalized is not None:
        project, used_default_name = normalized, False
    elif allow_default_fallback:
        project, used_default_name = DEFAULT_PROJECT_NAME, True
    else:
        guidance = (
            "Enter a project name with ASCII letters or digits."
            if interactive
            else "Pass --name with a valid project name."
        )
        raise SetupError(f'"{raw_name}" contains no ASCII letters or digits. {guidance}')

    _check_names(profile, project, interactive=interactive)
    return project, used_default_name


def validate_target_folder(options: "Options", cwd: Path, home: Path) -> Path:
    """Resolve the target folder for ``options`` and validate that it can be scaffolded."""
    root = _resolve_root(options, cwd)
    _check_folder(root, home, force=options.force, skip_if_exists=options.skip_if_exists)
    return root


def validate_uv(runner: Runner, versions: Mapping[str, str] | None = None) -> Mapping[str, str]:
    """Verify ``uv`` meets ``UV_MIN`` and return the loaded bundled versions mapping."""
    resolved_versions = bundled_versions() if versions is None else versions
    uv_min = _pin(resolved_versions, "UV_MIN")
    require_uv(runner, uv_min)
    return resolved_versions


def validate_profile_tools(
    profile: Profile, runner: Runner, versions: Mapping[str, str] | None = None
) -> None:
    """Verify profile-specific external tools (such as Node.js for frontend profiles)."""
    if not profile.needs_node:
        return
    resolved_versions = bundled_versions() if versions is None else versions
    node_min = _pin(resolved_versions, "NODE_MIN")
    require_node(runner, node_min, profile.name)


def _resolve_root(options: "Options", cwd: Path) -> Path:
    if options.target is None:
        return cwd
    return options.target if options.target.is_absolute() else cwd / options.target


def build_context(
    profile: Profile, options: "Options", versions: Mapping[str, str]
) -> dict[str, str]:
    project = project_name(options.name)
    parsed_target = parse_ruff_target(options.python)
    ruff_target = parsed_target or DEFAULT_RUFF_TARGET
    return _context(profile, options, project, ruff_target, versions)


def _context(
    profile: Profile,
    options: "Options",
    project: str,
    ruff_target: str,
    versions: Mapping[str, str],
) -> dict[str, str]:
    package = package_name(project)
    context = {
        "PROFILE": profile.name,
        "PROJECT_NAME": project,
        "PACKAGE_NAME": package,
        "BACKEND_PACKAGE_NAME": f"{package}_{BACKEND}",
        "PYTHON_VERSION": options.python,
        "RUFF_TARGET": ruff_target,
        "TYPE_MODE": options.type_mode,
        "INITIAL_VERSION": options.version_format,
        "NPM_INITIAL_VERSION": "0.0.0",
        "SCRIPT_RUNNER": normalize_lf(read_template(SCRIPT_RUNNER_TEMPLATE)).rstrip("\n"),
    }
    context.update({f"PIN_{key}": value for key, value in versions.items()})
    context.update(profile.template_context)
    context.update(
        playwright_context(
            profile,
            enabled=uses_playwright(profile, options.playwright),
            versions=versions,
        )
    )
    context.update(
        docker_context(
            profile,
            enabled=uses_docker(profile, options.docker),
            python=options.python,
            project=project,
        )
    )
    return context


def _check_existing_dir(root: Path, *, force: bool, skip_if_exists: bool = False) -> None:
    if not root.is_dir():
        raise SetupError(f"Target path exists and is not a directory: {root}")
    if force:
        return
    marker = root / MARKER_NAME
    if marker.exists() or marker.is_symlink():
        raise SetupError(
            f"{MARKER_NAME} exists from an incomplete run. "
            "Run reposeed --force to clean up and retry."
        )
    if skip_if_exists:
        return
    entries = sorted(entry.name for entry in root.iterdir())
    if entries:
        sample = ", ".join(entries[:_MAX_SAMPLE_ENTRIES])
        if len(entries) > _MAX_SAMPLE_ENTRIES:
            sample += f" (+{len(entries) - _MAX_SAMPLE_ENTRIES} more)"
        raise SetupError(
            f"Target directory is not empty ({sample}). "
            "Run reposeed in an empty directory or pass a new target folder path, "
            "e.g. 'reposeed my-app'."
        )


def _check_folder(
    root: Path, home: Path, *, force: bool = False, skip_if_exists: bool = False
) -> None:
    resolved_home = home.resolve()
    if root.resolve() == resolved_home:
        raise SetupError(
            f"Refusing to scaffold directly in HOME: {resolved_home}. "
            "Create and enter a project directory first."
        )
    if root.exists() or root.is_symlink():
        _check_existing_dir(root, force=force, skip_if_exists=skip_if_exists)
        return
    for parent in root.parents:
        if parent.exists() or parent.is_symlink():
            if not parent.is_dir():
                raise SetupError(f"Parent path is not a directory: {parent}")
            break


def _check_names(profile: Profile, project: str, *, interactive: bool = False) -> None:
    """Refuse names that would generate a project unable to import or install itself."""
    if profile.layout == "single":
        uv_project, package = project, package_name(project)
    else:
        uv_project, package = f"{project}-{BACKEND}", f"{package_name(project)}_{BACKEND}"
    if not package.isidentifier() or keyword.iskeyword(package):
        guidance = (
            "Enter a name that starts with a letter and is not a Python keyword."
            if interactive
            else "Pass --name with a name that starts with a letter and is not a Python keyword."
        )
        raise SetupError(
            f'"{package}" is not a valid Python package name (from project name "{project}"). '
            f"{guidance}"
        )
    installed = {project_name(PIN_PACKAGES[key]) for add in profile.uv_adds for key in add.pins}
    if uv_project in installed:
        guidance = (
            "Enter a different name." if interactive else "Pass --name with a different name."
        )
        raise SetupError(
            f'The project name "{uv_project}" is also the name of a package RepoSeed installs. '
            f"{guidance}"
        )


@dataclass(frozen=True)
class _PlannedFile:
    dest: str
    mode: Literal["write", "append"]
    text: str


@dataclass(frozen=True)
class _PlannedCommand:
    command: tuple[str, ...]
    cwd: str


def _preflight(options: "Options", runner: Runner, cwd: Path, home: Path) -> _Preflight:
    """Run all read-only validations before touching the filesystem."""
    profile = PROFILES[options.profile]
    if options.playwright is not None and not profile.needs_node:
        raise SetupError(
            "--playwright/--no-playwright only applies to profiles with a frontend (web, game)."
        )
    if options.docker is not None and not profile.supports_docker:
        raise SetupError("--docker/--no-docker is not supported for the desktop profile.")
    root = validate_target_folder(options, cwd, home)
    project, used_default_name = validate_project_name(
        options.name, profile, allow_default_fallback=options.name_from_cwd
    )

    versions = bundled_versions()
    for add in profile.uv_adds:
        for key in add.pins:
            _pin(versions, key)

    validate_uv(runner, versions)
    validate_profile_tools(profile, runner, versions)

    parsed_target = parse_ruff_target(options.python)
    ruff_target = parsed_target or DEFAULT_RUFF_TARGET
    context = _context(profile, options, project, ruff_target, versions)
    header = render(profile.header, context, source=f"{profile.name} header")
    return _Preflight(
        profile=profile,
        root=root,
        versions=versions,
        context=context,
        header=header,
        used_default_name=used_default_name,
        used_default_ruff_target=parsed_target is None,
    )


def _uv_add_command(add: UvAdd, versions: Mapping[str, str], *, frozen: bool = False) -> list[str]:
    pins = [f"{PIN_PACKAGES[key]}=={_pin(versions, key)}" for key in add.pins]
    return [
        "uv",
        "add",
        *(["--frozen"] if frozen else []),
        *(["--dev"] if add.dev else []),
        *pins,
    ]


@runtime_checkable
class _PrefixedRunner(Protocol):
    def run_prefixed(self, command: Sequence[str], cwd: Path, prefix: str) -> None: ...


@runtime_checkable
class _TerminableRunner(Protocol):
    def terminate_active(self) -> None: ...


@runtime_checkable
class _OutputRunner(Protocol):
    def write_line(self, line: str) -> None: ...


@dataclass(frozen=True)
class _SplitContext:
    prefix: str
    cancel: threading.Event
    output_lock: threading.Lock


def _say_step(message: str, runner: Runner, split: _SplitContext | None) -> None:
    if split is None:
        _say(message)
    elif isinstance(runner, _OutputRunner):
        runner.write_line(message)
    else:
        with split.output_lock:
            _say(message)


def _run_command(
    runner: Runner, command: Sequence[str], cwd: Path, *, prefix: str | None = None
) -> None:
    if prefix is not None and isinstance(runner, _PrefixedRunner):
        runner.run_prefixed(command, cwd, prefix)
        return
    runner.run(command, cwd)


def _terminate_active(runner: Runner) -> None:
    if isinstance(runner, _TerminableRunner):
        runner.terminate_active()


def _plan_files(
    profile: Profile, options: "Options", context: Mapping[str, str]
) -> list[_PlannedFile]:
    planned: list[_PlannedFile] = []
    for spec in active_files(profile, options):
        text = render(read_template(spec.template), context, source=spec.template)
        dest = render(spec.dest, context, source=spec.dest)
        planned.append(_PlannedFile(dest=dest, mode=spec.mode, text=text))
    return planned


def _write_files(
    prepared: _Preflight,
    options: "Options",
    tracker: RollbackTracker | None,
    *,
    dest_predicate: Callable[[str], bool] | None = None,
) -> None:
    for item in _plan_files(prepared.profile, options, prepared.context):
        if dest_predicate is not None and not dest_predicate(item.dest):
            continue
        path = prepared.root / item.dest
        if options.skip_if_exists and tracker is not None and tracker.is_preexisting(path):
            _say(f"Skipping existing file: {item.dest}")
            continue
        if tracker is not None:
            tracker.backup(path)
            tracker.register_path(path)
        if item.mode == "append":
            append_file(path, item.text, root=prepared.root)
        else:
            write_file(path, item.text, root=prepared.root)


def _install_hooks(profile: Profile, options: "Options", runner: Runner, root: Path) -> None:
    if options.no_git or options.no_install_hooks:
        return
    validate_target_path(root / ".git", root)
    if not (root / ".git").is_dir():
        _warn("No .git directory found. Skipping hook installation.")
        return
    if profile.layout == "split":
        validate_target_path(root / BACKEND, root)
    message, commands = _HOOKS[profile.hooks]
    _say(message)
    for command in commands:
        runner.run(command, root)


def _python_dir(profile: Profile, root: Path) -> Path:
    """Folder holding the uv project: the root, or ``backend/`` in the split layout."""
    return root if profile.layout == "single" else root / BACKEND


def _init_python_command(profile: Profile, options: "Options", project: str) -> list[str]:
    # --no-workspace: a parent folder with a pyproject.toml must not adopt the new project.
    init = ["uv", "init", "--package", "--no-workspace", "--name"]
    if profile.layout == "single":
        init += [project, "--python", options.python]
        if options.no_git:
            init += ["--vcs", "none"]
    else:
        init += [f"{project}-{BACKEND}", "--python", options.python, "--vcs", "none", BACKEND]
    return init


def _set_initial_pyproject_version(pyproject: Path, version: str, *, root: Path) -> None:
    validate_target_path(pyproject, root)
    if not pyproject.is_file():
        return
    text = read_bytes_nofollow(pyproject).decode("utf-8")
    updated = text.replace('version = "0.1.0"', f'version = "{version}"', 1)
    if updated != text:
        write_file(pyproject, updated, root=root)


def _init_python(
    profile: Profile, options: "Options", project: str, runner: Runner, root: Path
) -> None:
    if profile.layout == "split":
        validate_target_path(root / BACKEND, root)
    if not options.no_git:
        validate_target_path(root / ".git", root)
    init = _init_python_command(profile, options, project)
    runner.run(init, root)
    _set_initial_pyproject_version(
        _python_dir(profile, root) / "pyproject.toml", options.version_format, root=root
    )
    if profile.layout == "single":
        return
    # The repository is the root folder, so git is set up here only after uv init succeeds.
    if not options.no_git:
        validate_target_path(root / ".git", root)
        if not (root / ".git").exists():
            if runner.which("git") is None:
                _warn("git was not found on PATH. Skipping git init.")
            else:
                runner.run(["git", "init"], root)


def _frontend_commands(profile: Profile, *, playwright: bool) -> list[_PlannedCommand]:
    commands: list[_PlannedCommand] = []
    if profile.npm_install:
        commands.append(
            _PlannedCommand(("npm", "install", "--no-audit", "--legacy-peer-deps"), FRONTEND)
        )
    if playwright:
        commands.append(
            _PlannedCommand(("npm", "exec", "playwright", "install", "chromium"), FRONTEND)
        )
    return commands


def _install_backend(
    prepared: _Preflight,
    runner: Runner,
    *,
    tracker: RollbackTracker | None = None,
    split: _SplitContext | None = None,
) -> None:
    profile = prepared.profile
    python_dir = _python_dir(profile, prepared.root)
    prefix = split.prefix if split is not None else None
    last_uv_add = len(profile.uv_adds) - 1
    for index, add in enumerate(profile.uv_adds):
        if split is not None and split.cancel.is_set():
            return
        if add.message:
            _say_step(add.message, runner, split)
        if profile.layout == "split":
            validate_target_path(python_dir, prepared.root)
        _run_command(
            runner,
            _uv_add_command(add, prepared.versions, frozen=index < last_uv_add),
            python_dir,
            prefix=prefix,
        )
        if tracker is not None:
            tracker.sync()


def _plan_commands(
    prepared: _Preflight,
    options: "Options",
    runner: Runner,
) -> list[_PlannedCommand]:
    profile = prepared.profile
    project = prepared.context["PROJECT_NAME"]
    versions = prepared.versions
    root = prepared.root
    commands: list[_PlannedCommand] = []
    has_git = runner.which("git") is not None
    commands.append(_PlannedCommand(tuple(_init_python_command(profile, options, project)), "."))
    if (
        profile.layout == "split"
        and not options.no_git
        and has_git
        and not (root / ".git").exists()
    ):
        commands.append(_PlannedCommand(("git", "init"), "."))

    python_cwd = "." if profile.layout == "single" else BACKEND
    last_uv_add = len(profile.uv_adds) - 1
    for index, add in enumerate(profile.uv_adds):
        commands.append(
            _PlannedCommand(
                tuple(_uv_add_command(add, versions, frozen=index < last_uv_add)),
                python_cwd,
            )
        )

    commands.extend(
        _frontend_commands(profile, playwright=uses_playwright(profile, options.playwright))
    )

    will_have_git = (root / ".git").is_dir() or (
        not options.no_git and (profile.layout == "single" or has_git)
    )
    if not options.no_install_hooks and will_have_git:
        _, hook_commands = _HOOKS[profile.hooks]
        commands.extend(_PlannedCommand(command, ".") for command in hook_commands)
    return commands


def _dry_run(prepared: _Preflight, options: "Options", runner: Runner) -> None:
    profile = prepared.profile
    context = prepared.context
    planned_files = _plan_files(profile, options, context)
    planned_commands = _plan_commands(prepared, options, runner)

    names = f"project={context['PROJECT_NAME']}, package={context['PACKAGE_NAME']}"
    if profile.layout == "split":
        names += f", backend_package={context['BACKEND_PACKAGE_NAME']}"

    _say(f"Dry run: {prepared.header}")
    _say(f"Target: {prepared.root}")
    _say(f"Names: {names}")
    _say(f"\nPlanned files ({len(planned_files)}):")
    for item in planned_files:
        dest_path = prepared.root / item.dest
        is_existing = dest_path.exists() or dest_path.is_symlink()
        mode = "skip" if options.skip_if_exists and is_existing else item.mode
        _say(f"  [{mode}] {item.dest}")
    _say(f"\nSkipped commands ({len(planned_commands)}):")
    for cmd in planned_commands:
        _say(f"  [{cmd.cwd}] {' '.join(cmd.command)}")
    _say("\nDry run complete. No files were written and no commands were executed.")


def _install_frontend(
    profile: Profile,
    runner: Runner,
    root: Path,
    *,
    playwright: bool,
    split: _SplitContext,
) -> None:
    frontend = root / FRONTEND
    if profile.npm_install:
        if split.cancel.is_set():
            return
        _say_step("Installing frontend dependencies...", runner, split)
        validate_target_path(frontend, root)
        _run_command(
            runner,
            ["npm", "install", "--no-audit", "--legacy-peer-deps"],
            frontend,
            prefix=split.prefix,
        )
    if playwright:
        if split.cancel.is_set():
            return
        _say_step("Installing Playwright Chromium...", runner, split)
        validate_target_path(frontend, root)
        _run_command(
            runner,
            ["npm", "exec", "playwright", "install", "chromium"],
            frontend,
            prefix=split.prefix,
        )


def _wait_first_error(
    ordered: tuple[Future[None], Future[None]],
    runner: Runner,
    cancel: threading.Event,
) -> BaseException | None:
    pending: set[Future[None]] = set(ordered)
    first_error: BaseException | None = None
    try:
        while pending:
            done, pending = wait(pending, return_when=FIRST_COMPLETED)
            for future in ordered:
                if future in done and first_error is None:
                    exc = future.exception()
                    if exc is not None:
                        first_error = exc
                        cancel.set()
                        _terminate_active(runner)
    except KeyboardInterrupt:
        cancel.set()
        _terminate_active(runner)
        wait(ordered)
        raise
    return first_error


def _install_split_dependencies(prepared: _Preflight, runner: Runner, *, playwright: bool) -> None:
    profile = prepared.profile
    validate_target_path(prepared.root / BACKEND, prepared.root)
    validate_target_path(prepared.root / FRONTEND, prepared.root)
    cancel = threading.Event()
    output_lock = threading.Lock()
    backend_split = _SplitContext(prefix=BACKEND, cancel=cancel, output_lock=output_lock)
    frontend_split = _SplitContext(prefix=FRONTEND, cancel=cancel, output_lock=output_lock)

    with ThreadPoolExecutor(max_workers=2) as executor:
        backend_future = executor.submit(
            _install_backend,
            prepared,
            runner,
            split=backend_split,
        )
        frontend_future = executor.submit(
            _install_frontend,
            profile,
            runner,
            prepared.root,
            playwright=playwright,
            split=frontend_split,
        )
        first_error = _wait_first_error((backend_future, frontend_future), runner, cancel)
    if first_error is not None:
        raise first_error


def _unlink_file(path: Path) -> None:
    try:
        path.unlink()
    except PermissionError:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        path.unlink()


def _remove_tree(path: Path) -> None:
    if path.is_symlink() or not path.is_dir():
        _unlink_file(path)
        return
    for entry in list(path.iterdir()):
        _remove_tree(entry)
    try:
        path.rmdir()
    except PermissionError:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
        path.rmdir()


def _missing_dirs(root: Path) -> list[Path]:
    """Return ``root`` and any missing ancestor directories, deepest first."""
    missing: list[Path] = []
    current = root
    while not current.exists():
        missing.append(current)
        if current.parent == current:
            break
        current = current.parent
    return missing


def _cleanup_target(root: Path, created_dirs: Sequence[Path]) -> None:
    if not created_dirs:
        return
    if root.exists():
        _remove_tree(root)
    for parent in created_dirs[1:]:
        if parent.exists():
            parent.rmdir()


def _done_message(
    profile: Profile,
    context: Mapping[str, str],
    options: "Options",
    root: Path,
    cwd: Path,
) -> str:
    steps = [
        render(step, context, source=f"{profile.name} next_steps") for step in profile.next_steps
    ]
    if options.target is not None and root.resolve() != cwd.resolve():
        display = str(options.target)
        if any(ch.isspace() for ch in display):
            display = f'"{display}"'
        if len(steps) == 1:
            return f"Done. Next: cd {display} && {steps[0]}"
        steps = [f"cd {display}", *steps]
    elif len(steps) == 1:
        return f"Done. Next: {steps[0]}"
    lines = "\n".join(f"  {step}" for step in steps)
    return f"Done. Next:\n{lines}"


def _backup_known_files(
    profile: Profile,
    options: "Options",
    context: Mapping[str, str],
    root: Path,
    tracker: RollbackTracker,
) -> None:
    """Back up pre-existing files that ``uv init`` or ``_write_files`` may modify."""
    for name in (".gitignore", "README.md", ".python-version"):
        tracker.backup(root / name)
    for spec in active_files(profile, options):
        tracker.backup(root / render(spec.dest, context, source=spec.dest))


def _watch_scopes(profile: Profile) -> tuple[str, ...]:
    """Return the directories subprocesses may modify for scoped rollback tracking."""
    if profile.layout == "split":
        return ("", BACKEND, FRONTEND, ".git/hooks")
    return ("", ".git/hooks")


def _init_package_init(prepared: _Preflight) -> Path:
    """Return the package ``__init__.py`` path that ``uv init --package`` creates."""
    python_dir = _python_dir(prepared.profile, prepared.root)
    package_key = "PACKAGE_NAME" if prepared.profile.layout == "single" else "BACKEND_PACKAGE_NAME"
    return python_dir / "src" / prepared.context[package_key] / "__init__.py"


def _write_metadata(
    prepared: _Preflight,
    options: "Options",
    tracker: RollbackTracker | None,
) -> None:
    metadata_path = prepared.root / METADATA_FILE
    if tracker is not None:
        tracker.backup(metadata_path)
        tracker.register_path(metadata_path)
    write_metadata(
        prepared.root,
        prepared.profile,
        options,
        prepared.versions,
        context=prepared.context,
    )


def _sync_tracker(tracker: RollbackTracker | None) -> None:
    if tracker is not None:
        tracker.sync()


def _warn_defaults(prepared: _Preflight, options: "Options") -> None:
    if prepared.used_default_name:
        _warn(
            f'Directory name "{options.name}" contains no ASCII letters or digits; '
            f'using default project name "{prepared.context["PROJECT_NAME"]}".'
        )
    if prepared.used_default_ruff_target:
        _warn(
            f'Could not parse a major.minor version from --python "{options.python}"; '
            f'using default Ruff target "{DEFAULT_RUFF_TARGET}".'
        )


def _scaffold_files_and_deps(
    prepared: _Preflight,
    options: "Options",
    runner: Runner,
    tracker: RollbackTracker | None,
) -> None:
    if prepared.profile.layout == "split":
        playwright_enabled = uses_playwright(prepared.profile, options.playwright)
        frontend_prefix = f"{FRONTEND}/"
        _write_files(
            prepared,
            options,
            tracker,
            dest_predicate=lambda dest: dest.startswith(frontend_prefix),
        )
        _sync_tracker(tracker)
        _install_split_dependencies(prepared, runner, playwright=playwright_enabled)
        _sync_tracker(tracker)
        _write_files(
            prepared,
            options,
            tracker,
            dest_predicate=lambda dest: not dest.startswith(frontend_prefix),
        )
        _write_metadata(prepared, options, tracker)
        _sync_tracker(tracker)
        return

    _install_backend(prepared, runner, tracker=tracker)
    _write_files(prepared, options, tracker)
    _write_metadata(prepared, options, tracker)
    _sync_tracker(tracker)


def _handle_scaffold_failure(
    error: BaseException,
    options: "Options",
    root: Path,
    created_dirs: Sequence[Path],
    tracker: RollbackTracker | None,
) -> ScaffoldError:
    created_root = bool(created_dirs)
    cleanup_error: OSError | None = None
    if options.keep_on_error:
        cleanup_status: CleanupStatus = "kept"
    elif created_root:
        try:
            _cleanup_target(root, created_dirs)
            cleanup_status = "cleaned"
        except OSError as exc:
            cleanup_status = "failed"
            cleanup_error = exc
    elif tracker is not None and tracker.rollback():
        cleanup_status = "cleaned"
    else:
        cleanup_status = "failed"
        cleanup_error = OSError("could not clean up all partial files")
    return ScaffoldError(
        error,
        root,
        created_root=created_root,
        cleanup_status=cleanup_status,
        cleanup_error=cleanup_error,
    )


def create(options: "Options", runner: Runner, cwd: Path, home: Path) -> None:
    prepared = _preflight(options, runner, cwd, home)
    root = prepared.root
    if options.dry_run:
        _dry_run(prepared, options, runner)
        return
    created_dirs = _missing_dirs(root)
    created_root = bool(created_dirs)
    if created_root:
        root.mkdir(parents=True, exist_ok=False)

    tracker: RollbackTracker | None = None
    try:
        _warn_defaults(prepared, options)
        _say(prepared.header)
        if options.force and not created_root:
            cleanup_incomplete(root, prepared.profile.fresh_paths)
        if not created_root:
            tracker = RollbackTracker(root, watch_scopes=_watch_scopes(prepared.profile))
            tracker.start()
            _backup_known_files(prepared.profile, options, prepared.context, root, tracker)
            tracker.register_path(_init_package_init(prepared))
        _init_python(prepared.profile, options, prepared.context["PROJECT_NAME"], runner, root)
        if options.skip_if_exists and tracker is not None:
            tracker.restore_backups()
        _sync_tracker(tracker)
        _scaffold_files_and_deps(prepared, options, runner, tracker)
        _install_hooks(prepared.profile, options, runner, root)
    except (
        CommandError,
        KeyboardInterrupt,
        OSError,
        SetupError,
        VersionsError,
        TemplateError,
    ) as error:
        raise _handle_scaffold_failure(error, options, root, created_dirs, tracker) from error

    if tracker is not None:
        tracker.commit()
    _say(f"\n{_done_message(prepared.profile, prepared.context, options, root, cwd)}")
