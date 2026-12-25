__TEST_STATIC_IMPORTS__from __BACKEND_PACKAGE_NAME__.main import HealthResponse, health__TEST_STATIC_MAIN_IMPORT__


def test_health() -> None:
    assert health() == HealthResponse(status="ok", project="__PROJECT_NAME__")__TEST_STATIC_SERVING__
