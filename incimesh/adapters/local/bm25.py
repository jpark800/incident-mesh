"""BM25 retrieval over memory documents, the local default. It needs no model download."""

import math
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from typing import Literal

from incimesh.adapters.local.sqlite import Database
from incimesh.core.memory import document_id
from incimesh.core.models import AlertType, MemoryDocument

MEMORY_SCHEMA = "CREATE TABLE IF NOT EXISTS documents (id TEXT PRIMARY KEY, data TEXT NOT NULL);"
WORD = re.compile(r"[a-z0-9]+(?:[._-][a-z0-9]+)*")


def tokens(text: str) -> list[str]:
    """Words, plus the parts of compound ones: `error_rate` also gives `error` and `rate`."""
    found: list[str] = []
    for word in WORD.findall(text.lower()):
        parts = re.split(r"[._-]", word)
        found += [word, *parts] if len(parts) > 1 else [word]
    return found


def bm25(
    query: Sequence[str], corpus: Sequence[Sequence[str]], k1: float = 1.5, b: float = 0.75
) -> list[float]:
    """Okapi BM25 scores of each document for the query, with an IDF that is never negative."""
    if not corpus:
        return []
    average = sum(len(doc) for doc in corpus) / len(corpus)
    containing = Counter(term for doc in corpus for term in set(doc))
    scores: list[float] = []
    for doc in corpus:
        counts = Counter(doc)
        score = 0.0
        for term in set(query):
            n, tf = containing[term], counts[term]
            idf = math.log(1 + (len(corpus) - n + 0.5) / (n + 0.5))
            score += idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * len(doc) / average))
        scores.append(score)
    return scores


class StoredMemory:
    """Memory documents. Those added through the port are kept in SQLite, so written-back
    resolutions survive restarts; the seed memory is loaded from its files at startup instead."""

    def __init__(self, database: Database):
        self.db = database
        self.documents: dict[str, MemoryDocument] = {}
        self.seed: set[str] = set()
        with database.transaction() as db:
            rows = db.execute("SELECT data FROM documents").fetchall()
        self.load(MemoryDocument.model_validate_json(data, extra="ignore") for (data,) in rows)

    def load(self, documents: Iterable[MemoryDocument]) -> None:
        """Add documents for this process only, as the evals do."""
        self.documents.update((doc.id, doc) for doc in documents)

    def forget(self, doc_id: str) -> None:
        self.documents.pop(doc_id, None)

    def add(self, document: MemoryDocument) -> None:
        with self.db.transaction() as db:
            db.execute(
                "INSERT OR REPLACE INTO documents VALUES (?, ?)",
                (document.id, document.model_dump_json()),
            )
        self.load([document])
        self.seed.discard(document.id)

    def replace_seed(self, documents: Sequence[MemoryDocument]) -> list[str]:
        """The seed memory is kept for this process only, so each start reads it from its files."""
        keep = {doc.id for doc in documents}
        self.load(documents)
        removed = sorted(self.seed - keep)
        for doc_id in removed:
            self.forget(doc_id)
        self.seed = keep
        return removed

    def candidates(
        self, collection: str, service: str, alert_type: AlertType | None
    ) -> list[MemoryDocument]:
        return [
            doc
            for doc in self.documents.values()
            if doc.collection == collection
            and doc.service in (service, "*")
            and (alert_type is None or alert_type in doc.alert_types)
        ]


def best_per_document(
    scores: Sequence[float], candidates: Sequence[MemoryDocument], limit: int
) -> list[MemoryDocument]:
    """The best-scoring chunk of each document with a score above zero, best first."""
    best: dict[str, MemoryDocument] = {}
    for score, doc in sorted(zip(scores, candidates, strict=True), key=lambda p: -p[0]):
        if score > 0:
            best.setdefault(document_id(doc.id), doc)
    return list(best.values())[:limit]


def text(document: MemoryDocument) -> str:
    return f"{document.title}\n{document.text}"


class Bm25Retriever(StoredMemory):
    def search(
        self,
        collection: Literal["runbooks", "incidents"],
        query: str,
        service: str,
        alert_type: AlertType | None = None,
        limit: int = 5,
    ) -> list[MemoryDocument]:
        """The best chunk of each matching document, best first."""
        candidates = self.candidates(collection, service, alert_type)
        scores = bm25(tokens(query), [tokens(text(doc)) for doc in candidates])
        return best_per_document(scores, candidates, limit)
