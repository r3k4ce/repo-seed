# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Run the project checks. Usage: uv run scripts/check.py"""

from _runner import ROOT, Step, check_suppressions, run_steps


def main() -> None:
    run_steps(
        [
            Step(("uv", "run", "ruff", "format", "--check", ".")),
            Step(("uv", "run", "ruff", "check", ".")),
            Step(("uv", "run", "pyright")),
            Step(
                ("check-suppressions", "src/reposeed"),
                check_fn=lambda: check_suppressions(ROOT / "src" / "reposeed"),
            ),
            Step(("uv", "run", "pytest"), fast=False),
            Step(("uv", "run", "vulture"), fast=False),
        ],
        description="Run the project checks.",
    )


if __name__ == "__main__":
    main()
