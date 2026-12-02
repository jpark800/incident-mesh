from datetime import timedelta
from pathlib import Path
from typing import Literal

from incimesh.adapters.local.bm25 import MEMORY_SCHEMA, Bm25Retriever, tokens
from incimesh.adapters.local.sqlite import Database
from incimesh.core.memory import document_id, draft_resolution, seed_documents
from incimesh.core.models import (
    SYSTEM,
    Actor,
    AlertRef,
    Diagnosis,
    Incident,
    IncidentEvent,
    ProposedAction,
    Resolution,
)
from tests.helpers import NOW, ROOT, scenario

GROUND_TRUTH: dict[Literal["runbooks", "incidents"], set[str]] = {
    "runbooks": {"checkout-error-burst", "checkout-rollback"},
    "incidents": {"INC-2026-0114"},
}


def seeded(tmp_path: Path) -> Bm25Retriever:
    retriever = Bm25Retriever(Database(tmp_path / "memory.db", MEMORY_SCHEMA))
    retriever.load(seed_documents(ROOT / "data"))
    return retriever


def test_seed_memory_has_twelve_runbooks_chunked_by_heading_and_thirteen_incidents():
    documents = seed_documents(ROOT / "data")
    runbooks = [d for d in documents if d.collection == "runbooks"]
    incidents = [d for d in documents if d.collection == "incidents"]

    assert len({document_id(d.id) for d in runbooks}) == 12
    assert len(incidents) == 13
    rollback = [d for d in runbooks if document_id(d.id) == "checkout-rollback"]
    assert [d.title for d in rollback] == [
        "Roll back a checkout deploy",
        "Roll back a checkout deploy: When to roll back",
        "Roll back a checkout deploy: Steps",
        "Roll back a checkout deploy: If it doesn't help",
    ]
    assert {d.service for d in documents} == {"checkout", "inventory", "search", "*"}


def test_retrieval_for_scenario_1_returns_its_ground_truth_and_only_checkout(tmp_path: Path):
    retriever = seeded(tmp_path)
    calls = {
        c.call: c.args["query"]
        for c in scenario("bad-deploy-checkout").script.calls
        if "query" in c.args
    }

    for collection, expected in GROUND_TRUTH.items():
        query = calls[f"search_{collection}"]
        hits = retriever.search(collection, query, "checkout", "error_rate", limit=3)
        assert expected <= {document_id(hit.document.id) for hit in hits}
        assert {hit.document.service for hit in hits} <= {"checkout", "*"}


def test_other_services_documents_never_match_checkout(tmp_path: Path):
    retriever = seeded(tmp_path)

    for collection in GROUND_TRUTH:
        for query in ("inventory database failover", "search index latency", "checkout errors"):
            hits = retriever.search(collection, query, "checkout", limit=20)
            assert {hit.document.service for hit in hits} <= {"checkout", "*"}
    [inventory] = retriever.search("runbooks", "inventory database failover", "inventory")
    assert document_id(inventory.document.id) == "inventory-db-failover"


def test_added_documents_persist_but_loaded_ones_do_not(tmp_path: Path):
    retriever = seeded(tmp_path)
    resolution = Resolution.from_markdown((ROOT / "data/incidents/INC-2026-0114.md").read_text())
    retriever.add(
        seed_documents(ROOT / "data")[0].model_copy(
            update={"id": "written-back", "text": resolution.body}
        )
    )

    reopened = Bm25Retriever(Database(tmp_path / "memory.db", MEMORY_SCHEMA))

    assert set(reopened.documents) == {"written-back"}


def test_tokens_keep_compound_words_and_their_parts():
    assert tokens("Rolled back v1.4.2; error_rate high") == [
        "rolled",
        "back",
        "v1.4.2",
        "v1",
        "4",
        "2",
        "error_rate",
        "error",
        "rate",
        "high",
    ]


def event(type: str, minutes: int, actor: Actor = SYSTEM, **data: object) -> IncidentEvent:
    return IncidentEvent(
        id=f"evt-{type}-{minutes}",
        incident_id="inc-1",
        type=type,
        at=NOW + timedelta(minutes=minutes),
        actor=actor,
        data=dict(data),
    )


INCIDENT = Incident(
    id="inc-1",
    service="checkout",
    alert_type="error_rate",
    title="checkout error_rate above 0.05",
    state="closed",
    alerts=(AlertRef(source="alertmanager", source_alert_id="fp-1", status="firing"),),
    opened_at=NOW,
)
ROLLBACK = ProposedAction(
    name="rollback_deploy", params={"service": "checkout", "to_version": "v1.4.1"}
)


def test_a_drafted_resolution_records_the_diagnosis_action_and_verification():
    diagnosis = Diagnosis(
        summary="v1.4.2 broke checkout",
        root_cause="bad_deploy",
        explanation="Every failed request ran v1.4.2.",
        evidence=(),
        confidence="high",
        proposed_action=ROLLBACK,
    )
    log = [
        event("opened", 0, source="alertmanager", summary="checkout error_rate above 0.05"),
        event("diagnosis", 1, **diagnosis.model_dump(mode="json")),
        event(
            "approved",
            2,
            Actor(type="human", id="Ana"),
            action="rollback_deploy",
            approval_id="apr-1",
        ),
        event("action_result", 3, action="rollback_deploy", params=ROLLBACK.params, succeeded=True),
        event("verified", 4, recovered=True),
        event("closed", 5),
    ]

    resolution = draft_resolution(INCIDENT, log)

    assert (resolution.title, resolution.root_cause, resolution.action_taken) == (
        "v1.4.2 broke checkout",
        "bad_deploy",
        "rollback_deploy",
    )
    assert resolution.resolved_at == NOW + timedelta(minutes=5)
    assert "approved by Ana. Recovery was verified. Closed by incimesh." in resolution.body
    assert Resolution.from_markdown(resolution.to_markdown()) == resolution


def test_without_a_diagnosis_the_resolution_keeps_the_partial_findings():
    log = [
        event("opened", 0, source="alertmanager", summary="checkout error_rate above 0.05"),
        event("tool_called", 1, tool="alertmanager.query_metrics", preview='{"points": []}'),
        event("investigation_stopped", 2, reason="the incident was resolved"),
        event("closed", 2, Actor(type="human", id="Ana")),
    ]

    resolution = draft_resolution(INCIDENT, log)

    assert (resolution.root_cause, resolution.action_taken) == ("unknown", "none")
    assert '- alertmanager.query_metrics: {"points": []}' in resolution.body
    assert "Closed by Ana without an action run by IncidentMesh." in resolution.body
