__BACKEND_STATIC_STDLIB_IMPORTS__from fastapi import FastAPI__BACKEND_STATIC_FASTAPI_IMPORTS__
__BACKEND_STATIC_RESPONSE_IMPORT__from pydantic import BaseModel

from __BACKEND_PACKAGE_NAME__.config import settings

app = FastAPI(title=settings.app_name)


class HealthResponse(BaseModel):
    status: str
    project: str


@app.get("/api/health")
def health() -> HealthResponse:
    return HealthResponse(status="ok", project=settings.app_name)__BACKEND_STATIC_SERVING__
