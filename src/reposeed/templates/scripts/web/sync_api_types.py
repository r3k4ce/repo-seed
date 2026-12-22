# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Export FastAPI OpenAPI schema and generate TypeScript API types.

Usage:
    uv run scripts/sync_api_types.py
    uv run scripts/sync_api_types.py --check
"""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"
SCHEMA_OUT = FRONTEND / "src" / "api" / "schema.d.ts"


def _resolve(tool: str) -> str:
    executable = shutil.which(tool)
    if executable is None:
        sys.exit(f"error: '{tool}' was not found on PATH")
    return executable


def _discover_backend_package() -> str:
    src_dir = BACKEND / "src"
    if not src_dir.is_dir():
        sys.exit(f"error: backend package directory not found under {src_dir}")
    candidates = sorted(
        entry.name
        for entry in src_dir.iterdir()
        if entry.is_dir() and (entry / "main.py").is_file()
    )
    if len(candidates) != 1:
        sys.exit(
            f"error: expected exactly one backend package with main.py under {src_dir}, "
            f"found {len(candidates)}"
        )
    return candidates[0]


def _clean_env() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if key != "VIRTUAL_ENV"}


def _run_checked(command: list[str], *, cwd: Path, env: dict[str, str]) -> str:
    result = subprocess.run(
        command,
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        if result.stdout:
            print(result.stdout, file=sys.stderr, end="")
        if result.stderr:
            print(result.stderr, file=sys.stderr, end="")
        sys.exit(result.returncode)
    return result.stdout


def _normalize_lf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _generate_dts(uv: str, npm: str, package: str, env: dict[str, str]) -> str:
    export_code = (
        f"import json; from {package}.main import app; "
        "print(json.dumps(app.openapi(), indent=2, sort_keys=True))"
    )
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        spec_path = tmp_dir / "openapi.json"
        dts_path = tmp_dir / "schema.d.ts"
        spec_json = _run_checked([uv, "run", "python", "-c", export_code], cwd=BACKEND, env=env)
        spec_path.write_text(spec_json, encoding="utf-8")
        _run_checked(
            [npm, "exec", "--", "openapi-typescript", str(spec_path), "-o", str(dts_path)],
            cwd=FRONTEND,
            env=env,
        )
        return _normalize_lf(dts_path.read_bytes().decode("utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Export FastAPI OpenAPI schema and generate frontend/src/api/schema.d.ts."
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Fail with exit code 1 if frontend/src/api/schema.d.ts is missing or out of sync.",
    )
    args = parser.parse_args()

    package = _discover_backend_package()
    uv = _resolve("uv")
    npm = _resolve("npm")
    generated = _generate_dts(uv, npm, package, _clean_env())

    if args.check:
        if not SCHEMA_OUT.is_file():
            sys.exit(
                "error: API types file is missing (frontend/src/api/schema.d.ts). "
                "Run: uv run scripts/sync_api_types.py"
            )
        existing = _normalize_lf(SCHEMA_OUT.read_bytes().decode("utf-8"))
        if existing != generated:
            sys.exit(
                "error: API types are out of sync (frontend/src/api/schema.d.ts). "
                "Run: uv run scripts/sync_api_types.py"
            )
        return

    SCHEMA_OUT.parent.mkdir(parents=True, exist_ok=True)
    SCHEMA_OUT.write_bytes(generated.encode("utf-8"))


if __name__ == "__main__":
    main()
