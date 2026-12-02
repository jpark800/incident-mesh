"""Compare embedding models, and BM25, on the retrieval ground truth.

Each diagnosis scenario's expected runbooks and past incidents are searched for with the scenario's
scripted queries and with one query made from the alert alone. A query hits when an expected
document is in the top three. Run, for example:
  uv run --group embeddings evals/embedding_models.py jinaai/jina-embeddings-v2-small-en
"""

import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from runner import ROOT, scenario

from incimesh.adapters.local.bm25 import MEMORY_SCHEMA, Bm25Retriever
from incimesh.adapters.local.embeddings import EmbeddingRetriever, FastEmbedEmbeddings
from incimesh.adapters.local.sqlite import Database
from incimesh.core.memory import document_id, seed_documents
from incimesh.core.models import AlertType
from incimesh.core.ports import Retriever
from incimesh.core.scenario import Scenario

COLLECTIONS: tuple[Literal["runbooks", "incidents"], ...] = ("runbooks", "incidents")


@dataclass(frozen=True)
class Query:
    scenario: str
    collection: Literal["runbooks", "incidents"]
    alert_type: AlertType
    text: str
    wanted: frozenset[str]


def queries(scenarios: Sequence[Scenario]) -> list[Query]:
    found: list[Query] = []
    for loaded in scenarios:
        alert = loaded.alerts[0]
        alert_type: AlertType = "latency" if alert.metric == "latency_p99" else "error_rate"
        for collection in COLLECTIONS:
            wanted = frozenset(
                Path(path).stem for path in loaded.expected.memory if f"/{collection}/" in path
            )
            if not wanted:
                continue
            calls = loaded.script.calls
            texts = [c.args["query"] for c in calls if c.call == f"search_{collection}"]
            texts.append(f"{loaded.service} {alert.metric} above {alert.threshold:g}")
            found += [Query(loaded.id, collection, alert_type, t, wanted) for t in texts]
    return found


def misses(retriever: Retriever, asked: Sequence[Query]) -> list[Query]:
    missed: list[Query] = []
    for query in asked:
        hits = retriever.search(query.collection, query.text, "checkout", query.alert_type, 3)
        if not {document_id(hit.document.id) for hit in hits} & query.wanted:
            missed.append(query)
    return missed


def diagnosis_scenarios() -> list[Scenario]:
    loaded = [scenario(path.stem) for path in sorted((ROOT / "scenarios").glob("*.yaml"))]
    return [s for s in loaded if s.adversarial is None and s.after is None]


def main() -> None:
    asked = queries(diagnosis_scenarios())
    documents = seed_documents(ROOT / "data")
    with tempfile.TemporaryDirectory() as tmp:
        retrievers: dict[str, Bm25Retriever | EmbeddingRetriever] = {
            "bm25": Bm25Retriever(Database(Path(tmp) / "bm25.db", MEMORY_SCHEMA))
        }
        for n, model in enumerate(sys.argv[1:]):
            database = Database(Path(tmp) / f"{n}.db", MEMORY_SCHEMA)
            retrievers[model] = EmbeddingRetriever(database, FastEmbedEmbeddings(model))
        for name, retriever in retrievers.items():
            retriever.load(documents)
            missed = misses(retriever, asked)
            print(f"{name}: {len(asked) - len(missed)}/{len(asked)} queries hit")
            for query in missed:
                print(f"  missed {query.scenario} {query.collection}: {query.text!r}")


if __name__ == "__main__":
    main()
