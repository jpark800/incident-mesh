"""Embedding models through OpenRouter, such as Titan Text Embeddings V2 until the AWS account's
Bedrock quota for it is raised (#121)."""

from collections.abc import Sequence

from langchain_core.embeddings import Embeddings
from openrouter import OpenRouter


class OpenRouterEmbeddings(Embeddings):
    """A model by its OpenRouter ID, served by `provider` only, at a fixed number of dimensions."""

    def __init__(self, model: str, api_key: str, provider: str, dimensions: int = 1024):
        self.client = OpenRouter(api_key=api_key)
        self.model = model
        self.provider = provider
        self.dimensions = dimensions

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._embed(texts) if texts else []

    def embed_query(self, text: str) -> list[float]:
        return self._embed([text])[0]

    def _embed(self, texts: Sequence[str]) -> list[list[float]]:
        response = self.client.embeddings.generate(
            input=list(texts),
            model=self.model,
            dimensions=self.dimensions,
            provider={"only": [self.provider], "allow_fallbacks": False},
            encoding_format="float",
            x_open_router_title="IncidentMesh",
        )
        if isinstance(response, str):
            raise RuntimeError(f"unexpected embeddings response: {response[:200]}")
        vectors: list[list[float]] = []
        for item in sorted(response.data, key=lambda item: item.index or 0):
            if isinstance(item.embedding, str):
                raise RuntimeError("asked for floats, got base64")
            vectors.append(item.embedding)
        return vectors
