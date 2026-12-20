"""Fake external tools for create() tests.

``FakeRunner`` stands in for ``SubprocessRunner`` inside the test process and
records each command as ``"<command> | <cwd relative to the project>"``.
``tree`` snapshots the generated files under a project directory.
"""

import threading
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

from reposeed.tools import Runner
from reposeed.versions import bundled_versions

# What `uv init` writes for a git repository (uv 0.13.3).
UV_GITIGNORE = """\
# Python-generated files
__pycache__/
*.py[oc]
build/
dist/
wheels/
*.egg-info

# Virtual environments
.venv
"""

# What `uv init --package` writes (uv 0.13.3), without the `authors` line uv
# takes from the git configuration.
UV_PYPROJECT = """\
[project]
name = "{name}"
version = "0.1.0"
description = "Add your description here"
readme = "README.md"
requires-python = ">={python}"
dependencies = []

[project.scripts]
{name} = "{package}:main"

[build-system]
requires = ["uv_build>=0.13.3,<0.14.0"]
build-backend = "uv_build"
"""

UV_INIT_PY = """\
def main() -> None:
    print("Hello from {name}!")
"""


def _relative(path: Path, root: Path) -> str:
    relative = path.resolve().relative_to(root.resolve()).as_posix()
    return relative or "."


class FakeRunner(Runner):
    """Records commands instead of running them and simulates `uv init` and `git init`."""

    def __init__(
        self,
        root: Path,
        *,
        missing: Iterable[str] = (),
        outputs: Mapping[str, str] | None = None,
    ) -> None:
        self.root = root
        self.calls: list[str] = []
        self._lock = threading.Lock()
        self.missing = set(missing)
        # The oldest uv and Node.js that versions.env allows.
        versions = bundled_versions()
        self.outputs = {
            "uv": f"uv {versions['UV_MIN']} (fake)",
            "node": f"v{versions['NODE_MIN']}",
            **(outputs or {}),
        }

    def run(self, command: Sequence[str], cwd: Path) -> None:
        entry = f"{' '.join(command)} | {_relative(cwd, self.root)}"
        with self._lock:
            self.calls.append(entry)
        if list(command[:2]) == ["uv", "init"]:
            self._uv_init(command[2:], cwd)
        elif list(command[:2]) == ["git", "init"]:
            (cwd / ".git").mkdir(exist_ok=True)

    def which(self, name: str) -> str | None:
        return None if name in self.missing else f"/fake/bin/{name}"

    def output(self, command: Sequence[str]) -> str:
        with self._lock:
            self.calls.append(f"{' '.join(command)} | .")
        return self.outputs.get(command[0], "")

    def _uv_init(self, args: Sequence[str], cwd: Path) -> None:
        options: dict[str, str] = {}
        target = cwd
        rest = list(args)
        while rest:
            arg = rest.pop(0)
            if arg in ("--name", "--python", "--vcs"):
                options[arg] = rest.pop(0)
            elif not arg.startswith("--"):
                target = cwd / arg
        name = options["--name"]
        package = name.replace("-", "_")
        python = options["--python"]
        target.mkdir(parents=True, exist_ok=True)
        (target / "pyproject.toml").write_text(
            UV_PYPROJECT.format(name=name, package=package, python=python), newline="\n"
        )
        (target / ".python-version").write_text(f"{python}\n", newline="\n")
        (target / "README.md").write_text("", newline="\n")
        source = target / "src" / package
        source.mkdir(parents=True, exist_ok=True)
        (source / "__init__.py").write_text(UV_INIT_PY.format(name=name), newline="\n")
        if options.get("--vcs") != "none":
            (target / ".git").mkdir(exist_ok=True)
            (target / ".gitignore").write_text(UV_GITIGNORE, newline="\n")


def tree(dir: Path) -> dict[str, bytes]:
    """Map every file below ``dir`` (outside ``.git/``) to its bytes, keyed by POSIX path."""
    return {
        path.relative_to(dir).as_posix(): path.read_bytes()
        for path in sorted(dir.rglob("*"))
        if path.is_file() and ".git" not in path.relative_to(dir).parts
    }
