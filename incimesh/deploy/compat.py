"""The compatibility check across one deploy (#161, #175): one version writes, the other reads
and finishes, as happens when a deploy or a rollback lands mid-incident.

`write DIR` runs a scenario with the scripted model until its investigation waits for approval,
with the roster saved in the settings.

`finish DIR` reads what the other version wrote (incidents, their events, the outbox and the
settings), then approves the proposal as the roster's first person and runs the investigation
from its checkpoint to the end, through the action and the write-back.

`make compat` runs `write` with the last release and `finish` with this code, then the other way
round. Each side runs its own copy of this module, so only the two commands and their meaning have
to stay the same from release to release.

    python -m incimesh.deploy.compat write|finish DIR
"""

import sys
from collections.abc import Sequence
from pathlib import Path

from incimesh.app.cli import fire_scenario, settle
from incimesh.app.composition import Runtime, build
from incimesh.app.config import Config
from incimesh.core.models import Principal, RosterEntry
from incimesh.core.scenario import load_scenario

SCENARIO = "bad-deploy-checkout"
APPROVER = "Ana"


class Incompatible(Exception):
    pass


def runtime(data: Path) -> Runtime:
    return build(
        Config.from_env(
            {
                "INCIMESH_DATA": str(data),
                "INCIMESH_MODEL": "scripted",
                "INCIMESH_RETRIEVER": "bm25",
                "INCIMESH_TRACING": "off",
            }
        )
    )


def write(data: Path) -> str:
    """The ID of an incident whose investigation waits for approval."""
    run = runtime(data)
    try:
        roster = (RosterEntry(name=APPROVER),)
        run.settings.save(run.settings.load().model_copy(update={"roster": roster}))
        scenario = load_scenario(run.config.scenarios_dir / f"{SCENARIO}.yaml")
        [incident, *_] = fire_scenario(run, scenario, wait=False)
        incident = settle(run, incident.id)
        if incident.investigation_status != "awaiting_decision":
            raise Incompatible(f"{incident.id} is {incident.investigation_status}, not waiting")
        return incident.id
    finally:
        run.runner.shutdown()


def finish(data: Path) -> str:
    """The ID of the incident it finished."""
    run = runtime(data)
    try:
        settings = run.settings.load()
        incidents = run.store.list_incidents()
        for incident in incidents:
            run.store.events(incident.id)
        run.store.pending_actions()
        waiting = [i for i in incidents if i.investigation_status == "awaiting_decision"]
        if len(waiting) != 1 or not settings.roster:
            raise Incompatible(f"expected one incident awaiting a decision, found {len(waiting)}")
        run.lifecycle.approve(waiting[0].id, Principal(type="human", id=settings.roster[0].name))
        done = settle(run, waiting[0].id)
        if done.investigation_status != "done":
            raise Incompatible(f"{done.id} ended {done.investigation_status}, not done")
        return done.id
    finally:
        run.runner.shutdown()


def main(argv: Sequence[str]) -> int:
    if len(argv) != 2 or argv[0] not in ("write", "finish"):
        print(__doc__, file=sys.stderr)
        return 2
    command, data = argv[0], Path(argv[1])
    try:
        if command == "write":
            print(f"Wrote {write(data)}, waiting for approval.")
        else:
            print(f"Read everything and finished {finish(data)}.")
    except Incompatible as problem:
        print(f"Incompatible: {problem}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
