"""Embedding retrieval on S3 Vectors (#21), with a relevance model that drops unrelated results
(#105).

Each memory chunk is one vector, keyed by its ID. Its collection, service and alert types are
filterable metadata, so S3 Vectors applies the same filters as the local retrievers; the whole
document is non-filterable metadata, so a search needs no second read. As locally, the embedding
model ranks the documents that pass the filters, and the relevance model then drops those it
judges unrelated, keeping the ranking. The index uses the cosine distance.
"""

from collections.abc import Callable
from typing import TYPE_CHECKING, Literal

from langchain_core.embeddings import Embeddings

from incimesh.adapters.local.bm25 import best_per_document, text
from incimesh.adapters.local.embeddings import Relevance
from incimesh.core.models import AlertType, MemoryDocument

if TYPE_CHECKING:
    from types_boto3_s3vectors.client import S3VectorsClient
    from types_boto3_s3vectors.type_defs import PutInputVectorTypeDef

DOCUMENT = "document"
"""The non-filterable metadata key that holds the document."""
CANDIDATES = 100
"""Chunks a search ranks: enough for the best chunk of every document in memory."""


class S3VectorsRetriever:
    def __init__(
        self,
        client: "S3VectorsClient",
        bucket: str,
        index: str,
        embeddings: Embeddings,
        relevance: Callable[[], Relevance],
    ):
        """`relevance` gives the relevance model when the first search needs it, so processes
        that only add documents, such as the Lambdas, never load it."""
        self.client = client
        self.bucket = bucket
        self.index = index
        self.embeddings = embeddings
        self.relevance = relevance

    def add(self, document: MemoryDocument) -> None:
        self.load([document])

    def load(self, documents: list[MemoryDocument]) -> None:
        """Add or replace the documents, in batches as S3 Vectors allows."""
        vectors = self.embeddings.embed_documents([text(doc) for doc in documents])
        entries: list[PutInputVectorTypeDef] = [
            {
                "key": doc.id,
                "data": {"float32": vector},
                "metadata": {
                    "collection": doc.collection,
                    "service": doc.service,
                    "alert_types": list(doc.alert_types),
                    DOCUMENT: doc.model_dump_json(),
                },
            }
            for doc, vector in zip(documents, vectors, strict=True)
        ]
        for start in range(0, len(entries), 500):
            self.client.put_vectors(
                vectorBucketName=self.bucket,
                indexName=self.index,
                vectors=entries[start : start + 500],
            )

    def search(
        self,
        collection: Literal["runbooks", "incidents"],
        query: str,
        service: str,
        alert_type: AlertType | None = None,
        limit: int = 5,
    ) -> list[MemoryDocument]:
        """The closest chunk of each relevant document, closest first."""
        filters: list[dict[str, object]] = [
            {"collection": {"$eq": collection}},
            {"service": {"$in": [service, "*"]}},
        ]
        if alert_type is not None:
            filters.append({"alert_types": {"$eq": alert_type}})
        found = self.client.query_vectors(
            vectorBucketName=self.bucket,
            indexName=self.index,
            topK=CANDIDATES,
            queryVector={"float32": self.embeddings.embed_query(query)},
            filter={"$and": filters},
            returnMetadata=True,
            returnDistance=True,
        )["vectors"]
        candidates = [
            MemoryDocument.model_validate_json(
                str(hit.get("metadata", {})[DOCUMENT]), extra="ignore"
            )
            for hit in found
        ]
        scores = [1 - hit.get("distance", 1.0) for hit in found]
        closest = best_per_document(scores, candidates, len(candidates))
        relevance = self.relevance().scores(query, [text(doc) for doc in closest])
        return [doc for doc, score in zip(closest, relevance, strict=True) if score > 0][:limit]
