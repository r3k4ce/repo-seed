"""Interactive terminal setup wizard using only the Python standard library."""

from collections.abc import Callable, Collection, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING

from reposeed.config import PYTHON_VERSION_RE
from reposeed.naming import DEFAULT_PROJECT_NAME
from reposeed.profiles import PROFILES, Profile, uses_docker, uses_playwright
from reposeed.tools import SetupError

if TYPE_CHECKING:
    from reposeed.cli import Options
    from reposeed.update import FileAction, UpdatePlan

_PYTHON_VERSION_RE = PYTHON_VERSION_RE


def _prompt_choice(label: str, choices: Sequence[str], default: str) -> str:
    options_str = "/".join(choices)
    valid = {choice.lower(): choice for choice in choices}
    while True:
        raw = input(f"{label} ({options_str}) [{default}]: ").strip()
        if not raw:
            return default
        chosen = valid.get(raw.lower())
        if chosen is not None:
            return chosen
        print(f"Invalid choice '{raw}'. Choose one of: {', '.join(choices)}.")


def _prompt_profile(
    defaults: "Options",
    skip: Collection[str],
    check_profile_tools: Callable[[Profile], None] | None,
) -> tuple[str, Profile]:
    if "profile" in skip:
        profile = defaults.profile
        profile_spec = PROFILES[profile]
        if check_profile_tools is not None:
            check_profile_tools(profile_spec)
        return profile, profile_spec

    print("\nAvailable profiles:")
    width = max(len(profile_name) for profile_name in PROFILES)
    for profile_name, spec in PROFILES.items():
        print(f"  {profile_name:<{width}}  {spec.summary}")

    while True:
        profile = _prompt_choice("Profile", tuple(PROFILES), defaults.profile)
        profile_spec = PROFILES[profile]
        if check_profile_tools is not None:
            try:
                check_profile_tools(profile_spec)
            except SetupError as error:
                print(error)
                continue
        return profile, profile_spec


def _prompt_project_name(
    defaults: "Options",
    profile_spec: Profile,
    skip: Collection[str],
) -> tuple[str, bool, bool]:
    if "name" in skip:
        return defaults.name, defaults.name_from_cwd, False

    from reposeed.create import validate_project_name

    while True:
        raw = input(f"Project name [{defaults.name}]: ").strip()
        candidate = raw if raw else defaults.name
        candidate_from_cwd = False if raw else defaults.name_from_cwd
        try:
            _resolved, used_default_name = validate_project_name(
                candidate,
                profile_spec,
                allow_default_fallback=candidate_from_cwd,
                interactive=True,
            )
        except SetupError as error:
            print(error)
            continue
        return candidate, candidate_from_cwd, used_default_name


def _prompt_python(default: str) -> str:
    while True:
        raw = input(f"Python version [{default}]: ").strip()
        if not raw:
            return default
        if _PYTHON_VERSION_RE.fullmatch(raw):
            return raw
        print(f"Invalid Python version '{raw}'. Expected format like 3.12 or 3.12.5.")


def _prompt_bool(label: str, *, default: bool) -> bool:
    hint = "Y/n" if default else "y/N"
    while True:
        raw = input(f"{label} [{hint}]: ").strip().lower()
        if not raw:
            return default
        if raw in ("y", "yes"):
            return True
        if raw in ("n", "no"):
            return False
        print("Please answer 'y' or 'n'.")


def _format_bool(value: bool) -> str:
    return "yes" if value else "no"


def _prompt_optional_features(
    defaults: "Options",
    profile_spec: Profile,
    skip: Collection[str],
) -> tuple[bool | None, bool | None]:
    playwright: bool | None = defaults.playwright if profile_spec.needs_node else None
    if profile_spec.needs_node and "playwright" not in skip:
        playwright = _prompt_bool(
            "Add Playwright E2E tests?",
            default=uses_playwright(profile_spec, defaults.playwright),
        )
    docker: bool | None = defaults.docker if profile_spec.supports_docker else None
    if profile_spec.supports_docker and "docker" not in skip:
        docker = _prompt_bool(
            "Add Docker support?",
            default=uses_docker(profile_spec, defaults.docker),
        )
    return playwright, docker


def _print_summary(
    chosen: "Options",
    profile_spec: Profile,
    *,
    title: str = "Summary:",
    used_default_name: bool = False,
) -> None:
    print(f"\n{title}")
    display_name = (
        f'{DEFAULT_PROJECT_NAME} (fallback for "{chosen.name}")'
        if used_default_name
        else chosen.name
    )
    print(f"  Project name:   {display_name}")
    print(f"  Profile:        {chosen.profile}")
    print(f"  Python version: {chosen.python}")
    print(f"  Pyright mode:   {chosen.type_mode}")
    print(f"  Version format: {chosen.version_format}")
    print(f"  Git init:       {_format_bool(not chosen.no_git)}")
    if chosen.no_git:
        print("  Pre-commit:     skipped (git disabled)")
    else:
        print(f"  Pre-commit:     {_format_bool(not chosen.no_install_hooks)}")
    print(f"  GitHub Actions: {_format_bool(not chosen.no_github_actions)}")
    if profile_spec.needs_node and chosen.playwright is not None:
        print(f"  Playwright E2E: {_format_bool(chosen.playwright)}")
    if profile_spec.supports_docker and chosen.docker is not None:
        print(f"  Docker:         {_format_bool(chosen.docker)}")


def _collect_options(
    defaults: "Options",
    type_modes: Sequence[str],
    version_formats: Sequence[str],
    *,
    skip_fields: Collection[str] = (),
    check_profile_tools: Callable[[Profile], None] | None = None,
) -> tuple["Options", bool]:
    skip = frozenset(skip_fields)
    profile, profile_spec = _prompt_profile(defaults, skip, check_profile_tools)
    name, name_from_cwd, used_default_name = _prompt_project_name(defaults, profile_spec, skip)
    python = defaults.python if "python" in skip else _prompt_python(defaults.python)
    type_mode = (
        defaults.type_mode
        if "type_mode" in skip
        else _prompt_choice("Pyright type mode", type_modes, defaults.type_mode)
    )
    version_format = (
        defaults.version_format
        if "version_format" in skip
        else _prompt_choice("Version format", version_formats, defaults.version_format)
    )

    use_git = (
        not defaults.no_git
        if "no_git" in skip
        else _prompt_bool("Initialize git repository?", default=not defaults.no_git)
    )
    if not use_git:
        install_hooks = False
    elif "no_install_hooks" in skip:
        install_hooks = not defaults.no_install_hooks
    else:
        install_hooks = _prompt_bool(
            "Install pre-commit hooks?", default=not defaults.no_install_hooks
        )
    github_actions = (
        not defaults.no_github_actions
        if "no_github_actions" in skip
        else _prompt_bool(
            "Generate GitHub Actions workflow?", default=not defaults.no_github_actions
        )
    )
    playwright, docker = _prompt_optional_features(defaults, profile_spec, skip)

    chosen = replace(
        defaults,
        name=name,
        name_from_cwd=name_from_cwd,
        python=python,
        type_mode=type_mode,
        profile=profile,
        no_git=not use_git,
        no_install_hooks=not install_hooks,
        no_github_actions=not github_actions,
        playwright=playwright,
        version_format=version_format,
        docker=docker,
    )
    return chosen, used_default_name


def prompt_options(
    defaults: "Options",
    type_modes: Sequence[str],
    version_formats: Sequence[str] = ("0.0.0", "0.0"),
    *,
    skip_fields: Collection[str] = (),
    check_profile_tools: Callable[[Profile], None] | None = None,
) -> "Options | None":
    """Prompt the user step-by-step for scaffold options and confirm before running.

    Returns the confirmed ``Options``, or ``None`` if the user declines confirmation.
    """
    chosen, used_default_name = _collect_options(
        defaults,
        type_modes,
        version_formats,
        skip_fields=skip_fields,
        check_profile_tools=check_profile_tools,
    )
    _print_summary(chosen, PROFILES[chosen.profile], used_default_name=used_default_name)

    if not _prompt_bool("\nProceed with scaffolding?", default=True):
        return None
    return chosen


def _print_reconfigure_summary(chosen: "Options", profile_spec: Profile) -> None:
    print("\nSummary:")
    print(f"  Project name:   {chosen.name}")
    print(f"  Profile:        {chosen.profile}")
    print(f"  Python version: {chosen.python}")
    print(f"  Pyright mode:   {chosen.type_mode}")
    print(f"  Version format: {chosen.version_format}")
    print(f"  GitHub Actions: {_format_bool(not chosen.no_github_actions)}")
    if profile_spec.needs_node:
        playwright_enabled = uses_playwright(profile_spec, chosen.playwright)
        print(f"  Playwright E2E: {_format_bool(playwright_enabled)}")


def prompt_reconfigure(
    current: "Options",
    type_modes: Sequence[str],
    version_formats: Sequence[str] = ("0.0.0", "0.0"),
) -> "Options":
    """Prompt for mutable post-scaffold options starting from saved values."""
    profile_spec = PROFILES[current.profile]
    python = _prompt_python(current.python)
    type_mode = _prompt_choice("Pyright type mode", type_modes, current.type_mode)
    version_format = _prompt_choice("Version format", version_formats, current.version_format)
    github_actions = _prompt_bool(
        "Generate GitHub Actions workflow?", default=not current.no_github_actions
    )

    playwright: bool | None = current.playwright
    if profile_spec.needs_node:
        current_playwright = uses_playwright(profile_spec, current.playwright)
        chosen_playwright = _prompt_bool("Add Playwright E2E tests?", default=current_playwright)
        if chosen_playwright != current_playwright or current.playwright is not None:
            playwright = chosen_playwright

    chosen = replace(
        current,
        python=python,
        type_mode=type_mode,
        version_format=version_format,
        no_github_actions=not github_actions,
        playwright=playwright,
    )

    _print_reconfigure_summary(chosen, profile_spec)
    return chosen


def _prompt_one_action(
    plan: "UpdatePlan",
    action: "FileAction",
    *,
    index: int,
    total: int,
) -> str:
    from reposeed.update import format_action_diff, format_action_summary

    summary = format_action_summary(action, dry_run=True)
    print(f"\n[{index}/{total}] {summary}")
    while True:
        try:
            raw = input("Apply this change? [y/n/d/a/q]: ").strip().lower()
        except (KeyboardInterrupt, EOFError):
            return "quit"
        if raw in ("y", "yes"):
            return "yes"
        if raw in ("n", "no"):
            return "no"
        if raw in ("d", "diff"):
            print(f"\n{format_action_diff(plan, action)}")
            continue
        if raw in ("a", "all"):
            return "all"
        if raw in ("q", "quit"):
            return "quit"
        print("Please answer 'y' (yes), 'n' (no), 'd' (diff), 'a' (all), or 'q' (quit).")


def _prompt_select_actions(
    plan: "UpdatePlan",
    mutable_actions: Sequence["FileAction"],
) -> list[str] | None:
    accepted: list[str] = []
    total = len(mutable_actions)
    for index, action in enumerate(mutable_actions, start=1):
        choice = _prompt_one_action(plan, action, index=index, total=total)
        if choice == "yes":
            accepted.append(action.path)
        elif choice == "all":
            accepted.extend(item.path for item in mutable_actions[index - 1 :])
            return accepted
        elif choice == "quit":
            return None
    return accepted


def prompt_update_review(plan: "UpdatePlan") -> "UpdatePlan | None":
    """Display planned update summary and prompt to apply, abort, inspect diffs, or select files."""
    from reposeed.update import format_update_diff, format_update_plan, select_update_actions

    print(format_update_plan(plan, dry_run=False, preview=True))
    while True:
        try:
            raw = input("\nApply update? [y/n/d/s]: ").strip().lower()
        except (KeyboardInterrupt, EOFError):
            return None
        if raw in ("y", "yes"):
            return plan
        if raw in ("n", "no"):
            return None
        if raw in ("d", "diff"):
            diff_text = format_update_diff(plan)
            print(f"\n{diff_text}" if diff_text else "\nNo file diffs to display.")
            continue
        if raw in ("s", "select"):
            mutable_actions = [action for action in plan.actions if action.kind != "keep"]
            if not mutable_actions:
                print("No file changes to select.")
                continue
            accepted = _prompt_select_actions(plan, mutable_actions)
            if accepted is None:
                return None
            return select_update_actions(plan, accepted)
        print("Please answer 'y' (yes), 'n' (no), 'd' (diff), or 's' (select).")


def _prompt_link_action() -> str:
    while True:
        raw = input("\nWrite .reposeed.json with these settings? [Y/n/e]: ").strip().lower()
        if not raw or raw in ("y", "yes"):
            return "yes"
        if raw in ("n", "no"):
            return "no"
        if raw in ("e", "edit"):
            return "edit"
        print("Please answer 'y', 'n', or 'e' to edit.")


def prompt_link_options(
    detected: "Options",
    type_modes: Sequence[str],
    version_formats: Sequence[str] = ("0.0.0", "0.0"),
) -> "Options | None":
    """Display detected link settings and prompt to confirm, edit, or abort."""
    _print_summary(detected, PROFILES[detected.profile], title="Detected settings:")
    action = _prompt_link_action()
    if action == "yes":
        return detected
    if action == "no":
        return None
    chosen, used_default_name = _collect_options(detected, type_modes, version_formats)
    _print_summary(chosen, PROFILES[chosen.profile], used_default_name=used_default_name)
    if not _prompt_bool("\nWrite .reposeed.json?", default=True):
        return None
    return chosen
