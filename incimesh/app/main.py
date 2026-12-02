"""The FastAPI app. Run with: uv run uvicorn --factory incimesh.app.main:app

It also runs the worker loop: escalation checks and outbox delivery, once a second.
"""

import logging
import os
import threading
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from incimesh.app.composition import Runtime, build
from incimesh.app.config import Config
from incimesh.core.models import Model

log = logging.getLogger(__name__)


class Health(Model):
    status: str
    profile: str
    sources: tuple[str, ...]


def run_worker(runtime: Runtime, stop: threading.Event, interval: float) -> None:
    while not stop.is_set():
        try:
            runtime.tick()
        except Exception:  # keep escalating and delivering after one bad tick
            log.exception("worker tick failed")
        stop.wait(interval)


def create_app(runtime: Runtime, tick_seconds: float = 1.0) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        stop = threading.Event()
        worker = threading.Thread(target=run_worker, args=(runtime, stop, tick_seconds))
        worker.start()
        yield
        stop.set()
        worker.join()

    api = FastAPI(title="IncidentMesh", lifespan=lifespan)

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
