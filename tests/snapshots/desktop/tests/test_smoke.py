from demo_app import project_name
from demo_app.config import settings


def test_project_name() -> None:
    assert project_name() == "demo-app"


def test_settings_defaults() -> None:
    assert settings.app_name == "demo-app"
    assert isinstance(settings.debug, bool)
