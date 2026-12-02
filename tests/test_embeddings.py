from pathlib import Path
from types import SimpleNamespace

import pytest

from incimesh.adapters.local import embeddings
from incimesh.adapters.local.embeddings import EmbeddingRetriever, cosine
from incimesh.app.composition import embedding_model, memory
from incimesh.app.config import Config
from tests.contract.harness import WordEmbeddings, embedding_retriever
from tests.contract.test_retriever import document


def test_added_documents_are_embedded_again_after_a_restart(tmp_path: Path):
    embedding_retriever(tmp_path).add(document("rollback", "checkout", "roll back a bad deploy"))

    reopened = embedding_retriever(tmp_path)

    hits = reopened.search("runbooks", "roll back the deploy", service="checkout")
    assert [hit.document.id for hit in hits] == ["rollback"]


def test_cosine():
    assert cosine([1.0, 0.0], [2.0, 0.0]) == pytest.approx(1.0)
    assert cosine([1.0, 0.0], [0.0, 3.0]) == 0.0
    assert cosine([0.0, 0.0], [1.0, 1.0]) == 0.0


def test_configuration_selects_the_embedding_retriever(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    names: list[str] = []

    def stub(model_name: str) -> WordEmbeddings:
        names.append(model_name)
        return WordEmbeddings()

    monkeypatch.setattr("incimesh.app.composition.FastEmbedEmbeddings", stub)
    embedding_model.cache_clear()

    first = memory(Config(data_dir=tmp_path / "a", retriever="embeddings"))
    second = memory(Config(data_dir=tmp_path / "b", retriever="embeddings"))
    embedding_model.cache_clear()

    assert isinstance(first, EmbeddingRetriever) and isinstance(second, EmbeddingRetriever)
    assert first.embeddings is second.embeddings
    assert names == [Config().embedding_model]


def test_fastembed_runs_the_named_model(monkeypatch: pytest.MonkeyPatch):
    class Vector(list[float]):
        def tolist(self) -> list[float]:
            return list(self)

    class TextEmbedding:
        def __init__(self, model_name: str):
            self.model_name = model_name

        def passage_embed(self, texts: list[str]):
            self.embedded = [*getattr(self, "embedded", []), *texts]
            return (Vector([float(len(text)), 1.0]) for text in texts)

        def query_embed(self, text: str):
            return iter([Vector([float(len(text)), 0.0])])

    module = SimpleNamespace(TextEmbedding=TextEmbedding)
    monkeypatch.setattr(embeddings.importlib, "import_module", lambda name: module)

    model = embeddings.FastEmbedEmbeddings("some/model")

    assert model.model.model_name == "some/model"
    assert model.embed_documents(["ab", "abc"]) == [[2.0, 1.0], [3.0, 1.0]]
    assert model.embed_documents(["abc", "abcde"]) == [[3.0, 1.0], [5.0, 1.0]]
    assert model.model.embedded == ["ab", "abc", "abcde"]
    assert model.embed_query("abcd") == [4.0, 0.0]
