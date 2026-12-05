"""DynamoDB cancels concurrent transactions on the same item with TransactionConflict, which moto
doesn't do; the contract suite only meets it against AWS. Here a stand-in client raises it."""

from datetime import date
from typing import Any, cast

import pytest
from botocore.exceptions import ClientError

from incimesh.adapters.aws import dynamodb
from incimesh.adapters.aws.dynamodb import CONFLICT_ATTEMPTS, DynamoLaunchQuota, Table

DAY = date(2026, 12, 4)


class Conflicting:
    """Cancels the first `conflicts` transactions as if another one had won."""

    def __init__(self, conflicts: int):
        self.conflicts = conflicts
        self.calls = 0

    def transact_write_items(self, **_: Any) -> dict[str, Any]:
        self.calls += 1
        if self.calls <= self.conflicts:
            reasons = [{"Code": "None"}, {"Code": "TransactionConflict"}]
            raise ClientError(
                cast(
                    Any,
                    {
                        "Error": {"Code": "TransactionCanceledException"},
                        "CancellationReasons": reasons,
                    },
                ),
                "TransactWriteItems",
            )
        return {}


def quota(client: Conflicting) -> DynamoLaunchQuota:
    return DynamoLaunchQuota(Table(cast(Any, client), "incimesh"))


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dynamodb.time, "sleep", lambda _: None)


def test_a_launch_that_loses_a_conflict_is_counted_on_a_later_try():
    client = Conflicting(conflicts=2)

    assert quota(client).take("ana", DAY, 1, 5) is None
    assert client.calls == 3


def test_a_launch_that_keeps_losing_fails_instead_of_waiting_forever():
    client = Conflicting(conflicts=CONFLICT_ATTEMPTS)

    with pytest.raises(ClientError):
        quota(client).take("ana", DAY, 1, 5)
    assert client.calls == CONFLICT_ATTEMPTS
