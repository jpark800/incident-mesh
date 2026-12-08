"""Langfuse's address must be on this machine unless allowed (#155). No test reaches a network."""

import pytest

from incimesh.app.langfuse_address import (
    CLOUD,
    RemoteLangfuseError,
    langfuse_address,
    require_local_langfuse,
)


def test_the_address_is_picked_as_the_sdk_picks_it():
    assert langfuse_address({}) == CLOUD
    assert langfuse_address({"LANGFUSE_HOST": "http://localhost:3100"}) == "http://localhost:3100"
    assert (
        langfuse_address({"LANGFUSE_BASE_URL": "", "LANGFUSE_HOST": "https://lf.example"})
        == "https://lf.example"
    )
    assert (
        langfuse_address({"LANGFUSE_BASE_URL": "http://127.0.0.1:3100", "LANGFUSE_HOST": "x"})
        == "http://127.0.0.1:3100"
    )


@pytest.mark.parametrize(
    "address", ["http://localhost:3100", "http://127.0.0.1:3100", "http://[::1]:3100"]
)
def test_a_local_address_is_allowed(address: str):
    assert require_local_langfuse({"LANGFUSE_BASE_URL": address}) == address


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"LANGFUSE_PUBLIC_KEY": "pk-lf-test"},
        {"LANGFUSE_BASE_URL": "https://us.cloud.langfuse.com"},
        {"LANGFUSE_HOST": "https://langfuse.example.com"},
        {"LANGFUSE_BASE_URL": "http://localhost.example.com:3100"},
        {"LANGFUSE_BASE_URL": "https://lf.example", "INCIMESH_LANGFUSE_ALLOW_REMOTE": "true"},
    ],
)
def test_any_other_address_is_refused(env: dict[str, str]):
    with pytest.raises(RemoteLangfuseError, match="isn't this machine"):
        require_local_langfuse(env)


def test_a_remote_address_is_allowed_only_when_asked_for():
    env = {"LANGFUSE_BASE_URL": "https://lf.example", "INCIMESH_LANGFUSE_ALLOW_REMOTE": "1"}

    assert require_local_langfuse(env) == "https://lf.example"


def test_the_process_environment_is_read_by_default(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("LANGFUSE_BASE_URL", "https://lf.example")
    monkeypatch.delenv("INCIMESH_LANGFUSE_ALLOW_REMOTE", raising=False)

    with pytest.raises(RemoteLangfuseError, match="https://lf.example"):
        require_local_langfuse()
