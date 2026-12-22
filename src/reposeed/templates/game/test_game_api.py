from __BACKEND_PACKAGE_NAME__.main import (
    GameStateResponse,
    HealthResponse,
    ScoreRequest,
    ScoreResponse,
    game_state,
    health,
    submit_score,
)


def test_health() -> None:
    assert health() == HealthResponse(status="ok", project="__PROJECT_NAME__")


def test_game_state() -> None:
    assert game_state() == GameStateResponse(status="ready", project="__PROJECT_NAME__")


def test_submit_score() -> None:
    assert submit_score(ScoreRequest(score=42)) == ScoreResponse(score=42)
