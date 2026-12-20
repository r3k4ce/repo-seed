# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Run the app. Usage: uv run scripts/dev.py"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def run(*command: str, cwd: Path = ROOT) -> None:
    executable = shutil.which(command[0])
    if executable is None:
        sys.exit(f"error: '{command[0]}' was not found on PATH")
    env = {key: value for key, value in os.environ.items() if key != "VIRTUAL_ENV"}
    print(f"> {' '.join(command)}", flush=True)
    try:
        result = subprocess.run([executable, *command[1:]], cwd=cwd, env=env, check=False)
    except KeyboardInterrupt:
        sys.exit(130)
    if result.returncode != 0:
        sys.exit(result.returncode)


def main() -> None:
    run("uv", "run", "python", "-m", "__PACKAGE_NAME__", *sys.argv[1:])


if __name__ == "__main__":
    main()
