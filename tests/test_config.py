import json
import os
from pathlib import Path

import pytest

from reposeed.config import (
    CONFIG_KEYS,
    ENV_VARS,
    ConfigError,
    ConfigValues,
    default_config_path,
    load_config_file,
    load_default_config,
    load_env_config,
    resolve_defaults,
)


def test_default_config_path_linux_xdg(tmp_path: Path) -> None:
    xdg = tmp_path / "xdg"
    path = default_config_path(env={"XDG_CONFIG_HOME": str(xdg)}, home=tmp_path, platform="linux")
    assert path == xdg / "reposeed" / "config.json"


@pytest.mark.parametrize("xdg_value", [None, "", "   "])
def test_default_config_path_linux_fallback(tmp_path: Path, xdg_value: str | None) -> None:
    env = {} if xdg_value is None else {"XDG_CONFIG_HOME": xdg_value}
    path = default_config_path(env=env, home=tmp_path, platform="linux")
    assert path == tmp_path / ".config" / "reposeed" / "config.json"


def test_default_config_path_windows_appdata(tmp_path: Path) -> None:
    appdata = tmp_path / "Roaming"
    path = default_config_path(env={"APPDATA": str(appdata)}, home=tmp_path, platform="win32")
    assert path == appdata / "reposeed" / "config.json"


@pytest.mark.parametrize("appdata_value", [None, "", "   "])
def test_default_config_path_windows_fallback(tmp_path: Path, appdata_value: str | None) -> None:
    env = {} if appdata_value is None else {"APPDATA": appdata_value}
    path = default_config_path(env=env, home=tmp_path, platform="win32")
    assert path == tmp_path / "AppData" / "Roaming" / "reposeed" / "config.json"


def test_load_default_config_missing_file_returns_empty(tmp_path: Path) -> None:
    values = load_default_config(
        env={"XDG_CONFIG_HOME": str(tmp_path / "missing-xdg")},
        home=tmp_path,
        platform="linux",
    )
    assert values == ConfigValues()


def test_load_default_config_reads_existing_file(tmp_path: Path) -> None:
    config_file = tmp_path / "xdg" / "reposeed" / "config.json"
    config_file.parent.mkdir(parents=True)
    config_file.write_text(
        json.dumps({"profile": "desktop", "python": "3.13", "no_git": True}),
        encoding="utf-8",
    )
    values = load_default_config(
        env={"XDG_CONFIG_HOME": str(tmp_path / "xdg")},
        home=tmp_path,
        platform="linux",
    )
    assert values == ConfigValues(profile="desktop", python="3.13", no_git=True)


def test_load_config_file_all_keys(tmp_path: Path) -> None:
    config_file = tmp_path / "config.json"
    config_file.write_text(
        json.dumps(
            {
                "profile": "web",
                "python": "3.11.9",
                "type_mode": "standard",
                "no_git": True,
                "no_install_hooks": False,
                "no_github_actions": True,
            }
        ),
        encoding="utf-8",
    )
    assert load_config_file(config_file) == ConfigValues(
        profile="web",
        python="3.11.9",
        type_mode="standard",
        no_git=True,
        no_install_hooks=False,
        no_github_actions=True,
    )


def test_load_config_file_empty_object(tmp_path: Path) -> None:
    config_file = tmp_path / "empty.json"
    config_file.write_text("{}", encoding="utf-8")
    assert load_config_file(config_file) == ConfigValues()


def test_load_config_file_missing_raises(tmp_path: Path) -> None:
    missing = tmp_path / "does-not-exist.json"
    with pytest.raises(ConfigError, match="Config file not found"):
        load_config_file(missing)


def test_load_config_file_directory_raises(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="Config path is not a file"):
        load_config_file(tmp_path)


def test_load_config_file_malformed_json_raises(tmp_path: Path) -> None:
    bad_file = tmp_path / "bad.json"
    bad_file.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(ConfigError, match="Invalid JSON in config file"):
        load_config_file(bad_file)


@pytest.mark.parametrize("payload", ["[]", '"hello"', "123", "true", "null"])
def test_load_config_file_non_object_root_raises(tmp_path: Path, payload: str) -> None:
    bad_file = tmp_path / "root.json"
    bad_file.write_text(payload, encoding="utf-8")
    with pytest.raises(ConfigError, match="config root must be a JSON object"):
        load_config_file(bad_file)


@pytest.mark.parametrize("forbidden_key", ["name", "target", "force", "dry_run", "keep_on_error"])
def test_load_config_file_rejects_project_specific_keys(tmp_path: Path, forbidden_key: str) -> None:
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps({forbidden_key: "demo"}), encoding="utf-8")
    with pytest.raises(ConfigError, match=f"'{forbidden_key}' is project-specific"):
        load_config_file(config_file)


def test_load_config_file_rejects_unknown_key(tmp_path: Path) -> None:
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps({"mystery": True}), encoding="utf-8")
    with pytest.raises(ConfigError, match="unknown config key 'mystery'") as info:
        load_config_file(config_file)
    for key in CONFIG_KEYS:
        assert key in str(info.value)


@pytest.mark.parametrize(
    ("payload", "expected_error"),
    [
        ({"profile": 123}, "'profile' must be a string"),
        ({"profile": "mobile"}, "'profile': invalid value 'mobile'"),
        ({"python": 3.12}, "'python' must be a string"),
        ({"python": "latest"}, "'python': invalid Python version 'latest'"),
        ({"python": "3"}, "'python': invalid Python version '3'"),
        ({"type_mode": False}, "'type_mode' must be a string"),
        ({"type_mode": "loose"}, "'type_mode': invalid value 'loose'"),
        ({"no_git": "true"}, "'no_git' must be a boolean"),
        ({"no_git": 1}, "'no_git' must be a boolean"),
        ({"no_install_hooks": "no"}, "'no_install_hooks' must be a boolean"),
        ({"no_github_actions": 0}, "'no_github_actions' must be a boolean"),
    ],
)
def test_load_config_file_rejects_invalid_values(
    tmp_path: Path, payload: dict[str, object], expected_error: str
) -> None:
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ConfigError, match=expected_error):
        load_config_file(config_file)


def test_load_env_config_all_vars_and_ignores_unrelated() -> None:
    env = {
        "REPOSEED_PROFILE": "game",
        "REPOSEED_PYTHON": "3.13",
        "REPOSEED_TYPE_MODE": "basic",
        "REPOSEED_NO_GIT": "true",
        "REPOSEED_NO_INSTALL_HOOKS": "1",
        "REPOSEED_NO_GITHUB_ACTIONS": "yes",
        "REPOSEED_E2E_GAME": "1",
        "UNRELATED": "ignored",
    }
    assert load_env_config(env) == ConfigValues(
        profile="game",
        python="3.13",
        type_mode="basic",
        no_git=True,
        no_install_hooks=True,
        no_github_actions=True,
    )


@pytest.mark.parametrize("raw", ["1", "true", "TRUE", "yes", "Yes", "on", " ON "])
def test_load_env_config_truthy_booleans(raw: str) -> None:
    assert load_env_config({"REPOSEED_NO_GIT": raw}).no_git is True


@pytest.mark.parametrize("raw", ["0", "false", "FALSE", "no", "No", "off", " off "])
def test_load_env_config_falsy_booleans(raw: str) -> None:
    assert load_env_config({"REPOSEED_NO_GIT": raw}).no_git is False


@pytest.mark.parametrize(
    ("var_name", "raw_value", "expected_snippet"),
    [
        ("REPOSEED_PROFILE", "invalid", "REPOSEED_PROFILE"),
        ("REPOSEED_PROFILE", "", "REPOSEED_PROFILE"),
        ("REPOSEED_PYTHON", "3.x", "REPOSEED_PYTHON"),
        ("REPOSEED_PYTHON", "", "REPOSEED_PYTHON"),
        ("REPOSEED_TYPE_MODE", "relaxed", "REPOSEED_TYPE_MODE"),
        ("REPOSEED_NO_GIT", "maybe", "REPOSEED_NO_GIT"),
        ("REPOSEED_NO_INSTALL_HOOKS", "2", "REPOSEED_NO_INSTALL_HOOKS"),
        ("REPOSEED_NO_GITHUB_ACTIONS", "", "REPOSEED_NO_GITHUB_ACTIONS"),
    ],
)
def test_load_env_config_rejects_invalid_values(
    var_name: str, raw_value: str, expected_snippet: str
) -> None:
    with pytest.raises(ConfigError, match=expected_snippet):
        load_env_config({var_name: raw_value})


def test_resolve_defaults_env_overrides_config_file(tmp_path: Path) -> None:
    config_file = tmp_path / "preset.json"
    config_file.write_text(
        json.dumps(
            {
                "profile": "desktop",
                "python": "3.11",
                "type_mode": "basic",
                "no_git": True,
                "no_install_hooks": True,
                "no_github_actions": False,
            }
        ),
        encoding="utf-8",
    )
    resolved = resolve_defaults(
        config_path=config_file,
        no_config=False,
        env={
            "REPOSEED_PROFILE": "web",
            "REPOSEED_NO_GIT": "false",
            "REPOSEED_NO_GITHUB_ACTIONS": "1",
        },
        home=tmp_path,
        platform="linux",
    )
    assert resolved == ConfigValues(
        profile="web",
        python="3.11",
        type_mode="basic",
        no_git=False,
        no_install_hooks=True,
        no_github_actions=True,
    )


def test_test_environment_is_isolated_from_host_config() -> None:
    for env_var in ENV_VARS.values():
        assert env_var not in os.environ
    assert default_config_path().exists() is False
