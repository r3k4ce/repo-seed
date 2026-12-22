from __BACKEND_PACKAGE_NAME__.main import HealthResponse, health


def test_health() -> None:
    assert health() == HealthResponse(status="ok", project="__PROJECT_NAME__")
