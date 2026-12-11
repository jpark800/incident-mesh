from incimesh.core.models import MemoryDocument
from incimesh.core.ports import Retriever


def document(doc_id: str, service: str, text: str, collection: str = "runbooks") -> MemoryDocument:
    return MemoryDocument.model_validate(
        {
            "id": doc_id,
            "collection": collection,
            "title": doc_id,
            "service": service,
            "alert_types": ["error_rate"] if "error" in text else ["latency"],
            "text": text,
        }
    )


def test_search_filters_by_service_and_ranks_by_relevance(retriever: Retriever):
    for doc in [
        document("rollback", "checkout", "roll back a bad deploy when errors follow it"),
        document("flags", "checkout", "turn off a feature flag causing latency"),
        document("process", "*", "incident process: errors, paging and roles"),
        document("inventory-rollback", "inventory", "roll back a bad inventory deploy errors"),
        document("past-rollback", "checkout", "rolled back a bad deploy", collection="incidents"),
    ]:
        retriever.add(doc)

    hits = retriever.search("runbooks", "bad deploy errors roll back", service="checkout")

    assert hits[0].id == "rollback"
    assert {hit.id for hit in hits} <= {"rollback", "flags", "process"}
    assert "process" in {hit.id for hit in hits}


def test_search_filters_by_alert_type_and_limit(retriever: Retriever):
    for n in range(4):
        retriever.add(document(f"errors-{n}", "checkout", f"errors runbook {n}"))
    retriever.add(document("latency", "checkout", "slow responses runbook"))

    hits = retriever.search(
        "runbooks", "runbook", service="checkout", alert_type="error_rate", limit=3
    )

    assert len(hits) == 3
    assert all(hit.id.startswith("errors-") for hit in hits)


def test_search_with_nothing_relevant_finds_nothing(retriever: Retriever):
    retriever.add(document("rollback", "checkout", "roll back a bad deploy"))

    assert retriever.search("runbooks", "quantum entanglement", service="checkout") == []
    assert retriever.search("incidents", "roll back", service="checkout") == []


def test_replace_seed_removes_only_seed_documents_left_out(retriever: Retriever):
    retriever.replace_seed(
        [
            document("rollback#0", "checkout", "roll back a bad deploy"),
            document("rollback#1", "checkout", "check errors after the rollback"),
            document("retired#0", "checkout", "obsolete cache runbook"),
            document("retired#1", "checkout", "obsolete cache steps"),
            document("INC-1", "checkout", "obsolete cache incident", collection="incidents"),
        ]
    )
    retriever.add(document("fixture#0", "checkout", "obsolete cache from a fixture"))
    retriever.add(
        document("inc_written", "checkout", "obsolete cache resolved", collection="incidents")
    )

    removed = retriever.replace_seed(
        [
            document("rollback#0", "checkout", "roll back a bad deploy and verify it"),
            document("rollback#1", "checkout", "check errors after the rollback"),
        ]
    )

    assert removed == ["INC-1", "retired#0", "retired#1"]
    runbooks = retriever.search("runbooks", "obsolete cache", service="checkout")
    assert [hit.id for hit in runbooks] == ["fixture#0"]
    incidents = retriever.search("incidents", "obsolete cache", service="checkout")
    assert [hit.id for hit in incidents] == ["inc_written"]
    (hit,) = retriever.search("runbooks", "verify", service="checkout")
    assert hit.text.endswith("verify it")


def test_a_seed_document_added_again_is_no_longer_seed(retriever: Retriever):
    retriever.replace_seed(
        [
            document("cache", "checkout", "clear the cache"),
            document("rollback", "checkout", "roll back a bad deploy"),
        ]
    )
    retriever.add(document("cache", "checkout", "clear the cache, as written back"))

    assert (
        retriever.replace_seed([document("rollback", "checkout", "roll back a bad deploy")]) == []
    )
    (hit,) = retriever.search("runbooks", "cache", service="checkout")
    assert hit.text.endswith("as written back")
