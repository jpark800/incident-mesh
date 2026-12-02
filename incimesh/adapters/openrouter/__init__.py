"""Hosted models through OpenRouter, for development and model comparisons (#20).

OpenRouter routes each request to one of the providers serving the model. Requiring every
request parameter keeps it off providers that would silently drop tools or the reasoning setting.
Pinning a provider keeps every call on the same weights; it also matters with reasoning on, since
OpenRouter keeps a conversation on the provider that served its first call, and that provider
must also take the diagnosis's JSON-schema output. Each response's cost is in its
`response_metadata["cost"]`.
"""

from langchain_core.language_models import BaseChatModel
from langchain_openrouter import ChatOpenRouter


def chat_model(
    model: str, reasoning_effort: str | None = None, provider: str | None = None
) -> BaseChatModel:
    """A model by its OpenRouter ID, such as `anthropic/claude-haiku-5.5-20261007`, served by
    `provider` only when one is named. The API key comes from `OPENROUTER_API_KEY`."""
    pinned = {} if provider is None else {"only": [provider], "allow_fallbacks": False}
    return ChatOpenRouter(
        model=model,
        reasoning=None if reasoning_effort is None else {"effort": reasoning_effort},
        openrouter_provider={"require_parameters": True, **pinned},
        app_title="IncidentMesh",
        max_retries=3,
    )
