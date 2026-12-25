"""Project, package and tool-target naming rules."""

import re

DEFAULT_PROJECT_NAME = "python-project"
DEFAULT_RUFF_TARGET = "py312"
DEFAULT_DOCKER_PYTHON = "3.12"


def normalize_project_name(raw: str) -> str | None:
    """Lowercase ``raw``, collapse runs of other characters to ``-`` and trim dashes.

    Returns ``None`` when ``raw`` contains no ASCII alphanumerics.
    """
    return re.sub(r"[^a-z0-9]+", "-", raw.lower()).strip("-") or None


def project_name(raw: str) -> str:
    """Lowercase ``raw``, collapse runs of other characters to ``-`` and trim dashes."""
    return normalize_project_name(raw) or DEFAULT_PROJECT_NAME


def package_name(project: str) -> str:
    """Return the importable package name for a project name."""
    return project.replace("-", "_")


def parse_ruff_target(python: str) -> str | None:
    """Map a Python version such as ``3.13`` to a ruff target such as ``py313``, or ``None``."""
    match = re.search(r"([0-9]+)\.([0-9]+)", python)
    if match is None:
        return None
    return f"py{match.group(1)}{match.group(2)}"


def parse_docker_python_tag(python: str) -> str:
    """Extract a Docker Hub Python tag like ``3.12`` or ``3.13.2``, else default to ``3.12``."""
    match = re.search(r"([0-9]+\.[0-9]+(?:\.[0-9]+)?)", python)
    if match is None:
        return DEFAULT_DOCKER_PYTHON
    return match.group(1)
