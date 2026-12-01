"""The FastAPI app. Run with: uv run uvicorn --factory incimesh.app.main:app"""

import os

from fastapi import FastAPI

from incimesh.app.composition import Runtime, build
from incimesh.app.config import Config
from incimesh.core.models import Model


class Health(Model):
    status: str
    profile: str
    sources: tuple[str, ...]


def create_app(runtime: Runtime) -> FastAPI:
    api = FastAPI(title="IncidentMesh")

    @api.get("/api/health")
    def health() -> Health:
        return Health(
            status="ok",
            profile=runtime.config.profile,
            sources=tuple(source.id for source in runtime.sources),
        )

    return api


def app() -> FastAPI:
    return create_app(build(Config.from_env(os.environ)))
