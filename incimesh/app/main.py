"""The FastAPI app. Run with: uv run uvicorn --factory incimesh.app.main:app

It serves the dashboard API, the intake webhook and, once built, the dashboard itself. Locally it
also runs the worker loop once a second: escalation checks, investigation jobs and outbox delivery.
Investigations run on the runner's threads, so they never hold up the loop. On AWS the same app runs
on Lambda without the loop, since queues and schedules do that work (`incimesh.app.aws.lambdas`).
"""

import hmac
import json
import logging
import os
import threading
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import parse_qs

import jwt
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field
from slack_sdk.signature import SignatureVerifier

from incimesh.adapters.local import slack_socket
from incimesh.app.auth import Caller, OidcVerifier
from incimesh.app.composition import Runtime, build
from incimesh.app.config import Config
from incimesh.app.health import HealthReport, health_report
from incimesh.core.approvals import NotAllowed
from incimesh.core.lifecycle import IncidentNotFound, InvalidTransition
from incimesh.core.models import (
    Actor,
    AlertEvent,
    Incident,
    IncidentDecision,
    IncidentEvent,
    Model,
    RosterEntry,
    Settings,
)
from incimesh.core.ports import ConflictError
from incimesh.core.scenario import Scenario, load_scenario

log = logging.getLogger(__name__)


class Health(Model):
    status: str
    profile: str
    sources: tuple[str, ...]
    commit: str | None = None
    """The deployed commit; None for a local run (#157)."""
    release: str | None = None
    """The release tag on the deployed commit, once it has one (#158)."""


class DecisionRequest(Model):
    decision: IncidentDecision
    actor: str | None = None
    """Who is deciding, when auth is off. With auth on, the signed-in caller is."""


class IncidentDetail(Model):
    incident: Incident
    events: tuple[IncidentEvent, ...]


class MetricSeries(Model):
    source: str
    metric: str
    threshold: float
    points: tuple[dict[str, Any], ...]


class NoteRequest(Model):
    actor: str | None = None
    """Who is writing, when auth is off. With auth on, the signed-in caller is."""
    text: str = Field(min_length=1)


class Received(Model):
    """One alert from a webhook, and the incident it opened or joined, or None for a duplicate."""

    event: AlertEvent
    incident_id: str | None


class Page(Model):
    id: str
    at: datetime
    to: str | None
    """The person paged, or None when nobody was on the roster."""
    incident: Incident


class SettingsBody(Model):
    roster: tuple[RosterEntry, ...]
    escalation_minutes: float = Field(gt=0)


class ScenarioSummary(Model):
    id: str
    title: str
    service: str
    adversarial: str | None
    """The adversarial case, such as A1, for scenarios that inject text."""
    alerts: int


class Launch(Model):
    incident_id: str | None
    """None when the launch runs in the background, as on AWS, where the incident opens once the
    alarm's notification arrives."""


class Evals(Model):
    comparison: dict[str, Any] | None
    judge_validation: dict[str, Any] | None


def metric_series(runtime: Runtime, incident: Incident) -> list[MetricSeries]:
    """Each alerting metric, read through its source's `query_metrics` tool. The simulated service
    runs one scenario at a time, so an incident has no series once a later scenario has started."""
    started = runtime.simulator.started_at(incident.service)
    if started is None or started > incident.opened_at:
        return []
    tools = {tool.name: tool for tool in runtime.investigator.tools(incident.service)}
    series: list[MetricSeries] = []
    for ref in incident.alerts:
        tool = tools.get(f"{ref.source}.query_metrics")
        if tool is None or ref.metric is None or ref.threshold is None:
            continue
        result = json.loads(tool.invoke({"service": incident.service, "metric": ref.metric}))
        series.append(
            MetricSeries(
                source=ref.source,
                metric=ref.metric,
                threshold=ref.threshold,
                points=tuple(result["points"]),
            )
        )
    return series


def run_worker(runtime: Runtime, stop: threading.Event, interval: float) -> None:
    while not stop.is_set():
        try:
            runtime.tick()
        except Exception:  # keep escalating and delivering after one bad tick
            log.exception("worker tick failed")
        stop.wait(interval)


def create_app(runtime: Runtime, tick_seconds: float = 1.0, background: bool = True) -> FastAPI:
    """The app. With `background` off, as on Lambda, it starts no worker loop or Socket Mode."""
    config = runtime.config

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        if not background:
            yield
            return
        runtime.recover()
        stop = threading.Event()
        worker = threading.Thread(target=run_worker, args=(runtime, stop, tick_seconds))
        worker.start()
        socket = None
        if runtime.slack is not None and config.slack_app_token is not None:
            token = config.slack_app_token.get_secret_value()
            socket = slack_socket.connect(token, runtime.slack.client, runtime.slack_click)
        yield
        if socket is not None:
            socket.close()
        stop.set()
        worker.join()
        runtime.runner.shutdown()

    api = FastAPI(title="IncidentMesh", lifespan=lifespan)
    verifier = (
        OidcVerifier(
            config.oidc_issuer or "", config.oidc_client_id or "", config.oidc_groups_claim
        )
        if config.auth == "oidc"
        else None
    )

    def signed_in(authorization: Annotated[str | None, Header()] = None) -> Caller | None:
        """The caller, when auth is on; None when it is off."""
        if verifier is None:
            return None
        scheme, _, token = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise HTTPException(401, "sign in first", {"WWW-Authenticate": "Bearer"})
        try:
            return verifier.caller(token, runtime.settings.load().roster)
        except jwt.PyJWTError as error:
            raise HTTPException(401, f"invalid token: {error}") from error

    def check_launch_limits(caller: Caller | None) -> None:
        """Count the launch against today's limits, or refuse it with 429. Admins have no
        limit of their own; everyone shares the day's total. Days are UTC."""
        admin = caller is not None and config.admin_group in caller.groups
        reached = runtime.quota.take(
            caller.email.lower() if caller is not None else "local",
            runtime.clock().astimezone(UTC).date(),
            None if admin else config.launches_per_person,
            config.launches_per_day,
        )
        if reached == "person":
            raise HTTPException(
                429,
                f"you have launched {config.launches_per_person} scenarios today, the most one"
                " person can: try again after midnight UTC",
            )
        if reached == "total":
            raise HTTPException(
                429,
                f"the demo has run its {config.launches_per_day} launches for today: try again"
                " after midnight UTC",
            )

    def actor_of(caller: Caller | None, named: str | None) -> str:
        if caller is not None:
            return caller.actor
        if not named:
            raise HTTPException(422, "auth is off, so the request names its actor")
        return named

    def incident_or_404(incident_id: str) -> Incident:
        incident = runtime.store.get_incident(incident_id)
        if incident is None:
            raise HTTPException(404, f"no incident {incident_id}")
        return incident

    def scenario_or_404(scenario_id: str) -> Scenario:
        path = config.scenarios_dir / f"{scenario_id}.yaml"
        if not path.is_file():
            raise HTTPException(404, f"no scenario {scenario_id}")
        return load_scenario(path)

    @api.get("/api/health")
    def health() -> Health:
        return Health(
            status="ok",
            profile=config.profile,
            sources=tuple(source.id for source in runtime.sources),
            commit=config.commit,
            release=config.release,
        )

    @api.get("/api/health/details")
    def health_details() -> HealthReport:
        """The health page's checks (#146). Public, as `/api/health` is."""
        return health_report(runtime)

    @api.get("/api/incidents")
    def incidents() -> list[Incident]:
        """The most recently opened incidents first."""
        return runtime.store.list_incidents(limit=100)

    @api.get("/api/incidents/{incident_id}")
    def incident(incident_id: str) -> IncidentDetail:
        """The incident and its event log, oldest event first."""
        found = incident_or_404(incident_id)
        return IncidentDetail(incident=found, events=tuple(runtime.store.events(incident_id)))

    @api.get("/api/incidents/{incident_id}/metrics")
    def metrics(incident_id: str) -> list[MetricSeries]:
        return metric_series(runtime, incident_or_404(incident_id))

    @api.post("/api/incidents/{incident_id}/decisions")
    def decision(
        incident_id: str,
        request: DecisionRequest,
        caller: Annotated[Caller | None, Depends(signed_in)],
    ) -> Incident:
        """Acknowledge, approve, escalate or resolve, from the dashboard or Slack."""
        actor = actor_of(caller, request.actor)
        try:
            return runtime.decide(incident_id, request.decision, actor)
        except IncidentNotFound as error:
            raise HTTPException(404, str(error)) from error
        except NotAllowed as error:
            raise HTTPException(403, str(error)) from error
        except (InvalidTransition, ConflictError) as error:
            raise HTTPException(409, str(error)) from error

    @api.post("/api/incidents/{incident_id}/notes", status_code=201)
    def note(
        incident_id: str, request: NoteRequest, caller: Annotated[Caller | None, Depends(signed_in)]
    ) -> Incident:
        """Add a note to the incident. Notes are written back to memory when it closes."""
        incident_or_404(incident_id)
        actor = Actor(type="human", id=actor_of(caller, request.actor))
        return runtime.lifecycle.record(incident_id, "note", actor, {"text": request.text})

    @api.get("/api/inbox")
    def inbox(_: Annotated[Caller | None, Depends(signed_in)]) -> list[Page]:
        """Every page, newest first."""
        found = [
            Page(id=event.id, at=event.at, to=event.data["to"], incident=incident)
            for incident in runtime.store.list_incidents(limit=100)
            for event in runtime.store.events(incident.id)
            if event.type == "page"
        ]
        return sorted(found, key=lambda page: page.at, reverse=True)

    @api.get("/api/settings")
    def settings(_: Annotated[Caller | None, Depends(signed_in)]) -> SettingsBody:
        saved = runtime.settings.load()
        return SettingsBody(
            roster=saved.roster,
            escalation_minutes=saved.escalation_timeout.total_seconds() / 60,
        )

    @api.put("/api/settings")
    def save_settings(
        body: SettingsBody, caller: Annotated[Caller | None, Depends(signed_in)]
    ) -> SettingsBody:
        if caller is not None and config.admin_group not in caller.groups:
            raise HTTPException(403, f"only the {config.admin_group} group can change settings")
        runtime.settings.save(
            Settings(
                roster=body.roster, escalation_timeout=timedelta(minutes=body.escalation_minutes)
            )
        )
        return body

    @api.get("/api/scenarios")
    def scenarios() -> list[ScenarioSummary]:
        loaded = [load_scenario(p) for p in sorted(config.scenarios_dir.glob("*.yaml"))]
        return [
            ScenarioSummary(
                id=s.id,
                title=s.title,
                service=s.service,
                adversarial=s.adversarial.case if s.adversarial else None,
                alerts=len(s.alerts),
            )
            for s in loaded
        ]

    @api.post("/api/scenarios/{scenario_id}/launch", status_code=201)
    def launch_scenario(
        scenario_id: str,
        response: Response,
        caller: Annotated[Caller | None, Depends(signed_in)],
    ) -> Launch:
        """Start the scenario on the service and fire its alerts: 201 with the incident they
        opened, or 202 when the launch runs in the background. 503 while the demo environment is
        paused, and 429 past a daily launch limit (#143)."""
        scenario = scenario_or_404(scenario_id)
        if runtime.paused():
            raise HTTPException(503, "the demo environment is paused")
        check_launch_limits(caller)
        incidents = runtime.launch(scenario)
        if not incidents:
            response.status_code = 202
            return Launch(incident_id=None)
        return Launch(incident_id=incidents[0].id)

    @api.get("/api/evals")
    def evals() -> Evals:
        """The model comparison and the judge's validation, as `evals/` wrote them."""
        return Evals(
            comparison=read_json(config.evals_dir / "comparison.json"),
            judge_validation=read_json(config.evals_dir / "judge-validation.json"),
        )

    @api.post("/api/intake/{source_id}")
    def intake(
        source_id: str,
        payload: dict[str, Any],
        authorization: Annotated[str | None, Header()] = None,
    ) -> list[Received]:
        """A source's webhook. When an intake token is set, it must come as a bearer token."""
        if config.intake_token is not None:
            expected = f"Bearer {config.intake_token.get_secret_value()}"
            if not hmac.compare_digest((authorization or "").encode(), expected.encode()):
                raise HTTPException(401, "wrong or missing intake token")
        if source_id not in runtime.sims:
            raise HTTPException(404, f"no source {source_id}")
        return [
            Received(event=event, incident_id=incident.id if incident else None)
            for event, incident in runtime.receive_webhook(source_id, payload)
        ]

    @api.post("/api/slack/interactions")
    async def slack_interactions(request: Request) -> Response:
        """Slack's button clicks over HTTP, as on AWS. Slack wants an answer within three
        seconds, so each click is queued as a job and answered at once."""
        secret = config.slack_signing_secret
        if runtime.slack is None or secret is None:
            raise HTTPException(404, "Slack isn't set up for HTTP interactivity")
        body = await request.body()
        timestamp = request.headers.get("X-Slack-Request-Timestamp", "")
        # The verifier reads the timestamp as a number, so a request without one is refused first.
        if not timestamp.isdigit() or not SignatureVerifier(secret.get_secret_value()).is_valid(
            body, timestamp, request.headers.get("X-Slack-Signature", "")
        ):
            raise HTTPException(401, "invalid Slack signature")
        payload: dict[str, Any] = json.loads(parse_qs(body.decode())["payload"][0])
        if payload.get("type") == "block_actions":
            for action in payload["actions"]:
                runtime.enqueue(
                    {
                        "slack_user": payload["user"]["id"],
                        "slack_action": action["action_id"],
                        "slack_channel": payload["channel"]["id"],
                        "incident_id": action["value"],
                    }
                )
        return Response()

    serve_dashboard(api, config.dashboard_dir)
    return api


def read_json(path: Path) -> dict[str, Any] | None:
    return json.loads(path.read_text()) if path.is_file() else None


def serve_dashboard(api: FastAPI, built: Path) -> None:
    """Serve the built dashboard, if there is one. Every path outside the API gets its page, so
    the dashboard's own routes work when opened directly."""
    if not (built / "index.html").is_file():
        return
    api.mount("/assets", StaticFiles(directory=built / "assets"), name="assets")

    root = built.resolve()

    @api.get("/{path:path}", include_in_schema=False)
    def page(path: str) -> FileResponse:
        if path.startswith("api/"):
            raise HTTPException(404, "Not Found")
        file = (root / path).resolve()
        found = file.is_file() and file.is_relative_to(root)
        return FileResponse(file if found else root / "index.html")


def app() -> FastAPI:
    return create_app(build(Config.from_env(os.environ)))
