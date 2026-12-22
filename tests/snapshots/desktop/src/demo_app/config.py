import os
from dataclasses import dataclass

from dotenv import load_dotenv


def _read_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    app_name: str = "demo-app"
    debug: bool = False


def load_settings() -> Settings:
    load_dotenv()
    return Settings(
        app_name=os.getenv("APP_NAME", "demo-app"),
        debug=_read_bool("DEBUG", False),
    )


settings = load_settings()
