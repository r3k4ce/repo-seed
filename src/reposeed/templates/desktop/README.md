# __PROJECT_NAME__

## Setup

    uv sync --dev

On Ubuntu/Debian Linux, install libegl1 for PySide6 first:

    sudo apt-get update && sudo apt-get install -y libegl1

Copy .env.example to .env only when real secrets are needed. Never commit .env.

Dependencies are pinned to exact versions. To upgrade one, change its version
in pyproject.toml, run uv lock, then run the checks.

## Commands

Source code lives in src/__PACKAGE_NAME__/. UI code lives in src/__PACKAGE_NAME__/ui/. Tests live in tests/.

    uv run python -m __PACKAGE_NAME__
    uv run scripts/check.py
    uv run scripts/fix.py
