"""Embedding retrieval on S3 Vectors (#21), with a relevance model that drops unrelated results
(#105).

Each memory chunk is one vector, keyed by its ID. Its collection, service and alert types are
filterable metadata, so S3 Vectors applies the same filters as the local retrievers; the whole
document is non-filterable metadata, so a search needs no second read. As locally, the embedding
model ranks the documents that pass the filters, and the relevance model then drops those it
judges unrelated, keeping the ranking. The index uses the cosine distance.
"""

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Literal

from langchain_core.embeddings import Embeddings

from incimesh.adapters.local.bm25 import best_per_document, text
from incimesh.adapters.local.embeddings import Relevance
from incimesh.core.models import AlertType, MemoryDocument

if TYPE_CHECKING:
    from types_boto3_s3vectors.client import S3VectorsClient
    from types_boto3_s3vectors.type_defs import ListVectorsInputTypeDef, PutInputVectorTypeDef

DOCUMENT = "document"
"""The non-filterable metadata key that holds the document."""
SEED = "seed"
"""Marks the seed memory, so replacing it leaves written-back resolutions and fixtures (#195)."""
BATCH = 500
"""The most vectors one put or delete takes."""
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

    def replace_seed(self, documents: Sequence[MemoryDocument]) -> list[str]:
        """Writes the seed documents first and removes the old ones after, so a search meanwhile
        never finds the seed memory missing."""
        self.load(documents, seed=True)
        keep = {doc.id for doc in documents}
        removed = sorted(key for key in self.seed_keys() if key not in keep)
        for start in range(0, len(removed), BATCH):
            self.client.delete_vectors(
                vectorBucketName=self.bucket,
                indexName=self.index,
                keys=removed[start : start + BATCH],
            )
        return removed

    def seed_keys(self) -> list[str]:
        """The keys of every vector marked as seed memory, page by page."""
        keys: list[str] = []
        request: ListVectorsInputTypeDef = {
            "vectorBucketName": self.bucket,
            "indexName": self.index,
            "returnMetadata": True,
        }
        while True:
            page = self.client.list_vectors(**request)
            keys += [v["key"] for v in page["vectors"] if v.get("metadata", {}).get(SEED) is True]
            token = page.get("nextToken")
            if not token:
                return keys
            request["nextToken"] = token

    def load(self, documents: Sequence[MemoryDocument], seed: bool = False) -> None:
        """Add or replace the documents, in batches as S3 Vectors allows."""
        if not documents:
            return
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
                    **({SEED: True} if seed else {}),
                },
            }
            for doc, vector in zip(documents, vectors, strict=True)
        ]
        for start in range(0, len(entries), BATCH):
            self.client.put_vectors(
                vectorBucketName=self.bucket,
                indexName=self.index,
                vectors=entries[start : start + BATCH],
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
