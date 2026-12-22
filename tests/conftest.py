from pathlib import Path

import pytest

from reposeed.config import ENV_VARS

# Snapshot folders hold generated projects, including their own tests; they are data.
collect_ignore = ["snapshots"]


@pytest.fixture(autouse=True)
def _isolate_user_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent host user config files and REPOSEED_* config env vars from leaking into tests."""
    for env_var in ENV_VARS.values():
        monkeypatch.delenv(env_var, raising=False)
    isolated_config_dir = tmp_path / "_isolated_config"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(isolated_config_dir))
    monkeypatch.setenv("APPDATA", str(isolated_config_dir))


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--update-snapshots",
        action="store_true",
        default=False,
        help="Rewrite tests/snapshots/ from the current output instead of comparing.",
    )
