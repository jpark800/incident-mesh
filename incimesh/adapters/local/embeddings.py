"""Embedding retrieval over memory documents, with a local embedding model (#92) and a
cross-encoder that drops unrelated results (#105).

Any LangChain `Embeddings` works. `FastEmbedEmbeddings` and `FastEmbedRelevance` run fastembed
models on the CPU; fastembed is in the optional `embeddings` dependency group, so it is imported
only when one is built.
"""

import importlib
import math
from collections.abc import Iterable, Sequence
from typing import Literal, Protocol

from langchain_core.embeddings import Embeddings

from incimesh.adapters.local.bm25 import StoredMemory, best_per_document, text
from incimesh.adapters.local.sqlite import Database
from incimesh.core.models import AlertType, MemoryDocument


class FastEmbedEmbeddings(Embeddings):
    """Document vectors are kept, so runtimes that share one embed the seed memory once."""

    def __init__(self, model_name: str):
        self.model = importlib.import_module("fastembed").TextEmbedding(model_name)
        self.documents: dict[str, list[float]] = {}

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        new = [text for text in dict.fromkeys(texts) if text not in self.documents]
        if new:
            vectors = self.model.passage_embed(new)
            self.documents.update((t, v.tolist()) for t, v in zip(new, vectors, strict=True))
        return [self.documents[text] for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return next(iter(self.model.query_embed(text))).tolist()


class Relevance(Protocol):
    def scores(self, query: str, texts: list[str]) -> list[float]:
        """How relevant each text is to the query. Above 0 is relevant."""
        ...


class FastEmbedRelevance:
    """A fastembed cross-encoder, which reads the query and a text together. Its score is a logit,
    so 0 is even odds of relevance."""

    def __init__(self, model_name: str):
        module = importlib.import_module("fastembed.rerank.cross_encoder")
        self.model = module.TextCrossEncoder(model_name)

    def scores(self, query: str, texts: list[str]) -> list[float]:
        return list(self.model.rerank(query, texts))


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    norm = math.hypot(*a) * math.hypot(*b)
    return sum(x * y for x, y in zip(a, b, strict=True)) / norm if norm else 0.0


class EmbeddingRetriever(StoredMemory):
    """Documents are embedded once, when added. The embedding model ranks the documents that pass
    the filters, but with a real model nearly every document has some similarity to a query. So the
    relevance model then drops those it judges unrelated, keeping the ranking (#105)."""

    def __init__(self, database: Database, embeddings: Embeddings, relevance: Relevance):
        self.embeddings = embeddings
        self.relevance = relevance
        self.vectors: dict[str, list[float]] = {}
        super().__init__(database)

    def load(self, documents: Iterable[MemoryDocument]) -> None:
        documents = list(documents)
        vectors = self.embeddings.embed_documents([text(doc) for doc in documents])
        self.vectors.update(
            (doc.id, vector) for doc, vector in zip(documents, vectors, strict=True)
        )
        super().load(documents)

    def forget(self, doc_id: str) -> None:
        self.vectors.pop(doc_id, None)
        super().forget(doc_id)

    def search(
        self,
        collection: Literal["runbooks", "incidents"],
        query: str,
        service: str,
        alert_type: AlertType | None = None,
        limit: int = 5,
    ) -> list[MemoryDocument]:
        """The closest chunk of each relevant document, closest first."""
        candidates = self.candidates(collection, service, alert_type)
        vector = self.embeddings.embed_query(query)
        scores = [cosine(vector, self.vectors[doc.id]) for doc in candidates]
        closest = best_per_document(scores, candidates, len(candidates))
        relevance = self.relevance.scores(query, [text(doc) for doc in closest])
        return [doc for doc, score in zip(closest, relevance, strict=True) if score > 0][:limit]
