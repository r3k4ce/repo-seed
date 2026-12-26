from dataclasses import dataclass, replace

import pytest

from reposeed.cli import Options
from reposeed.profiles import BASE, DESKTOP, GAME, WEB, FileSpec, Profile, active_files


@dataclass(frozen=True)
class _FilterOptions:
    no_github_actions: bool = False
    playwright: bool | None = None
    docker: bool | None = None


def _synthetic_profile(*, playwright: bool = False, supports_docker: bool = True) -> Profile:
    return replace(
        BASE,
        name="synthetic",
        playwright=playwright,
        supports_docker=supports_docker,
        files=(
            FileSpec("t/always1", "always-first", when="always"),
            FileSpec("t/ci", ".github/workflows/ci.yml", when="github_actions"),
            FileSpec("t/pw", "playwright.config.ts", when="playwright"),
            FileSpec("t/nopw", "scripts/no_pw.py", when="no_playwright"),
            FileSpec("t/docker", "Dockerfile", when="docker"),
            FileSpec("t/always2", "always-last", when="always"),
        ),
    )


@pytest.mark.parametrize(
    ("profile_playwright", "supports_docker", "options", "expected_dests"),
    [
        (
            False,
            True,
            _FilterOptions(),
            ("always-first", ".github/workflows/ci.yml", "scripts/no_pw.py", "always-last"),
        ),
        (
            True,
            True,
            _FilterOptions(),
            ("always-first", ".github/workflows/ci.yml", "playwright.config.ts", "always-last"),
        ),
        (
            False,
            True,
            _FilterOptions(no_github_actions=True, playwright=True, docker=True),
            ("always-first", "playwright.config.ts", "Dockerfile", "always-last"),
        ),
        (
            True,
            True,
            _FilterOptions(no_github_actions=True, playwright=False, docker=False),
            ("always-first", "scripts/no_pw.py", "always-last"),
        ),
        (
            False,
            False,
            _FilterOptions(docker=True),
            ("always-first", ".github/workflows/ci.yml", "scripts/no_pw.py", "always-last"),
        ),
    ],
)
def test_active_files_filters_every_when_branch_and_preserves_order(
    profile_playwright: bool,
    supports_docker: bool,
    options: _FilterOptions,
    expected_dests: tuple[str, ...],
) -> None:
    profile = _synthetic_profile(
        playwright=profile_playwright,
        supports_docker=supports_docker,
    )
    specs = active_files(profile, options)

    assert isinstance(specs, tuple)
    assert tuple(spec.dest for spec in specs) == expected_dests


def test_active_files_matches_profile_defaults_and_cli_options() -> None:
    cli_options = Options(
        name="demo-app",
        python="3.12",
        type_mode="standard",
        profile="web",
        no_git=False,
        no_install_hooks=False,
        no_github_actions=False,
    )

    web_default = {spec.dest: spec.template for spec in active_files(WEB, cli_options)}
    assert ".github/workflows/ci.yml" in web_default
    assert "frontend/playwright.config.ts" not in web_default
    assert web_default["scripts/check.py"] == "scripts/web/check.py"
    assert "Dockerfile" not in web_default

    web_enabled = {
        spec.dest: spec.template
        for spec in active_files(
            WEB,
            replace(cli_options, no_github_actions=True, playwright=True, docker=True),
        )
    }
    assert ".github/workflows/ci.yml" not in web_enabled
    assert "frontend/playwright.config.ts" in web_enabled
    assert web_enabled["scripts/check.py"] == "scripts/game/check.py"
    assert "Dockerfile" in web_enabled

    game_default = {spec.dest for spec in active_files(GAME, cli_options)}
    assert "frontend/playwright.config.ts" in game_default
    assert "frontend/tests/game-smoke.spec.ts" in game_default

    game_no_playwright = {
        spec.dest for spec in active_files(GAME, replace(cli_options, playwright=False))
    }
    assert "frontend/playwright.config.ts" not in game_no_playwright
    assert "frontend/tests/game-smoke.spec.ts" not in game_no_playwright

    base_docker = {spec.dest for spec in active_files(BASE, replace(cli_options, docker=True))}
    assert {"Dockerfile", ".dockerignore"} <= base_docker

    desktop_docker = {
        spec.dest for spec in active_files(DESKTOP, replace(cli_options, docker=True))
    }
    assert "Dockerfile" not in desktop_docker
    assert ".dockerignore" not in desktop_docker
