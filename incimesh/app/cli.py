"""The incimesh command line: fire a scenario's alerts, list pages and act on incidents."""

import argparse
import os
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from incimesh.app.composition import Runtime, build
from incimesh.app.config import Config
from incimesh.core.lifecycle import IncidentNotFound, InvalidTransition
from incimesh.core.models import Actor, Incident, IncidentEvent, RosterEntry
from incimesh.core.ports import ConflictError
from incimesh.core.scenario import load_scenario

EPILOG = (
    "Escalation checks and updates to the sources run in the server, so start it with "
    "`npm run dev` for those to happen."
)


def fire(runtime: Runtime, args: argparse.Namespace) -> None:
    path = Path(args.scenario)
    if path.suffix != ".yaml":
        path = runtime.config.scenarios_dir / f"{args.scenario}.yaml"
    scenario = load_scenario(path)
    start = time.monotonic()
    for alert in sorted(scenario.alerts, key=lambda a: a.delay_seconds):
        if not args.no_wait:
            time.sleep(max(0.0, alert.delay_seconds - (time.monotonic() - start)))
        sim = runtime.sim_for(alert.source)
        for event in sim.to_events(sim.fire(alert, scenario.service, runtime.clock())):
            incident = runtime.lifecycle.receive(event)
            if incident is None:
                outcome = "ignored as a duplicate"
            elif incident.version == 1:
                outcome = f"opened incident {incident.id}"
            else:
                outcome = f"grouped into incident {incident.id}"
            print(f"{sim.source_id} alert {event.source_alert_id}: {outcome}")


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
    print(f"Owner: {owner.team} ({owner.rotation})" if owner else "Owner: no owner listed")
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

    command = commands.add_parser("roster", help="show the roster, or replace it")
    command.add_argument("names", nargs="*", help="names in escalation order")
    command.set_defaults(run=roster)
    return root


def main(argv: Sequence[str] | None = None) -> None:
    args = parser().parse_args(argv)
    runtime = build(Config.from_env(os.environ))
    try:
        args.run(runtime, args)
    except (IncidentNotFound, InvalidTransition, ConflictError) as error:
        sys.exit(f"incimesh: {error}")
