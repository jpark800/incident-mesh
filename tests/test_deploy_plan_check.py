import io
import json
from typing import Any

import pytest

from incimesh.deploy.plan_check import DESTRUCTIVE, destructive, main


def change(address: str, kind: str, *actions: str, mode: str = "managed") -> dict[str, Any]:
    return {"address": address, "type": kind, "mode": mode, "change": {"actions": list(actions)}}


PLAN = {
    "resource_changes": [
        change("aws_dynamodb_table.events", "aws_dynamodb_table", "update"),
        change('aws_lambda_function.all["api"]', "aws_lambda_function", "delete", "create"),
        change("aws_sqs_queue.jobs", "aws_sqs_queue", "delete"),
        change("data.aws_s3_bucket.x", "aws_s3_bucket", "read", mode="data"),
    ]
}


def test_updates_and_unprotected_deletions_pass():
    assert destructive(PLAN) == []


@pytest.mark.parametrize(
    ("actions", "shown"),
    [(("delete",), "delete"), (("delete", "create"), "delete and create")],
)
def test_deleting_or_replacing_data_or_an_address_is_named(actions: tuple[str, ...], shown: str):
    plan = {
        "resource_changes": [change("aws_dynamodb_table.events", "aws_dynamodb_table", *actions)]
    }

    assert destructive(plan) == [f"aws_dynamodb_table.events ({shown})"]


def test_main_exits_with_its_code_when_the_plan_is_destructive(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    plan = {
        "resource_changes": [
            change("aws_cloudfront_distribution.dashboard", "aws_cloudfront_distribution", "delete")
        ]
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(plan)))

    assert main(["edge"]) == DESTRUCTIVE
    assert "aws_cloudfront_distribution.dashboard (delete)" in capsys.readouterr().out


def test_main_passes_a_plan_with_no_changes(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"format_version": "1.2"})))

    assert main(["data"]) == 0
