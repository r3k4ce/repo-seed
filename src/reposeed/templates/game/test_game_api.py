__TEST_STATIC_IMPORTS__from __BACKEND_PACKAGE_NAME__.main import (
    GameStateResponse,
    HealthResponse,
    ScoreRequest,
    ScoreResponse,
    game_state,
    health,__TEST_STATIC_MAIN_IMPORT__
    submit_score,
)


def test_health() -> None:
    assert health() == HealthResponse(status="ok", project="__PROJECT_NAME__")


def test_game_state() -> None:
    assert game_state() == GameStateResponse(status="ready", project="__PROJECT_NAME__")


def test_submit_score() -> None:
    assert submit_score(ScoreRequest(score=42)) == ScoreResponse(score=42)__TEST_STATIC_SERVING__
