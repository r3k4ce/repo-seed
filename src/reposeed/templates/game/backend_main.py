from fastapi import FastAPI
from pydantic import BaseModel, Field

from __BACKEND_PACKAGE_NAME__.config import settings

app = FastAPI(title=settings.app_name)


class HealthResponse(BaseModel):
    status: str
    project: str


class GameStateResponse(BaseModel):
    status: str
    project: str


class ScoreRequest(BaseModel):
    score: int = Field(ge=0)


class ScoreResponse(BaseModel):
    score: int


@app.get("/api/health")
def health() -> HealthResponse:
    return HealthResponse(status="ok", project=settings.app_name)


@app.get("/api/game/state")
def game_state() -> GameStateResponse:
    return GameStateResponse(status="ready", project=settings.app_name)


@app.post("/api/game/score")
def submit_score(score: ScoreRequest) -> ScoreResponse:
    return ScoreResponse(score=score.score)
