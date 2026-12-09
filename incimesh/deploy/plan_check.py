"""Stop a deploy that would delete or replace what holds data or an address (#161, #174).

Reads `terraform show -json <plan>` on stdin and exits 2, naming the resources, if the plan deletes
or replaces one of them: tables, buckets, the vector store, the user pool and its domain, the API
and the CloudFront distribution. Replacing deletes first or last, so either loses what it held or
changes an address. Exits 0 otherwise.

    terraform show -json plan | python -m incimesh.deploy.plan_check data
"""

import json
import sys
from collections.abc import Mapping, Sequence
from typing import Any

PROTECTED = frozenset(
    {
        "aws_dynamodb_table",
        "aws_s3_bucket",
        "aws_s3vectors_vector_bucket",
        "aws_s3vectors_index",
        "aws_cognito_user_pool",
        "aws_cognito_user_pool_domain",
        "aws_apigatewayv2_api",
        "aws_cloudfront_distribution",
    }
)
DESTRUCTIVE = 2


def destructive(plan: Mapping[str, Any]) -> list[str]:
    """The addresses of protected resources the plan deletes or replaces."""
    changes: Sequence[Mapping[str, Any]] = plan.get("resource_changes", [])
    return [
        f"{change['address']} ({' and '.join(change['change']['actions'])})"
        for change in changes
        if change.get("mode") == "managed"
        and change.get("type") in PROTECTED
        and "delete" in change["change"]["actions"]
    ]


def main(argv: Sequence[str]) -> int:
    stack = argv[0] if argv else "the stack"
    found = destructive(json.load(sys.stdin))
    if not found:
        print(f"{stack}: the plan deletes and replaces nothing that holds data or an address.")
        return 0
    print(f"{stack}: the plan deletes or replaces what holds data or an address:")
    for address in found:
        print(f"  {address}")
    print("Approve it in the staging-destructive environment, or run it with ALLOW_DESTRUCTIVE=1.")
    return DESTRUCTIVE


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
