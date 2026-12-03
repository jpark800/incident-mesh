"""Long-term memory: the seed documents, and resolutions written back when incidents close."""

import re
from collections.abc import Sequence
from pathlib import Path

import yaml

from incimesh.core.models import (
    Diagnosis,
    Incident,
    IncidentEvent,
    MemoryDocument,
    Resolution,
)


def document_id(memory_id: str) -> str:
    """The document a search result comes from: runbook chunks are `<runbook>#<n>`."""
    return memory_id.split("#", 1)[0]


def runbook_chunks(name: str, text: str) -> list[MemoryDocument]:
    """A runbook split at its `##` headings, each chunk carrying the runbook's metadata."""
    _, frontmatter, body = text.split("---\n", 2)
    meta = yaml.safe_load(frontmatter)
    sections = re.split(r"\n(?=## )", body.strip())
    return [
        MemoryDocument(
            id=f"{name}#{n}",
            collection="runbooks",
            title=meta["title"] if n == 0 else f"{meta['title']}: {section.splitlines()[0][3:]}",
            service=meta["service"],
            alert_types=tuple(meta["alert_types"]),
            text=section,
        )
        for n, section in enumerate(sections)
    ]


def resolution_document(resolution: Resolution) -> MemoryDocument:
    facts = (
        f"Root cause: {resolution.root_cause}. Action taken: {resolution.action_taken}. "
        f"Sources: {', '.join(resolution.sources)}."
    )
    return MemoryDocument(
        id=resolution.id,
        collection="incidents",
        title=resolution.title,
        service=resolution.service,
        alert_types=resolution.alert_types,
        text=f"{facts}\n\n{resolution.body}",
    )


def seed_documents(root: Path) -> list[MemoryDocument]:
    """The runbooks in `root/runbooks` and past incidents in `root/incidents`."""
    documents = [
        chunk
        for path in sorted((root / "runbooks").glob("*.md"))
        for chunk in runbook_chunks(path.stem, path.read_text())
    ]
    documents += [
        resolution_document(Resolution.from_markdown(path.read_text()))
        for path in sorted((root / "incidents").glob("*.md"))
    ]
    return documents


def draft_resolution(incident: Incident, events: Sequence[IncidentEvent]) -> Resolution:
    """The resolution summary for a closed incident, drafted from its event log in plain code.

    It uses the diagnosis if there is one, and otherwise the investigation's partial findings,
    plus any notes people added to the incident.
    """
    diagnoses = [Diagnosis.model_validate(e.data) for e in events if e.type == "diagnosis"]
    diagnosis = diagnoses[-1] if diagnoses else None
    succeeded = [e.data for e in events if e.type == "action_result" and e.data["succeeded"]]
    closed_at = next((e.at for e in reversed(events) if e.type == "closed"), events[-1].at)

    timeline = [f"- {e.at:%Y-%m-%d %H:%M} {describe(e)}" for e in events if e.type in TIMELINE]
    if diagnosis is not None:
        summary = diagnosis.explanation.strip()
        if not summary.startswith(diagnosis.summary):
            summary = f"{diagnosis.summary}.\n\n{summary}"
        evidence = [f"- {ref.summary}" for ref in diagnosis.evidence]
    else:
        summary = "The investigation ended without a diagnosis."
        evidence = [
            f"- {e.data['tool']}: {e.data['preview']}" for e in events if e.type == "tool_called"
        ]
    closer = next((e.actor.id for e in reversed(events) if e.type == "closed"), "unknown")
    if succeeded:
        action = succeeded[-1]
        params = ", ".join(f"`{key}: {value}`" for key, value in action["params"].items())
        approver = next(e.actor.id for e in reversed(events) if e.type == "approved")
        verified = any(e.type == "verified" and e.data["recovered"] for e in events)
        resolution = (
            f"Ran `{action['action']}` ({params}), approved by {approver}. "
            + ("Recovery was verified. " if verified else "Recovery wasn't verified. ")
            + f"Closed by {closer}."
        )
    else:
        resolution = f"Closed by {closer} without an action run by IncidentMesh."
    title = diagnosis.summary if diagnosis else incident.title
    notes = [f"- {e.actor.id}: {e.data['text']}" for e in events if e.type == "note"]
    sections = [
        f"# {title}",
        f"## Summary\n\n{summary}",
        "## Timeline (UTC)\n\n" + "\n".join(timeline),
        "## Evidence\n\n" + ("\n".join(evidence) or "None gathered."),
        f"## Resolution\n\n{resolution}",
        *(["## Notes\n\n" + "\n".join(notes)] if notes else []),
        "## Lessons\n\nNone recorded.",
    ]
    body = "\n\n".join(sections)
    return Resolution(
        id=incident.id,
        title=title,
        service=incident.service,
        alert_types=(incident.alert_type,),
        sources=tuple(dict.fromkeys(ref.source for ref in incident.alerts)),
        root_cause=diagnosis.root_cause if diagnosis else "unknown",
        action_taken=succeeded[-1]["action"] if succeeded else "none",
        opened_at=incident.opened_at,
        resolved_at=closed_at,
        body=body,
    )


TIMELINE = {
    "opened",
    "alert_grouped",
    "acknowledged",
    "diagnosis",
    "approved",
    "action_result",
    "verified",
    "closed",
    "investigation_stopped",
}


def describe(event: IncidentEvent) -> str:
    data = event.data
    match event.type:
        case "opened" | "alert_grouped":
            return f"{event.type.replace('_', ' ')}: {data['source']} {data['summary']}"
        case "diagnosis":
            return f"diagnosis: {data['root_cause']}, {data['confidence']} confidence"
        case "approved":
            return f"{data['action']} approved by {event.actor.id}"
        case "action_result":
            outcome = "succeeded" if data["succeeded"] else "failed"
            return f"{data['action']} {outcome}"
        case "verified":
            return "recovery verified" if data["recovered"] else "not recovered"
        case "investigation_stopped":
            return f"investigation stopped: {data['reason']}"
        case _:
            return f"{event.type.replace('_', ' ')} by {event.actor.id}"
