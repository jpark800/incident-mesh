"""The FastAPI app. Run with: uv run uvicorn --factory incimesh.app.main:app

It also runs the worker loop once a second: escalation checks, investigation jobs and outbox
delivery. Investigations run on the runner's threads, so they never hold up the loop.
"""

import logging
import os
import threading
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, HTTPException

from incimesh.app.composition import Runtime, build
from incimesh.app.config import Config
from incimesh.core.approvals import NotAllowed
from incimesh.core.lifecycle import IncidentNotFound, InvalidTransition
from incimesh.core.models import Actor, Incident, Model, Principal
from incimesh.core.ports import ConflictError

log = logging.getLogger(__name__)


class Health(Model):
    status: str
    profile: str
    sources: tuple[str, ...]


class DecisionRequest(Model):
    decision: Literal["acknowledge", "approve", "escalate", "resolve"]
    actor: str
    """Who is deciding. Auth is off locally, so the request names them."""


def decide(runtime: Runtime, incident_id: str, request: DecisionRequest) -> Incident:
    lifecycle = runtime.lifecycle
    actor = Actor(type="human", id=request.actor)
    match request.decision:
        case "acknowledge":
            return lifecycle.acknowledge(incident_id, actor)
        case "approve":
            return lifecycle.approve(incident_id, Principal(type="human", id=request.actor))[0]
        case "escalate":
            return lifecycle.escalate(incident_id, actor)
        case "resolve":
            return lifecycle.resolve(incident_id, actor)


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
        runtime.recover()
        stop = threading.Event()
        worker = threading.Thread(target=run_worker, args=(runtime, stop, tick_seconds))
        worker.start()
        yield
        stop.set()
        worker.join()
        runtime.runner.shutdown()

    api = FastAPI(title="IncidentMesh", lifespan=lifespan)

    @api.get("/api/health")
    def health() -> Health:
        return Health(
            status="ok",
            profile=runtime.config.profile,
            sources=tuple(source.id for source in runtime.sources),
        )

    @api.post("/api/incidents/{incident_id}/decisions")
    def decision(incident_id: str, request: DecisionRequest) -> Incident:
        """Acknowledge, approve, escalate or resolve, from the dashboard or Slack."""
        try:
            return decide(runtime, incident_id, request)
        except IncidentNotFound as error:
            raise HTTPException(404, str(error)) from error
        except NotAllowed as error:
            raise HTTPException(403, str(error)) from error
        except (InvalidTransition, ConflictError) as error:
            raise HTTPException(409, str(error)) from error

    return api


def app() -> FastAPI:
    return create_app(build(Config.from_env(os.environ)))
