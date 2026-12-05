"""Killing the server while an incident awaits a decision loses nothing: a new server resumes the
investigation from its checkpoint when someone approves."""

import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from incimesh.core.models import utc_now
from tests.helpers import (
    LOCAL_SOURCES,
    ROOT,
    Clock,
    current,
    events,
    fire,
    local_runtime,
    scenario,
    simulator,
    types,
)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextmanager
def server(data_dir: Path) -> Iterator[tuple[subprocess.Popen[bytes], str]]:
    port = free_port()
    env = os.environ | {"INCIMESH_DATA": str(data_dir), "INCIMESH_SOURCES": str(LOCAL_SOURCES)}
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "--factory",
            "incimesh.app.main:app",
            "--port",
            str(port),
        ],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        wait_for(lambda: healthy(url))
        yield process, url
    finally:
        process.kill()
        process.wait()


def healthy(url: str) -> bool:
    try:
        return httpx.get(f"{url}/api/health").status_code == 200
    except httpx.TransportError:
        return False


def wait_for(condition: Callable[[], bool], seconds: float = 20) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.1)


def test_killing_the_server_at_await_decision_then_approving_resumes_it(tmp_path: Path):
    runtime = local_runtime(tmp_path, clock=utc_now)

    with server(tmp_path) as (first, _):
        incident = fire(runtime, "bad-deploy-checkout")
        wait_for(lambda: current(runtime, incident.id).investigation_status == "awaiting_decision")
        first.send_signal(signal.SIGKILL)
        first.wait()

    with server(tmp_path) as (_, url):
        response = httpx.post(
            f"{url}/api/incidents/{incident.id}/decisions",
            json={"decision": "approve", "actor": "Ana"},
        )
        assert response.status_code == 200
        wait_for(lambda: "written_back" in types(runtime, incident.id))

    closed = current(runtime, incident.id)
    assert (closed.state, closed.investigation_status) == ("closed", "done")
    assert types(runtime, incident.id).count("investigation_started") == 1
    assert len(events(runtime, incident.id, "tool_called")) == 5
    assert simulator(runtime).state("checkout").live_version == "v1.4.1"


@pytest.mark.parametrize(("late", "sources"), [(9, 2), (14, 1)])
def test_a_scenarios_later_alert_fires_only_near_its_due_time(
    tmp_path: Path, late: float, sources: int
):
    """A later alert still fires after a short restart, but one that comes much later, such as a
    jobs-queue retry, belongs to a launch that is over (#151)."""
    clock = Clock()
    runtime = local_runtime(tmp_path, clock=clock)
    [incident] = runtime.launch(scenario("bad-deploy-checkout"))
    clock.advance(late)

    [job] = [job for job in runtime.due(clock()) if "scenario" in job]
    runtime.run_job(job)

    assert len(current(runtime, incident.id).alerts) == sources


def test_the_sweeper_runs_an_investigation_whose_job_was_lost(tmp_path: Path):
    clock = Clock()
    runtime = local_runtime(tmp_path, clock=clock)
    send = runtime.lifecycle.investigation_jobs
    assert send is not None
    lost: list[Mapping[str, str]] = []

    def lose_the_first(job: Mapping[str, str]) -> None:
        if not lost:
            lost.append(job)
        else:
            send(job)

    runtime.lifecycle.investigation_jobs = lose_the_first
    incident = fire(runtime, "bad-deploy-checkout")
    assert current(runtime, incident.id).investigation_status is None

    clock.advance(15)
    runtime.tick()  # the sweeper's check, which queues the job
    runtime.tick()  # the job

    assert "investigation_resumed" in types(runtime, incident.id)
    assert current(runtime, incident.id).investigation_status == "awaiting_decision"
