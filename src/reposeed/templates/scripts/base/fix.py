# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Apply automatic fixes, then run the checks. Usage: uv run scripts/fix.py"""

import argparse
import os
import re
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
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
            Step(
                ("check-suppressions", "src"),
                check_fn=lambda: check_suppressions(ROOT / "src", mode="py"),
            ),
            Step(("uv", "run", "pytest"), fast=False),
            Step(("uv", "run", "vulture"), fast=False),
        ],
        description="Apply automatic fixes, then run the checks.",
    )


if __name__ == "__main__":
    main()
