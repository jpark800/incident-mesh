"""The incimesh command line: run scenarios, list pages and act on incidents."""

import argparse
import os
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from incimesh.app.composition import Runtime, build
from incimesh.app.config import Config
from incimesh.core.approvals import NotAllowed
from incimesh.core.lifecycle import IncidentNotFound, InvalidTransition
from incimesh.core.memory import seed_documents
from incimesh.core.models import Actor, Incident, IncidentEvent, Principal, RosterEntry
from incimesh.core.ports import ConflictError
from incimesh.core.scenario import Scenario, load_scenario

EPILOG = (
    "Investigations, escalation checks and updates to the sources run in the server, so start "
    "it with `npm run dev` for those to happen. `incimesh run` does them itself."
)
SETTLE_SECONDS = 120


def scenario_arg(runtime: Runtime, name: str) -> Scenario:
    path = Path(name)
    if path.suffix != ".yaml":
        path = runtime.config.scenarios_dir / f"{name}.yaml"
    return load_scenario(path)


def fire_scenario(runtime: Runtime, scenario: Scenario, wait: bool) -> list[Incident]:
    """Start the simulated service on the scenario and fire its alerts through the sources."""
    runtime.load(scenario)
    incidents: list[Incident] = []
    start = time.monotonic()
    for alert in sorted(scenario.alerts, key=lambda a: a.delay_seconds):
        if wait:
            time.sleep(max(0.0, alert.delay_seconds - (time.monotonic() - start)))
        for event, incident in runtime.fire_alert(scenario, alert):
            if incident is None:
                outcome = "ignored as a duplicate"
            elif incident.version == 1:
                outcome = f"opened incident {incident.id}"
            else:
                outcome = f"grouped into incident {incident.id}"
            print(f"{event.source} alert {event.source_alert_id}: {outcome}")
            incidents += [incident] if incident else []
    return incidents


def fire(runtime: Runtime, args: argparse.Namespace) -> None:
    fire_scenario(runtime, scenario_arg(runtime, args.scenario), wait=not args.no_wait)


def settle(runtime: Runtime, incident_id: str) -> Incident:
    """Do the server's work in this process until the investigation stops running."""
    deadline = time.monotonic() + SETTLE_SECONDS
    while True:
        runtime.tick()
        runtime.runner.wait()
        incident = runtime.store.get_incident(incident_id)
        assert incident is not None
        if incident.investigation_status not in (None, "running"):
            runtime.tick()
            return incident
        if time.monotonic() > deadline:
            sys.exit(f"incimesh: the investigation of {incident_id} is still running")
        time.sleep(0.05)


def run(runtime: Runtime, args: argparse.Namespace) -> None:
    """Fire a scenario, investigate, approve the proposed action, and print the incident."""
    roster = runtime.settings.load().roster
    approver = args.actor or (roster[0].name if roster else None)
    if approver is None:
        sys.exit("incimesh: the roster is empty; add someone with `incimesh roster NAME`")
    [incident, *_] = fire_scenario(runtime, scenario_arg(runtime, args.scenario), wait=False)
    incident = settle(runtime, incident.id)
    try:
        if incident.investigation_status == "awaiting_decision":
            assert incident.proposed_action is not None
            print(f"{approver} approves {proposal(incident)}")
            runtime.lifecycle.approve(incident.id, Principal(type="human", id=approver))
            settle(runtime, incident.id)
        show(runtime, argparse.Namespace(incident=incident.id))
    finally:
        runtime.runner.shutdown()


def proposal(incident: Incident) -> str:
    action = incident.proposed_action
    if action is None:
        return "none"
    params = ", ".join(f"{key}={value}" for key, value in action.params.items())
    return f"{action.name}({params})"


def approve(runtime: Runtime, args: argparse.Namespace) -> None:
    incident, approval = runtime.lifecycle.approve(
        args.incident, Principal(type="human", id=args.actor)
    )
    print(f"{incident.id}: {args.actor} approved {proposal(incident)} ({approval.id})")


def incidents(runtime: Runtime, args: argparse.Namespace) -> None:
    rows = runtime.store.list_incidents()
    if not rows:
        print("No incidents.")
    for incident in rows:
        print(
            f"{incident.id}  {incident.opened_at:%Y-%m-%d %H:%M}  {incident.state:<12}  "
            f"{incident.service}  {incident.title}"
        )


def pages(runtime: Runtime, args: argparse.Namespace) -> None:
    found = [
        (event, incident)
        for incident in runtime.store.list_incidents()
        for event in runtime.store.events(incident.id)
        if event.type == "page"
    ]
    if not found:
        print("No pages.")
    for event, incident in sorted(found, key=lambda pair: pair[0].at):
        to = event.data["to"] or "nobody on the roster"
        print(
            f"{event.at:%Y-%m-%d %H:%M:%S}  {incident.id}  {incident.state:<12}  "
            f"{to}  {incident.title}"
        )


def show(runtime: Runtime, args: argparse.Namespace) -> None:
    incident = runtime.store.get_incident(args.incident)
    if incident is None:
        raise IncidentNotFound(f"no incident {args.incident}")
    events = runtime.store.events(incident.id)
    owner = incident.owner
    print(f"{incident.id}  {incident.title}")
    print(f"Service: {incident.service}  State: {incident.state}")
    team = owner.team if owner else "no owner listed"
    print(f"Owner: {team} ({owner.rotation})" if owner and owner.rotation else f"Owner: {team}")
    print(f"Investigation: {incident.investigation_status or 'not started'}")
    print(f"Proposed action: {proposal(incident)}")
    print("Alerts:")
    for ref in incident.alerts:
        results = [
            e.data
            for e in events
            if e.type == "alert_action_result"
            and (e.data["source"], e.data["source_alert_id"]) == (ref.source, ref.source_alert_id)
        ]
        last = f", last action {results[-1]['action']}: {results[-1]['status']}" if results else ""
        print(f"  {ref.source} {ref.source_alert_id}: {ref.status}{last}")
    print("Timeline:")
    for event in events:
        print(f"  {event.at:%H:%M:%S}  {describe(event)}")


def describe(event: IncidentEvent) -> str:
    data = event.data
    match event.type:
        case "page":
            return f"paged {data['to'] or 'nobody on the roster'}"
        case "alert_action_result":
            return f"{data['source']} {data['action']}: {data['status']}"
        case "opened" | "alert_grouped" | "recovery_reported" | "alert_echo":
            return f"{event.type.replace('_', ' ')}: {data['source']} {data['source_alert_id']}"
        case "tool_called":
            return f"called {data['tool']}" + (" (failed)" if data["error"] else "")
        case "tool_call_rejected" | "proposal_rejected":
            name = data.get("tool") or data.get("action")
            return f"{event.type.replace('_', ' ')}: {name}: {data['reason']}"
        case "diagnosis":
            return f"diagnosis: {data['root_cause']}, {data['confidence']} confidence"
        case "approved":
            return f"{data['action']} approved by {event.actor.id} ({data['approval_id']})"
        case "action_result":
            return f"{data['action']}: {'succeeded' if data['succeeded'] else 'failed'}"
        case "verified":
            return "recovery verified" if data["recovered"] else "not recovered"
        case "investigation_stopped":
            return f"investigation stopped: {data['reason']}"
        case _:
            return f"{event.type.replace('_', ' ')} by {event.actor.id}"


def roster(runtime: Runtime, args: argparse.Namespace) -> None:
    if args.names:
        people = tuple(RosterEntry(name=name) for name in args.names)
        runtime.settings.save(runtime.settings.load().model_copy(update={"roster": people}))
    people = runtime.settings.load().roster
    print("Roster, in escalation order: " + (", ".join(p.name for p in people) or "empty"))


def act(change: Callable[[Runtime, str, Actor], Incident]):
    def command(runtime: Runtime, args: argparse.Namespace) -> None:
        incident = change(runtime, args.incident, Actor(type="human", id=args.actor))
        print(f"{incident.id} is {incident.state}")

    return command


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="incimesh", epilog=EPILOG)
    commands = root.add_subparsers(required=True)

    command = commands.add_parser("fire", help="fire a scenario's alerts through the sources")
    command.add_argument("scenario", help="a scenario ID from scenarios/, or a path to its YAML")
    command.add_argument("--no-wait", action="store_true", help="skip each alert's delay")
    command.set_defaults(run=fire)

    command = commands.add_parser(
        "run", help="fire a scenario, investigate, approve the proposal and show the result"
    )
    command.add_argument("scenario", help="a scenario ID from scenarios/, or a path to its YAML")
    command.add_argument("--as", dest="actor", help="who approves (default: first on the roster)")
    command.set_defaults(run=run)

    commands.add_parser("incidents", help="list incidents").set_defaults(run=incidents)
    commands.add_parser("pages", help="list pages").set_defaults(run=pages)

    command = commands.add_parser("show", help="show an incident and its timeline")
    command.add_argument("incident")
    command.set_defaults(run=show)

    changes: dict[str, Callable[[Runtime, str, Actor], Incident]] = {
        "ack": lambda runtime, i, actor: runtime.lifecycle.acknowledge(i, actor),
        "escalate": lambda runtime, i, actor: runtime.lifecycle.escalate(i, actor),
        "resolve": lambda runtime, i, actor: runtime.lifecycle.resolve(i, actor),
    }
    for name, change in changes.items():
        command = commands.add_parser(name, help=f"{name} an incident")
        command.add_argument("incident")
        command.add_argument("--as", dest="actor", default="local-user", help="who is acting")
        command.set_defaults(run=act(change))

    command = commands.add_parser("approve", help="approve an incident's proposed action")
    command.add_argument("incident")
    command.add_argument("--as", dest="actor", default="local-user", help="who is approving")
    command.set_defaults(run=approve)

    commands.add_parser(
        "seed-memory", help="add the seed memory to the AWS profile's memory (S3 Vectors)"
    ).set_defaults(run=seed_memory)

    command = commands.add_parser("roster", help="show the roster, or replace it")
    command.add_argument("names", nargs="*", help="names in escalation order")
    command.set_defaults(run=roster)
    return root


def seed_memory(runtime: Runtime, _: argparse.Namespace) -> None:
    """The local profile loads the seed memory from its files at startup; on AWS the memory is
    kept in S3 Vectors, so each deploy replaces the seed memory there. Documents keep their IDs,
    so adding them again replaces them, and seed documents no longer in the files are removed
    (#181). Written-back resolutions and scenario fixtures stay."""
    if runtime.config.profile == "local":
        sys.exit("incimesh: the local profile loads the seed memory at startup")
    documents = seed_documents(runtime.config.memory_dir)
    if not documents:
        sys.exit(f"incimesh: no seed memory in {runtime.config.memory_dir}; nothing was changed")
    removed = runtime.retriever.replace_seed(documents)
    print(f"added {len(documents)} memory documents, removed {len(removed)}")
    for doc_id in removed:
        print(f"  removed {doc_id}")


def main(argv: Sequence[str] | None = None) -> None:
    args = parser().parse_args(argv)
    runtime = build(Config.from_env(os.environ))
    try:
        args.run(runtime, args)
    except (IncidentNotFound, InvalidTransition, ConflictError, NotAllowed) as error:
        sys.exit(f"incimesh: {error}")
