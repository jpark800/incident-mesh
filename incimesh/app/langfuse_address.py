"""Traces and experiments go to the Langfuse on this machine, not to a cloud (#155).

Langfuse's SDK reads its address from `LANGFUSE_BASE_URL`, then the older `LANGFUSE_HOST`, and
without either uses Langfuse Cloud. So a leftover key with no address would send traces, with
their prompts and tool outputs, to the cloud. Tracing and `evals/compare.py` check the address
first and refuse one that isn't local, unless `INCIMESH_LANGFUSE_ALLOW_REMOTE=1`.
"""

import os
from collections.abc import Mapping
from urllib.parse import urlsplit

CLOUD = "https://cloud.langfuse.com"
"""Where the SDK goes when no address is set (langfuse 5.3.0, checked 2026-12-07)."""

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


class RemoteLangfuseError(RuntimeError):
    """Langfuse's address isn't on this machine, and nothing allows that."""


def langfuse_address(env: Mapping[str, str]) -> str:
    """The address the SDK will use, picked the way the SDK picks it."""
    return env.get("LANGFUSE_BASE_URL") or env.get("LANGFUSE_HOST") or CLOUD


def require_local_langfuse(env: Mapping[str, str] | None = None) -> str:
    """The SDK's address, if it is on this machine or a remote one is allowed."""
    env = os.environ if env is None else env
    address = langfuse_address(env)
    if (
        urlsplit(address).hostname in LOCAL_HOSTS
        or env.get("INCIMESH_LANGFUSE_ALLOW_REMOTE") == "1"
    ):
        return address
    raise RemoteLangfuseError(
        f"Langfuse is at {address}, which isn't this machine, so traces would leave it (#155). "
        "Set LANGFUSE_BASE_URL to the self-hosted Langfuse (`make langfuse-up`), "
        "or set INCIMESH_LANGFUSE_ALLOW_REMOTE=1 to send them there anyway."
    )
