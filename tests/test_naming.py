import pytest

from reposeed.naming import (
    normalize_project_name,
    package_name,
    parse_docker_python_tag,
    parse_ruff_target,
    project_name,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("My App!", "my-app"),
        ("--x__y--", "x-y"),
        ("!!!", None),
        ("", None),
        ("   ", None),
        ("Already-Fine", "already-fine"),
    ],
)
def test_normalize_project_name(raw: str, expected: str | None) -> None:
    assert normalize_project_name(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("My App!", "my-app"),
        ("--x__y--", "x-y"),
        ("!!!", "python-project"),
        ("", "python-project"),
        ("   ", "python-project"),
        ("Already-Fine", "already-fine"),
    ],
)
def test_project_name(raw: str, expected: str) -> None:
    assert project_name(raw) == expected


def test_package_name() -> None:
    assert package_name("my-app") == "my_app"


@pytest.mark.parametrize(
    ("python", "expected"),
    [("3.13", "py313"), ("3.12.4", "py312"), ("latest", None), ("", None)],
)
def test_parse_ruff_target(python: str, expected: str | None) -> None:
    assert parse_ruff_target(python) == expected


@pytest.mark.parametrize(
    ("python", "expected"),
    [("3.12", "3.12"), ("3.13.2", "3.13.2"), ("latest", "3.12"), ("", "3.12")],
)
def test_parse_docker_python_tag(python: str, expected: str) -> None:
    assert parse_docker_python_tag(python) == expected
