from collections.abc import Iterator
from typing import Any

import pytest
from moto import mock_aws

from tests.contract.aws import AWS_IMPLEMENTATIONS, REAL, delete_created
from tests.contract.harness import IMPLEMENTATIONS


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    for port, local in IMPLEMENTATIONS.items():
        factories = [*local, *AWS_IMPLEMENTATIONS.get(port, [])]
        if port in metafunc.fixturenames:
            ids = [factory.__name__ for factory in factories]
            metafunc.parametrize(port, factories, ids=ids, indirect=True)


@pytest.fixture(autouse=True)
def fake_aws(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Every contract test runs inside moto's fake AWS, unless the run is against AWS. moto invokes
    Lambda functions without running them."""
    if REAL:
        yield
        return
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    with mock_aws(config={"lambda": {"use_docker": False}}):
        yield


@pytest.fixture(scope="session", autouse=True)
def cleanup() -> Iterator[None]:
    yield from delete_created()


def build(request: pytest.FixtureRequest) -> Any:
    return request.param(request.getfixturevalue("tmp_path"))


@pytest.fixture
def event_store(request: pytest.FixtureRequest) -> Any:
    return build(request)


@pytest.fixture
def settings_store(request: pytest.FixtureRequest) -> Any:
    return build(request)


@pytest.fixture
def launch_quota(request: pytest.FixtureRequest) -> Any:
    return build(request)


@pytest.fixture
def dead_letters(request: pytest.FixtureRequest) -> Any:
    return build(request)


@pytest.fixture
def blob_store(request: pytest.FixtureRequest) -> Any:
    return build(request)


@pytest.fixture
def retriever(request: pytest.FixtureRequest) -> Any:
    return build(request)


@pytest.fixture
def scheduler(request: pytest.FixtureRequest) -> Any:
    return build(request)


@pytest.fixture
def notifier(request: pytest.FixtureRequest) -> Any:
    return build(request)


@pytest.fixture
def intake(request: pytest.FixtureRequest) -> Any:
    return build(request)


@pytest.fixture
def action_adapter(request: pytest.FixtureRequest) -> Any:
    return build(request)


@pytest.fixture
def checkpointer(request: pytest.FixtureRequest) -> Any:
    return build(request)


@pytest.fixture
def tool_servers(request: pytest.FixtureRequest) -> Any:
    return build(request)
