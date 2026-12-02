"""Embedding retrieval over memory documents, with a local embedding model (#92).

Any LangChain `Embeddings` works. `FastEmbedEmbeddings` runs a fastembed model on the CPU; it is
in the optional `embeddings` dependency group, so it is imported only when one is built.
"""

import importlib
import math
from collections.abc import Iterable, Sequence
from typing import Literal

from langchain_core.embeddings import Embeddings

from incimesh.adapters.local.bm25 import StoredMemory, best_per_document, text
from incimesh.adapters.local.sqlite import Database
from incimesh.core.models import AlertType, MemoryDocument, MemoryHit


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


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    norm = math.hypot(*a) * math.hypot(*b)
    return sum(x * y for x, y in zip(a, b, strict=True)) / norm if norm else 0.0


class EmbeddingRetriever(StoredMemory):
    """Documents are embedded once, when added. A search returns the `limit` closest documents
    that pass the filters, however weak the match; each hit's score is its cosine similarity."""

    def __init__(self, database: Database, embeddings: Embeddings):
        self.embeddings = embeddings
        self.vectors: dict[str, list[float]] = {}
        super().__init__(database)

    def load(self, documents: Iterable[MemoryDocument]) -> None:
        documents = list(documents)
        vectors = self.embeddings.embed_documents([text(doc) for doc in documents])
        self.vectors.update(
            (doc.id, vector) for doc, vector in zip(documents, vectors, strict=True)
        )
        super().load(documents)

    def search(
        self,
        collection: Literal["runbooks", "incidents"],
        query: str,
        service: str,
        alert_type: AlertType | None = None,
        limit: int = 5,
    ) -> list[MemoryHit]:
        """The closest chunk of each document, closest first."""
        candidates = self.candidates(collection, service, alert_type)
        vector = self.embeddings.embed_query(query)
        scores = [cosine(vector, self.vectors[doc.id]) for doc in candidates]
        return best_per_document(zip(scores, candidates, strict=True), limit)
