from typing import Any

import pytest

from tests.contract.harness import IMPLEMENTATIONS


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    for port, factories in IMPLEMENTATIONS.items():
        if port in metafunc.fixturenames:
            ids = [factory.__name__ for factory in factories]
            metafunc.parametrize(port, factories, ids=ids, indirect=True)


def build(request: pytest.FixtureRequest) -> Any:
    return request.param(request.getfixturevalue("tmp_path"))


@pytest.fixture
def event_store(request: pytest.FixtureRequest) -> Any:
    return build(request)


@pytest.fixture
def settings_store(request: pytest.FixtureRequest) -> Any:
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
