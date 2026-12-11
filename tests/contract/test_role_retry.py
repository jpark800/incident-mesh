"""The contract fixtures' retry while a service can't use a new IAM role yet."""

from typing import Any

import pytest
from botocore.exceptions import ClientError

from tests.contract import aws

NOT_YET = "The execution role you provide must allow AWS EventBridge Scheduler to assume the role."


def refused(code: str, message: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": message}}, "CreateSchedule")


class Calls:
    """A call that fails with each of `errors` in turn, then succeeds."""

    def __init__(self, *errors: ClientError) -> None:
        self.errors = list(errors)
        self.requests: list[dict[str, Any]] = []

    def __call__(self, **request: Any) -> str:
        self.requests.append(request)
        if self.errors:
            raise self.errors.pop(0)
        return "created"


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(aws.time, "sleep", lambda _: None)


def test_it_retries_until_the_role_works():
    call = Calls(refused("ValidationException", NOT_YET), refused("ValidationException", NOT_YET))
    again = aws.until_role_works(call, "ValidationException", "assume the role")

    assert again(Name="one") == "created"
    assert call.requests == [{"Name": "one"}] * 3


def test_other_errors_fail_at_once():
    call = Calls(refused("ValidationException", "The name is too long."))
    again = aws.until_role_works(call, "ValidationException", "assume the role")

    with pytest.raises(ClientError, match="too long"):
        again(Name="one")
    assert len(call.requests) == 1


def test_it_gives_up_after_the_deadline(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(aws, "ROLE_SPREAD_SECONDS", 0)
    call = Calls(refused("ValidationException", NOT_YET))
    again = aws.until_role_works(call, "ValidationException", "assume the role")

    with pytest.raises(ClientError, match="assume the role"):
        again(Name="one")
    assert len(call.requests) == 1
