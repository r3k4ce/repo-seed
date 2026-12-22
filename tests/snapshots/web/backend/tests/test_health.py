from demo_app_backend.main import HealthResponse, health


def test_health() -> None:
    assert health() == HealthResponse(status="ok", project="demo-app")
