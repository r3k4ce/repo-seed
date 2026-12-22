"""Layered user configuration file and environment variable support."""

import json
import os
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from reposeed.profiles import PROFILES

TYPE_MODES = ("off", "basic", "standard", "strict")
DEFAULT_PYTHON = "3.12"
DEFAULT_TYPE_MODE = "strict"
DEFAULT_PROFILE = "base"

PYTHON_VERSION_RE = re.compile(r"\d+\.\d+(?:\.\d+)?")

CONFIG_FILENAME = "config.json"
CONFIG_DIR_NAME = "reposeed"

CONFIG_KEYS = (
    "profile",
    "python",
    "type_mode",
    "no_git",
    "no_install_hooks",
    "no_github_actions",
)
PROJECT_SPECIFIC_KEYS = frozenset({"name", "target", "force", "dry_run", "keep_on_error"})

ENV_VARS: Mapping[str, str] = {
    "profile": "REPOSEED_PROFILE",
    "python": "REPOSEED_PYTHON",
    "type_mode": "REPOSEED_TYPE_MODE",
    "no_git": "REPOSEED_NO_GIT",
    "no_install_hooks": "REPOSEED_NO_INSTALL_HOOKS",
    "no_github_actions": "REPOSEED_NO_GITHUB_ACTIONS",
}

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_FALSY = frozenset({"0", "false", "no", "off"})


class ConfigError(ValueError):
    """Raised when a config file or environment variable is missing, unreadable, or invalid."""


@dataclass(frozen=True)
class ConfigValues:
    """Partial option overrides loaded from a config file or environment variables."""

    profile: str | None = None
    python: str | None = None
    type_mode: str | None = None
    no_git: bool | None = None
    no_install_hooks: bool | None = None
    no_github_actions: bool | None = None


def default_config_path(
    *,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
    platform: str | None = None,
) -> Path:
    """Return the platform-standard user config path for Linux or Windows."""
    resolved_env = os.environ if env is None else env
    resolved_home = Path.home() if home is None else home
    resolved_platform = sys.platform if platform is None else platform

    if resolved_platform == "win32":
        appdata = resolved_env.get("APPDATA", "").strip()
        base = Path(appdata) if appdata else resolved_home / "AppData" / "Roaming"
    else:
        xdg = resolved_env.get("XDG_CONFIG_HOME", "").strip()
        base = Path(xdg) if xdg else resolved_home / ".config"

    return base / CONFIG_DIR_NAME / CONFIG_FILENAME


def _validate_profile(value: str, source: str) -> str:
    if value not in PROFILES:
        allowed = ", ".join(PROFILES)
        raise ConfigError(f"{source}: invalid value {value!r} (expected one of: {allowed}).")
    return value


def _validate_type_mode(value: str, source: str) -> str:
    if value not in TYPE_MODES:
        allowed = ", ".join(TYPE_MODES)
        raise ConfigError(f"{source}: invalid value {value!r} (expected one of: {allowed}).")
    return value


def _validate_python(value: str, source: str) -> str:
    if not PYTHON_VERSION_RE.fullmatch(value):
        raise ConfigError(
            f"{source}: invalid Python version {value!r} (expected format like 3.12 or 3.12.5)."
        )
    return value


def _require_json_str(data: Mapping[str, object], key: str, source: str) -> str | None:
    if key not in data:
        return None
    value = data[key]
    if not isinstance(value, str):
        raise ConfigError(f"{source}: '{key}' must be a string.")
    return value


def _require_json_bool(data: Mapping[str, object], key: str, source: str) -> bool | None:
    if key not in data:
        return None
    value = data[key]
    if not isinstance(value, bool):
        raise ConfigError(f"{source}: '{key}' must be a boolean (true or false).")
    return value


def _read_json_object(path: Path) -> dict[str, object]:
    if not path.exists():
        raise ConfigError(f"Config file not found: {path}")
    if not path.is_file():
        raise ConfigError(f"Config path is not a file: {path}")

    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise ConfigError(f"Could not read config file '{path}': {error}") from error

    try:
        parsed: object = json.loads(raw_text)
    except json.JSONDecodeError as error:
        raise ConfigError(
            f"Invalid JSON in config file '{path}': "
            f"{error.msg} (line {error.lineno}, column {error.colno})."
        ) from error

    if not isinstance(parsed, dict):
        raise ConfigError(f"{path}: config root must be a JSON object.")

    raw_dict = cast(dict[object, object], parsed)
    result: dict[str, object] = {}
    for key, item in raw_dict.items():
        if not isinstance(key, str):
            raise ConfigError(f"{path}: config keys must be strings.")
        result[key] = item
    return result


def _validate_keys(data: Mapping[str, object], source: str) -> None:
    allowed = ", ".join(CONFIG_KEYS)
    for key in data:
        if key in PROJECT_SPECIFIC_KEYS:
            raise ConfigError(
                f"{source}: '{key}' is project-specific and cannot be set in a config file "
                f"(allowed keys: {allowed})."
            )
        if key not in CONFIG_KEYS:
            raise ConfigError(f"{source}: unknown config key '{key}' (allowed keys: {allowed}).")


def load_config_file(path: Path) -> ConfigValues:
    """Read and validate a JSON config file at ``path``."""
    data = _read_json_object(path)
    source = str(path)
    _validate_keys(data, source)

    raw_profile = _require_json_str(data, "profile", source)
    raw_python = _require_json_str(data, "python", source)
    raw_type_mode = _require_json_str(data, "type_mode", source)

    return ConfigValues(
        profile=(
            _validate_profile(raw_profile, f"{source}: 'profile'")
            if raw_profile is not None
            else None
        ),
        python=(
            _validate_python(raw_python, f"{source}: 'python'") if raw_python is not None else None
        ),
        type_mode=(
            _validate_type_mode(raw_type_mode, f"{source}: 'type_mode'")
            if raw_type_mode is not None
            else None
        ),
        no_git=_require_json_bool(data, "no_git", source),
        no_install_hooks=_require_json_bool(data, "no_install_hooks", source),
        no_github_actions=_require_json_bool(data, "no_github_actions", source),
    )


def load_default_config(
    *,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
    platform: str | None = None,
) -> ConfigValues:
    """Load the OS default user config file if present; return empty defaults if absent."""
    path = default_config_path(env=env, home=home, platform=platform)
    if not path.exists() and not path.is_symlink():
        return ConfigValues()
    return load_config_file(path)


def _parse_env_bool(raw: str, name: str) -> bool:
    normalized = raw.strip().lower()
    if normalized in _TRUTHY:
        return True
    if normalized in _FALSY:
        return False
    raise ConfigError(
        f"{name}: invalid boolean value {raw!r} "
        "(expected one of: 1, true, yes, on, 0, false, no, off)."
    )


def load_env_config(env: Mapping[str, str] | None = None) -> ConfigValues:
    """Read and validate supported ``REPOSEED_*`` environment variables."""
    resolved_env = os.environ if env is None else env

    profile: str | None = None
    if ENV_VARS["profile"] in resolved_env:
        name = ENV_VARS["profile"]
        profile = _validate_profile(resolved_env[name].strip(), name)

    python: str | None = None
    if ENV_VARS["python"] in resolved_env:
        name = ENV_VARS["python"]
        python = _validate_python(resolved_env[name].strip(), name)

    type_mode: str | None = None
    if ENV_VARS["type_mode"] in resolved_env:
        name = ENV_VARS["type_mode"]
        type_mode = _validate_type_mode(resolved_env[name].strip(), name)

    no_git = (
        _parse_env_bool(resolved_env[ENV_VARS["no_git"]], ENV_VARS["no_git"])
        if ENV_VARS["no_git"] in resolved_env
        else None
    )
    no_install_hooks = (
        _parse_env_bool(resolved_env[ENV_VARS["no_install_hooks"]], ENV_VARS["no_install_hooks"])
        if ENV_VARS["no_install_hooks"] in resolved_env
        else None
    )
    no_github_actions = (
        _parse_env_bool(resolved_env[ENV_VARS["no_github_actions"]], ENV_VARS["no_github_actions"])
        if ENV_VARS["no_github_actions"] in resolved_env
        else None
    )

    return ConfigValues(
        profile=profile,
        python=python,
        type_mode=type_mode,
        no_git=no_git,
        no_install_hooks=no_install_hooks,
        no_github_actions=no_github_actions,
    )


def resolve_defaults(
    *,
    config_path: Path | None,
    no_config: bool,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
    platform: str | None = None,
) -> ConfigValues:
    """Resolve config file and environment layers (env overrides config file)."""
    if no_config:
        file_values = ConfigValues()
    elif config_path is not None:
        file_values = load_config_file(config_path)
    else:
        file_values = load_default_config(env=env, home=home, platform=platform)

    env_values = load_env_config(env=env)
    return ConfigValues(
        profile=env_values.profile if env_values.profile is not None else file_values.profile,
        python=env_values.python if env_values.python is not None else file_values.python,
        type_mode=(
            env_values.type_mode if env_values.type_mode is not None else file_values.type_mode
        ),
        no_git=env_values.no_git if env_values.no_git is not None else file_values.no_git,
        no_install_hooks=(
            env_values.no_install_hooks
            if env_values.no_install_hooks is not None
            else file_values.no_install_hooks
        ),
        no_github_actions=(
            env_values.no_github_actions
            if env_values.no_github_actions is not None
            else file_values.no_github_actions
        ),
    )
