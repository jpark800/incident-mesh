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

    ids = [hit.document.id for hit in hits]
    assert ids[0] == "rollback"
    assert set(ids) <= {"rollback", "flags", "process"}
    assert "process" in ids
    assert [hit.score for hit in hits] == sorted((hit.score for hit in hits), reverse=True)


def test_search_filters_by_alert_type_and_limit(retriever: Retriever):
    for n in range(4):
        retriever.add(document(f"errors-{n}", "checkout", f"errors runbook {n}"))
    retriever.add(document("latency", "checkout", "slow responses runbook"))

    hits = retriever.search(
        "runbooks", "runbook", service="checkout", alert_type="error_rate", limit=3
    )

    assert len(hits) == 3
    assert all(hit.document.id.startswith("errors-") for hit in hits)


def test_search_returns_only_the_requested_collection(retriever: Retriever):
    retriever.add(document("rollback", "checkout", "roll back a bad deploy"))

    assert retriever.search("incidents", "roll back", service="checkout") == []
