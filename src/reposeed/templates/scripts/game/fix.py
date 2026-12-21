# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Apply automatic fixes, then run the checks. Usage: uv run scripts/fix.py"""

import argparse
import os
import shutil
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


__SCRIPT_RUNNER__

BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"


def main() -> None:
    run_steps(
        [
            Step(("uv", "run", "ruff", "check", ".", "../scripts", "--fix"), BACKEND, "backend"),
            Step(("uv", "run", "ruff", "format", ".", "../scripts"), BACKEND, "backend"),
            Step(("uv", "run", "ruff", "check", ".", "../scripts"), BACKEND, "backend"),
            Step(("uv", "run", "pyright"), BACKEND, "backend"),
            Step(("uv", "run", "pytest"), BACKEND, "backend"),
            Step(("npm", "run", "lint:fix"), FRONTEND, "frontend"),
            Step(("npm", "run", "lint"), FRONTEND, "frontend"),
            Step(("npm", "run", "typecheck"), FRONTEND, "frontend"),
            Step(("npm", "run", "test", "--if-present"), FRONTEND, "frontend"),
            Step(("npm", "run", "test:e2e", "--if-present"), FRONTEND, "frontend"),
            Step(("npm", "run", "build"), FRONTEND, "frontend"),
        ],
        description="Apply automatic fixes, then run the checks.",
    )


if __name__ == "__main__":
    main()
