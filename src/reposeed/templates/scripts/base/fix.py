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


def main() -> None:
    run_steps(
        [
            Step(("uv", "run", "ruff", "check", ".", "--fix")),
            Step(("uv", "run", "ruff", "format", ".")),
            Step(("uv", "run", "ruff", "check", ".")),
            Step(("uv", "run", "pyright")),
            Step(("uv", "run", "pytest")),
        ],
        description="Apply automatic fixes, then run the checks.",
    )


if __name__ == "__main__":
    main()
