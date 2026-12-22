from __PACKAGE_NAME__ import project_name
from __PACKAGE_NAME__.config import settings


def test_project_name() -> None:
    assert project_name() == "__PROJECT_NAME__"


def test_settings_defaults() -> None:
    assert settings.app_name == "__PROJECT_NAME__"
    assert isinstance(settings.debug, bool)
