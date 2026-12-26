"""Adopt existing repositories by detecting options and writing ``.reposeed.json``."""

import json
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from reposeed.cli import DEFAULT_VERSION_FORMAT, TYPE_MODES, VERSION_FORMATS, Options
from reposeed.config import DEFAULT_PYTHON, DEFAULT_TYPE_MODE, PYTHON_VERSION_RE
from reposeed.metadata import (
    METADATA_FILE,
    UnsafePathError,
    build_metadata,
    format_metadata,
    read_contained_bytes,
    write_metadata,
)
from reposeed.profiles import PROFILES
from reposeed.versions import bundled_versions

if sys.version_info >= (3, 11):
    import tomllib

_SECTION_RE = re.compile(r"^\[([^\[\]]+)\]$")
_ARRAY_TABLE_RE = re.compile(r"^\[\[([^\[\]]+)\]\]$")
_KEY_VALUE_RE = re.compile(r"^([A-Za-z0-9_-]+)\s*=\s*(.*)$")
_QUOTED_STR_RE = re.compile(r'"((?:[^"\\]|\\.)*)"|\'([^\']*)\'')
_RUFF_TARGET_RE = re.compile(r"^py(\d)(\d+)$")
_DEP_NAME_SPLIT_RE = re.compile(r"[<>=!~;\[\s]")


class LinkError(ValueError):
    """Raised when ``reposeed link`` cannot validate or link a target directory."""


@dataclass(frozen=True)
class LinkOverrides:
    """Explicit CLI flag overrides applied on top of auto-detected repository options."""

    profile: str | None = None
    name: str | None = None
    python: str | None = None
    type_mode: str | None = None
    no_git: bool | None = None
    no_install_hooks: bool | None = None
    no_github_actions: bool | None = None
    playwright: bool | None = None
    docker: bool | None = None
    version_format: str | None = None


def _strip_toml_comment(line: str) -> str:
    """Remove a trailing ``#`` comment outside single- or double-quoted strings."""
    in_single = False
    in_double = False
    escaped = False
    for index, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if in_double and ch == "\\":
            escaped = True
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "'" and not in_double:
            in_single = not in_single
        elif ch == "#" and not in_single and not in_double:
            return line[:index]
    return line


def _parse_toml_string(raw: str) -> str | None:
    stripped = raw.strip()
    if len(stripped) < 2:
        return None
    if stripped[0] == '"' and stripped[-1] == '"':
        try:
            decoded: object = json.loads(stripped)
        except json.JSONDecodeError:
            return stripped[1:-1]
        return decoded if isinstance(decoded, str) else None
    if stripped[0] == "'" and stripped[-1] == "'":
        return stripped[1:-1]
    return None


def _parse_toml_string_list(raw: str) -> list[str]:
    items: list[str] = []
    for match in _QUOTED_STR_RE.finditer(raw):
        double_quoted, single_quoted = match.group(1), match.group(2)
        if single_quoted is not None:
            items.append(single_quoted)
        elif double_quoted is not None:
            parsed = _parse_toml_string(f'"{double_quoted}"')
            items.append(parsed if parsed is not None else double_quoted)
    return items


def _ensure_section(root: dict[str, object], dotted_name: str) -> dict[str, object]:
    current = root
    for part in dotted_name.split("."):
        key = part.strip().strip('"').strip("'")
        existing = current.get(key)
        if not isinstance(existing, dict):
            child: dict[str, object] = {}
            current[key] = child
            current = child
        else:
            current = cast(dict[str, object], existing)
    return current


def _assign_fallback_value(
    section: dict[str, object],
    key: str,
    raw_value: str,
) -> tuple[str, list[str]] | None:
    """Assign a scalar or list value into ``section``; return pending multiline array if open."""
    if raw_value.startswith("["):
        if "]" in raw_value:
            inner = raw_value[1 : raw_value.rfind("]")]
            section[key] = _parse_toml_string_list(inner)
            return None
        return key, [raw_value[1:]]
    parsed_str = _parse_toml_string(raw_value)
    if parsed_str is not None:
        section[key] = parsed_str
    return None


def _parse_pyproject_fallback(text: str) -> dict[str, object]:
    """Minimal stdlib-only TOML reader for Python 3.10 covering ``pyproject.toml`` fields."""
    data: dict[str, object] = {}
    current_section: dict[str, object] | None = data
    pending_array: tuple[str, list[str]] | None = None

    for raw_line in text.splitlines():
        line = _strip_toml_comment(raw_line).strip()
        if not line:
            continue
        if pending_array is not None:
            key, chunks = pending_array
            if "]" in line:
                chunks.append(line[: line.find("]")])
                if current_section is not None:
                    current_section[key] = _parse_toml_string_list("\n".join(chunks))
                pending_array = None
            else:
                chunks.append(line)
            continue
        if _ARRAY_TABLE_RE.match(line):
            current_section = None
            continue
        section_match = _SECTION_RE.match(line)
        if section_match is not None:
            current_section = _ensure_section(data, section_match.group(1))
            continue
        if current_section is None:
            continue
        kv_match = _KEY_VALUE_RE.match(line)
        if kv_match is not None:
            pending_array = _assign_fallback_value(
                current_section,
                kv_match.group(1),
                kv_match.group(2).strip(),
            )
    return data


def parse_pyproject_toml(text: str) -> dict[str, object]:
    """Parse ``pyproject.toml`` text using ``tomllib`` on 3.11+ or the 3.10 stdlib fallback."""
    if sys.version_info >= (3, 11):
        try:
            return dict(tomllib.loads(text))
        except tomllib.TOMLDecodeError:
            return {}
    return _parse_pyproject_fallback(text)


def _read_text_safe(root_real: Path, rel_path: str) -> str | None:
    try:
        raw = read_contained_bytes(root_real, rel_path)
    except (UnsafePathError, OSError):
        return None
    if raw is None:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _read_json_mapping(root_real: Path, rel_path: str) -> dict[str, object]:
    text = _read_text_safe(root_real, rel_path)
    if text is None:
        return {}
    try:
        parsed: object = json.loads(text)
    except json.JSONDecodeError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    raw_dict = cast(dict[object, object], parsed)
    return {key: value for key, value in raw_dict.items() if isinstance(key, str)}


def _read_pyproject(root_real: Path, rel_path: str) -> dict[str, object]:
    text = _read_text_safe(root_real, rel_path)
    if text is None:
        return {}
    return parse_pyproject_toml(text)


def _nested_mapping(data: Mapping[str, object], *keys: str) -> Mapping[str, object]:
    current: Mapping[str, object] = data
    for key in keys:
        next_val = current.get(key)
        if not isinstance(next_val, Mapping):
            return {}
        current = cast(Mapping[str, object], next_val)
    return current


def _package_json_has_dep(package_json: Mapping[str, object], dep_name: str) -> bool:
    target = dep_name.lower()
    for section_key in ("dependencies", "devDependencies"):
        section = _nested_mapping(package_json, section_key)
        if any(name.lower() == target for name in section):
            return True
    return False


def _pyproject_has_dep(pyproject: Mapping[str, object], dep_name: str) -> bool:
    project = _nested_mapping(pyproject, "project")
    deps = project.get("dependencies")
    if not isinstance(deps, list):
        return False
    target = dep_name.lower()
    for item in cast(list[object], deps):
        if not isinstance(item, str):
            continue
        pkg = _DEP_NAME_SPLIT_RE.split(item.strip(), maxsplit=1)[0].lower()
        if pkg == target:
            return True
    return False


def _has_desktop_main_window(root_real: Path) -> bool:
    src_dir = root_real / "src"
    if not src_dir.is_dir() or src_dir.is_symlink():
        return False
    try:
        entries = list(src_dir.iterdir())
    except OSError:
        return False
    for child in entries:
        if child.is_dir() and not child.is_symlink():
            rel = f"src/{child.name}/ui/main_window.py"
            if _read_text_safe(root_real, rel) is not None:
                return True
    return False


def _detect_profile(
    root_real: Path,
    frontend_pkg: Mapping[str, object],
    root_pyproject: Mapping[str, object],
) -> str:
    is_split = (root_real / "backend").is_dir() and (root_real / "frontend").is_dir()
    if is_split:
        has_game_scene = _read_text_safe(root_real, "frontend/src/game/GameScene.ts") is not None
        if has_game_scene or _package_json_has_dep(frontend_pkg, "phaser"):
            return "game"
        return "web"
    if _pyproject_has_dep(root_pyproject, "pyside6") or _has_desktop_main_window(root_real):
        return "desktop"
    return "base"


def _detect_name(
    root_real: Path,
    pyproject: Mapping[str, object],
    *,
    from_backend: bool,
) -> str:
    project = _nested_mapping(pyproject, "project")
    raw_name = project.get("name")
    if isinstance(raw_name, str) and raw_name.strip():
        cleaned = raw_name.strip()
        if from_backend and cleaned.endswith("-backend") and len(cleaned) > len("-backend"):
            return cleaned[: -len("-backend")]
        return cleaned
    return root_real.name


def _extract_python_version(raw: str) -> str | None:
    match = PYTHON_VERSION_RE.search(raw)
    return match.group(0) if match is not None else None


def _detect_python_from_file(root_real: Path, rel_paths: tuple[str, ...]) -> str | None:
    for rel_path in rel_paths:
        text = _read_text_safe(root_real, rel_path)
        if text is None:
            continue
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            extracted = _extract_python_version(stripped)
            if extracted is not None:
                return extracted
    return None


def _detect_python(
    root_real: Path,
    pyproject: Mapping[str, object],
    *,
    is_split: bool,
) -> str:
    version_files = (
        (".python-version", "backend/.python-version") if is_split else (".python-version",)
    )
    from_file = _detect_python_from_file(root_real, version_files)
    if from_file is not None:
        return from_file

    pyright_ver = _nested_mapping(pyproject, "tool", "pyright").get("pythonVersion")
    if isinstance(pyright_ver, str):
        extracted = _extract_python_version(pyright_ver)
        if extracted is not None:
            return extracted

    requires_python = _nested_mapping(pyproject, "project").get("requires-python")
    if isinstance(requires_python, str):
        extracted = _extract_python_version(requires_python)
        if extracted is not None:
            return extracted

    ruff_target = _nested_mapping(pyproject, "tool", "ruff").get("target-version")
    if isinstance(ruff_target, str):
        match = _RUFF_TARGET_RE.match(ruff_target.strip())
        if match is not None:
            return f"{match.group(1)}.{match.group(2)}"

    return DEFAULT_PYTHON


def _detect_type_mode(pyproject: Mapping[str, object]) -> str:
    raw_mode = _nested_mapping(pyproject, "tool", "pyright").get("typeCheckingMode")
    if isinstance(raw_mode, str) and raw_mode in TYPE_MODES:
        return raw_mode
    return DEFAULT_TYPE_MODE


def _detect_version_format(pyproject: Mapping[str, object]) -> str:
    raw_version = _nested_mapping(pyproject, "project").get("version")
    if isinstance(raw_version, str) and raw_version.strip() in VERSION_FORMATS:
        return raw_version.strip()
    return DEFAULT_VERSION_FORMAT


def _detect_playwright(
    root_real: Path,
    frontend_pkg: Mapping[str, object],
    *,
    needs_node: bool,
) -> bool | None:
    if not needs_node:
        return None
    has_config = _read_text_safe(root_real, "frontend/playwright.config.ts") is not None
    return has_config or _package_json_has_dep(frontend_pkg, "@playwright/test")


def _detect_docker(root_real: Path, *, supports_docker: bool) -> bool | None:
    if not supports_docker:
        return None
    if _read_text_safe(root_real, "Dockerfile") is not None:
        return True
    return None


def validate_link_target(root: Path, *, force: bool, dry_run: bool) -> Path:
    """Validate that ``root`` is an existing directory and safe to link."""
    if not root.exists():
        raise LinkError(f"Directory does not exist: {root}")
    if not root.is_dir():
        raise LinkError(f"Not a directory: {root}")
    metadata_path = root / METADATA_FILE
    if not dry_run and not force and (metadata_path.exists() or metadata_path.is_symlink()):
        raise LinkError(f"{METADATA_FILE} already exists in {root}. Pass --force to overwrite it.")
    return root.resolve(strict=True)


def _select_pyproject(root_real: Path, *, is_split: bool) -> tuple[dict[str, object], bool]:
    if is_split:
        backend_pyproject = _read_pyproject(root_real, "backend/pyproject.toml")
        if backend_pyproject:
            return backend_pyproject, True
    return _read_pyproject(root_real, "pyproject.toml"), False


def detect_options(root: Path, overrides: LinkOverrides | None = None) -> Options:
    """Auto-detect RepoSeed ``Options`` from ``root`` and apply explicit ``overrides``."""
    if not root.exists():
        raise LinkError(f"Directory does not exist: {root}")
    if not root.is_dir():
        raise LinkError(f"Not a directory: {root}")

    ov = overrides or LinkOverrides()
    if ov.python is not None and not PYTHON_VERSION_RE.fullmatch(ov.python):
        raise LinkError(
            f"Invalid Python version {ov.python!r} (expected format like 3.12 or 3.12.5)."
        )

    root_real = root.resolve(strict=True)
    frontend_pkg = _read_json_mapping(root_real, "frontend/package.json")
    root_pyproject = _read_pyproject(root_real, "pyproject.toml")

    profile_name = (
        ov.profile
        if ov.profile is not None
        else _detect_profile(root_real, frontend_pkg, root_pyproject)
    )
    profile_spec = PROFILES[profile_name]
    is_split = profile_spec.layout == "split"
    pyproject, from_backend = _select_pyproject(root_real, is_split=is_split)

    name = (
        ov.name
        if ov.name is not None
        else _detect_name(root_real, pyproject, from_backend=from_backend)
    )
    python = (
        ov.python
        if ov.python is not None
        else _detect_python(root_real, pyproject, is_split=is_split)
    )
    type_mode = ov.type_mode if ov.type_mode is not None else _detect_type_mode(pyproject)
    version_format = (
        ov.version_format if ov.version_format is not None else _detect_version_format(pyproject)
    )

    no_git = ov.no_git if ov.no_git is not None else not (root_real / ".git").exists()
    no_install_hooks = (
        ov.no_install_hooks
        if ov.no_install_hooks is not None
        else not (root_real / ".pre-commit-config.yaml").is_file()
    )
    no_github_actions = (
        ov.no_github_actions
        if ov.no_github_actions is not None
        else not (root_real / ".github" / "workflows" / "ci.yml").is_file()
    )
    playwright = (
        ov.playwright
        if ov.playwright is not None
        else _detect_playwright(root_real, frontend_pkg, needs_node=profile_spec.needs_node)
    )
    docker = (
        ov.docker
        if ov.docker is not None
        else _detect_docker(root_real, supports_docker=profile_spec.supports_docker)
    )

    return Options(
        name=name,
        python=python,
        type_mode=type_mode,
        profile=profile_name,
        no_git=no_git,
        no_install_hooks=no_install_hooks,
        no_github_actions=no_github_actions,
        playwright=playwright,
        version_format=version_format,
        docker=docker,
    )


def run_link(
    root: Path,
    options: Options,
    *,
    dry_run: bool = False,
    force: bool = False,
) -> int:
    """Write ``.reposeed.json`` for ``root`` (or print formatted JSON on ``--dry-run``)."""
    validate_link_target(root, force=force, dry_run=dry_run)
    profile = PROFILES[options.profile]
    versions = bundled_versions()
    if dry_run:
        metadata = build_metadata(profile, options, versions)
        print(format_metadata(metadata))
        return 0
    write_metadata(root, profile, options, versions)
    print(f"Linked {root} (profile: {profile.name}) -> {METADATA_FILE}")
    print("Next: reposeed check")
    return 0
