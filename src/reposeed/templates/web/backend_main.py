from fastapi import FastAPI
from pydantic import BaseModel

from __BACKEND_PACKAGE_NAME__.config import settings

app = FastAPI(title=settings.app_name)


class HealthResponse(BaseModel):
    status: str
    project: str


@app.get("/api/health")
def health() -> HealthResponse:
    return HealthResponse(status="ok", project=settings.app_name)
