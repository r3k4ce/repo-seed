"""Temporary: the Python desktop profile must reproduce new-project.ps1 byte for byte,
except for the paths in ``DELIBERATE_DESKTOP_CHANGES``.

Runs only where ``pwsh`` is installed on Linux (the fakes are Bash scripts), for
example on ubuntu-latest CI runners. Deleted together with new-project.ps1.
"""

import shutil
import sys
from pathlib import Path

import pytest

from tests.fakes import fake_bin, scaffold

ROOT = Path(__file__).resolve().parent.parent

DELIBERATE_DESKTOP_CHANGES = frozenset({".github/workflows/ci.yml"})
"""Paths where the desktop profile intentionally departs from new-project.ps1.

The spec's deliberate change "install libegl1 in generated desktop CI" adds a step
to ``.github/workflows/ci.yml``. Nothing else may differ."""

DELIBERATE_COMMAND_CHANGE = " --no-workspace"
"""Flag the Python scaffolder passes to ``uv init`` and new-project.ps1 does not.

Without it, ``uv init`` below a folder holding a ``pyproject.toml`` makes the new
project a member of that parent workspace. The Python scaffolder also passes
``--frozen`` on intermediate ``uv add`` calls, combines the desktop runtime pins
into one ``uv add`` call, and installs both Git hooks in one ``pre-commit install``
call. These deliberate optimizations are normalized back to the PowerShell call
sequence before the logs are compared; nothing else in the calls may differ."""

_MERGED_HOOKS_CALL = "uv run pre-commit install --hook-type pre-commit --hook-type pre-push | ."


def _without_deliberate_change(calls: list[str]) -> list[str]:
    normalized: list[str] = []
    for call in calls:
        if call.startswith("uv init "):
            normalized.append(call.replace(DELIBERATE_COMMAND_CHANGE, "", 1))
        elif call.startswith("uv add --frozen "):
            normalized.append(call.replace(" --frozen", "", 1))
        elif call.startswith("uv add ") and " PySide6==" in call:
            command, cwd = call.split(" | ", 1)
            runtime_pins = command.removeprefix("uv add ").split()
            normalized.extend(f"uv add {pin} | {cwd}" for pin in runtime_pins)
        elif call == _MERGED_HOOKS_CALL:
            normalized.extend(
                [
                    "uv run pre-commit install | .",
                    "uv run pre-commit install --hook-type pre-push | .",
                ]
            )
        else:
            normalized.append(call)
    return normalized


pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or shutil.which("pwsh") is None,
    reason="compares against new-project.ps1, which needs pwsh on Linux",
)


@pytest.mark.parametrize(
    ("python_options", "powershell_options"),
    [
        (
            ["--no-git", "--no-install-hooks", "--no-github-actions"],
            ["-NoGit", "-NoInstallHooks", "-NoGitHubActions"],
        ),
        ([], []),
        (["--python", "3.13", "--type-mode", "strict"], ["-Python", "3.13", "-TypeMode", "strict"]),
    ],
    ids=["desktop-no-git-hooks-actions", "desktop-defaults", "desktop-python-type-mode"],
)
def test_matches_powershell(
    tmp_path: Path, python_options: list[str], powershell_options: list[str]
) -> None:
    log = tmp_path / "calls.log"
    bin_dir = fake_bin(tmp_path / "bin", log)

    powershell = scaffold(
        [
            "pwsh",
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(ROOT / "new-project.ps1"),
            "-Name",
            "demo-app",
            "-Profile",
            "desktop",
            *powershell_options,
        ],
        tmp_path / "powershell",
        bin_dir,
        log,
    )
    python = scaffold(
        [
            sys.executable,
            "-m",
            "reposeed",
            "--name",
            "demo-app",
            "--profile",
            "desktop",
            *python_options,
        ],
        tmp_path / "python",
        bin_dir,
        log,
    )

    # stdout/stderr are not compared: PowerShell's Write-Host and Write-Warning
    # formatting is not something the Python scaffolder reproduces.
    powershell_tree, powershell_calls, _, _ = powershell
    python_tree, python_calls, _, _ = python
    assert powershell_tree
    assert sorted(python_tree) == sorted(powershell_tree)
    for path, content in powershell_tree.items():
        if path not in DELIBERATE_DESKTOP_CHANGES:
            assert python_tree[path] == content, path
    assert _without_deliberate_change(python_calls) == powershell_calls
    assert powershell_calls[0] == "uv --version | ."
