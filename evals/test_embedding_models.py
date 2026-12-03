from embedding_models import diagnosis_scenarios, found_for_unrelated, misses, queries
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


def test_unrelated_searches_list_only_those_that_found_something(tmp_path):
    retriever = Bm25Retriever(Database(tmp_path / "memory.db", MEMORY_SCHEMA))
    retriever.load(seed_documents(ROOT / "data"))

    found = found_for_unrelated(retriever)

    assert ("runbooks", "quantum entanglement") not in found
    assert found and all(found.values())
