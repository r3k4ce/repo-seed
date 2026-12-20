"""Project creation: runs one profile from ``profiles.py`` in the current folder."""

import keyword
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from reposeed.naming import package_name, project_name, ruff_target
from reposeed.profiles import PIN_PACKAGES, PROFILES, Profile, UvAdd
from reposeed.render import append_file, read_template, render, write_file
from reposeed.tools import Runner, SetupError, require_node, require_uv
from reposeed.versions import VersionsError, bundled_versions

if TYPE_CHECKING:
    from reposeed.cli import Options

DONE = "Done. Next: uv run scripts/check.py"

# Folders of the split layout, relative to the project root.
BACKEND = "backend"
FRONTEND = "frontend"

# Message and commands (run from the project root) for each hook style.
_HOOKS: dict[str, tuple[str, tuple[tuple[str, ...], ...]]] = {
    "per_tool": (
        "Installing pre-commit and pre-push hooks...",
        (
            ("uv", "run", "pre-commit", "install"),
            ("uv", "run", "pre-commit", "install", "--hook-type", "pre-push"),
        ),
    ),
    "pre_push": (
        "Installing pre-push hook...",
        (
            (
                "uv",
                "--project",
                BACKEND,
                "run",
                "pre-commit",
                "install",
                "--hook-type",
                "pre-push",
            ),
        ),
    ),
}


def _say(message: str) -> None:
    # Flush so our lines stay in order with the output of the tools we run.
    print(message, flush=True)


def _warn(message: str) -> None:
    print(f"Warning: {message}", file=sys.stderr, flush=True)


def _pin(versions: Mapping[str, str], key: str) -> str:
    if key not in versions:
        raise VersionsError(f"versions.env is missing {key}.")
    return versions[key]


def _context(profile: Profile, options: "Options", versions: Mapping[str, str]) -> dict[str, str]:
    project = project_name(options.name)
    package = package_name(project)
    context = {
        "PROFILE": profile.name,
        "PROJECT_NAME": project,
        "PACKAGE_NAME": package,
        "BACKEND_PACKAGE_NAME": f"{package}_{BACKEND}",
        "PYTHON_VERSION": options.python,
        "RUFF_TARGET": ruff_target(options.python),
        "TYPE_MODE": options.type_mode,
    }
    context.update({f"PIN_{key}": value for key, value in versions.items()})
    return context


def _check_folder(profile: Profile, root: Path, home: Path) -> None:
    resolved_home = home.resolve()
    if root.resolve() == resolved_home:
        raise SetupError(
            f"Refusing to scaffold directly in HOME: {resolved_home}. "
            "Create and enter a project directory first."
        )
    for path in profile.fresh_paths:
        if (root / path).exists():
            raise SetupError(f"{path} already exists. Run this only in a fresh project directory.")


def _check_names(profile: Profile, project: str) -> None:
    """Refuse names that would generate a project unable to import or install itself."""
    if profile.layout == "single":
        uv_project, package = project, package_name(project)
    else:
        uv_project, package = f"{project}-{BACKEND}", f"{package_name(project)}_{BACKEND}"
    if not package.isidentifier() or keyword.iskeyword(package):
        raise SetupError(
            f'"{package}" is not a valid Python package name (from project name "{project}"). '
            "Pass --name with a name that starts with a letter and is not a Python keyword."
        )
    installed = {project_name(PIN_PACKAGES[key]) for add in profile.uv_adds for key in add.pins}
    if uv_project in installed:
        raise SetupError(
            f'The project name "{uv_project}" is also the name of a package RepoSeed installs. '
            "Pass --name with a different name."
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


def _uv_add_command(add: UvAdd, versions: Mapping[str, str]) -> list[str]:
    pins = [f"{PIN_PACKAGES[key]}=={_pin(versions, key)}" for key in add.pins]
    return ["uv", "add", *(["--dev"] if add.dev else []), *pins]


def _plan_files(
    profile: Profile, options: "Options", context: Mapping[str, str]
) -> list[_PlannedFile]:
    planned: list[_PlannedFile] = []
    for spec in profile.files:
        if spec.when == "github_actions" and options.no_github_actions:
            continue
        text = render(read_template(spec.template), context, source=spec.template)
        dest = render(spec.dest, context, source=spec.dest)
        planned.append(_PlannedFile(dest=dest, mode=spec.mode, text=text))
    return planned


def _write_files(
    profile: Profile, options: "Options", context: Mapping[str, str], root: Path
) -> None:
    for item in _plan_files(profile, options, context):
        path = root / item.dest
        if item.mode == "append":
            append_file(path, item.text)
        else:
            write_file(path, item.text)


def _install_hooks(profile: Profile, options: "Options", runner: Runner, root: Path) -> None:
    if options.no_install_hooks:
        return
    if not (root / ".git").is_dir():
        _warn("No .git directory found. Skipping hook installation.")
        return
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


def _init_python(
    profile: Profile, options: "Options", project: str, runner: Runner, root: Path
) -> None:
    if profile.layout == "split" and not options.no_git:
        # The repository is the root folder, so git is set up here, not by uv.
        if runner.which("git") is None:
            _warn("git was not found on PATH. Skipping git init.")
        else:
            runner.run(["git", "init"], root)
    runner.run(_init_python_command(profile, options, project), root)


def _frontend_commands(profile: Profile) -> list[_PlannedCommand]:
    commands: list[_PlannedCommand] = []
    if profile.npm_install:
        commands.append(
            _PlannedCommand(("npm", "install", "--no-audit", "--legacy-peer-deps"), FRONTEND)
        )
    if profile.playwright:
        commands.append(
            _PlannedCommand(("npm", "exec", "playwright", "install", "chromium"), FRONTEND)
        )
    return commands


def _install_frontend(profile: Profile, runner: Runner, root: Path) -> None:
    frontend = root / FRONTEND
    for item in _frontend_commands(profile):
        runner.run(item.command, frontend)


def _plan_commands(
    profile: Profile,
    options: "Options",
    project: str,
    versions: Mapping[str, str],
    runner: Runner,
    root: Path,
) -> list[_PlannedCommand]:
    commands: list[_PlannedCommand] = []
    has_git = runner.which("git") is not None
    if profile.layout == "split" and not options.no_git and has_git:
        commands.append(_PlannedCommand(("git", "init"), "."))
    commands.append(_PlannedCommand(tuple(_init_python_command(profile, options, project)), "."))

    python_cwd = "." if profile.layout == "single" else BACKEND
    for add in profile.uv_adds:
        commands.append(_PlannedCommand(tuple(_uv_add_command(add, versions)), python_cwd))

    commands.extend(_frontend_commands(profile))

    will_have_git = (root / ".git").is_dir() or (
        not options.no_git and (profile.layout == "single" or has_git)
    )
    if not options.no_install_hooks and will_have_git:
        _, hook_commands = _HOOKS[profile.hooks]
        for command in hook_commands:
            commands.append(_PlannedCommand(command, "."))
    return commands


def _dry_run(
    profile: Profile,
    options: "Options",
    context: Mapping[str, str],
    header: str,
    versions: Mapping[str, str],
    runner: Runner,
    root: Path,
) -> None:
    planned_files = _plan_files(profile, options, context)
    planned_commands = _plan_commands(
        profile, options, context["PROJECT_NAME"], versions, runner, root
    )

    names = f"project={context['PROJECT_NAME']}, package={context['PACKAGE_NAME']}"
    if profile.layout == "split":
        names += f", backend_package={context['BACKEND_PACKAGE_NAME']}"

    _say(f"Dry run: {header}")
    _say(f"Target: {root}")
    _say(f"Names: {names}")
    _say(f"\nPlanned files ({len(planned_files)}):")
    for item in planned_files:
        _say(f"  [{item.mode}] {item.dest}")
    _say(f"\nSkipped commands ({len(planned_commands)}):")
    for cmd in planned_commands:
        _say(f"  [{cmd.cwd}] {' '.join(cmd.command)}")
    _say("\nDry run complete. No files were written and no commands were executed.")


def create(options: "Options", runner: Runner, cwd: Path, home: Path) -> None:
    profile = PROFILES[options.profile]
    _check_folder(profile, cwd, home)
    _check_names(profile, project_name(options.name))

    versions = bundled_versions()
    require_uv(runner, _pin(versions, "UV_MIN"))
    if profile.needs_node:
        require_node(runner, _pin(versions, "NODE_MIN"), profile.name)

    context = _context(profile, options, versions)
    header = render(profile.header, context, source=f"{profile.name} header")
    if options.dry_run:
        _dry_run(profile, options, context, header, versions, runner, cwd)
        return

    _say(header)

    _init_python(profile, options, context["PROJECT_NAME"], runner, cwd)
    python_dir = _python_dir(profile, cwd)
    for add in profile.uv_adds:
        if add.message:
            _say(add.message)
        runner.run(_uv_add_command(add, versions), python_dir)

    _write_files(profile, options, context, cwd)
    _install_frontend(profile, runner, cwd)
    _install_hooks(profile, options, runner, cwd)
    _say(f"\n{DONE}")
