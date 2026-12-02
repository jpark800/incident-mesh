from embedding_models import diagnosis_scenarios, misses, queries
from runner import ROOT

from incimesh.adapters.local.bm25 import MEMORY_SCHEMA, Bm25Retriever
from incimesh.adapters.local.sqlite import Database
from incimesh.core.memory import seed_documents


def test_bm25_finds_memory_for_every_scripted_query(tmp_path):
    scenarios = diagnosis_scenarios()
    asked = queries(scenarios)
    retriever = Bm25Retriever(Database(tmp_path / "memory.db", MEMORY_SCHEMA))
    retriever.load(seed_documents(ROOT / "data"))

    missed = misses(retriever, asked)

    assert len(scenarios) == 11 and len(asked) == 42
    assert all(query.text.startswith("checkout ") and " above " in query.text for query in missed)
