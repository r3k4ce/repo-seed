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

BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"


def main() -> None:
    run_steps(
        [
            Step(("uv", "run", "ruff", "check", ".", "../scripts", "--fix"), BACKEND, "backend"),
            Step(("uv", "run", "ruff", "format", ".", "../scripts"), BACKEND, "backend"),
            Step(("uv", "run", "ruff", "check", ".", "../scripts"), BACKEND, "backend"),
            Step(("uv", "run", "pyright"), BACKEND, "backend"),
            Step(
                ("check-suppressions", "src"),
                BACKEND,
                "backend",
                check_fn=lambda: check_suppressions(BACKEND / "src", mode="py"),
            ),
            Step(("uv", "run", "pytest"), BACKEND, "backend", fast=False),
            Step(("uv", "run", "vulture"), BACKEND, "backend", fast=False),
            Step(("uv", "run", "scripts/sync_api_types.py"), ROOT, None, fast=False),
            Step(("npm", "run", "lint:fix"), FRONTEND, "frontend"),
            Step(("npm", "run", "typecheck"), FRONTEND, "frontend"),
            Step(
                ("check-suppressions", "src"),
                FRONTEND,
                "frontend",
                check_fn=lambda: check_suppressions(FRONTEND / "src", mode="ts"),
            ),
            Step(("npm", "run", "test", "--if-present"), FRONTEND, "frontend", fast=False),
            Step(("npm", "run", "test:e2e", "--if-present"), FRONTEND, "frontend", fast=False),
            Step(("npm", "run", "knip"), FRONTEND, "frontend", fast=False),
            Step(("npm", "run", "build:bundle"), FRONTEND, "frontend", fast=False),
        ],
        description="Apply automatic fixes, then run the checks.",
    )


if __name__ == "__main__":
    main()
