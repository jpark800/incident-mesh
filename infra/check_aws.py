"""The deploy check: one scenario end to end on AWS, driven and checked through the HTTP API.

`make check-aws` runs it after `make up` and `make seed-memory`. It adds a check user to the user
pool, signs in with admin password sign-in (which needs AWS credentials, so no browser can use it)
and puts the user on the roster. Then it launches a scenario, whose alerts go to the intake
webhook, waits for the agent's proposal, approves it, and waits for the incident to close with the
action applied and written back to the source. At the end it restores the roster and deletes the
user. It runs the deployed model, so it calls OpenRouter and costs a few cents; like the evals, it
runs only when asked.

With `INCIMESH_CHECK_INCIDENT` set to an incident's ID, it carries on with that incident instead of
launching the scenario, for a check that stopped partway.
"""

import os
import secrets
import sys
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import boto3
import httpx

if TYPE_CHECKING:
    from types_boto3_cognito_idp.client import CognitoIdentityProviderClient

SCENARIO = "bad-deploy-checkout"
CHECKER = "Deploy check"


def wait_for(
    what: str, read: Callable[[], dict[str, Any]], done: Callable[[dict[str, Any]], bool]
) -> dict[str, Any]:
    started = time.monotonic()
    while time.monotonic() - started < 900:
        found = read()
        incident = found["incident"]
        print(f"  {incident['state']}, {incident['investigation_status']}", flush=True)
        if done(found):
            return found
        time.sleep(10)
    sys.exit(f"gave up waiting for {what}")


def main() -> None:
    api = os.environ["INCIMESH_API_URL"].rstrip("/")
    pool = os.environ["INCIMESH_USER_POOL_ID"]
    client_id = os.environ["INCIMESH_CLIENT_ID"]
    cognito: CognitoIdentityProviderClient = boto3.client("cognito-idp")
    email = f"deploy-check-{secrets.token_hex(4)}@example.com"
    password = secrets.token_urlsafe(24) + "aA1!"

    cognito.admin_create_user(
        UserPoolId=pool,
        Username=email,
        MessageAction="SUPPRESS",
        UserAttributes=[
            {"Name": "email", "Value": email},
            {"Name": "email_verified", "Value": "true"},
        ],
    )
    try:
        cognito.admin_set_user_password(
            UserPoolId=pool, Username=email, Password=password, Permanent=True
        )
        cognito.admin_add_user_to_group(UserPoolId=pool, Username=email, GroupName="admin")
        signed_in = cognito.admin_initiate_auth(
            UserPoolId=pool,
            ClientId=client_id,
            AuthFlow="ADMIN_USER_PASSWORD_AUTH",
            AuthParameters={"USERNAME": email, "PASSWORD": password},
        )
        token = signed_in.get("AuthenticationResult", {}).get("IdToken")
        if token is None:
            sys.exit(f"sign-in returned a challenge: {signed_in.get('ChallengeName')}")
        check(
            httpx.Client(base_url=api, headers={"Authorization": f"Bearer {token}"}, timeout=60),
            email,
        )
    finally:
        cognito.admin_delete_user(UserPoolId=pool, Username=email)


def check(api: httpx.Client, email: str) -> None:
    print(f"API: {api.base_url}")
    assert api.get("/api/incidents/none").status_code == 404
    assert httpx.post(f"{api.base_url}/api/scenarios/{SCENARIO}/launch").status_code == 401

    settings = api.get("/api/settings").raise_for_status().json()
    roster = [entry for entry in settings["roster"] if entry["name"] != CHECKER]
    api.put(
        "/api/settings", json={**settings, "roster": [*roster, {"name": CHECKER, "email": email}]}
    ).raise_for_status()
    try:
        incident_id = os.environ.get("INCIMESH_CHECK_INCIDENT")
        if incident_id is None:
            launched = api.post(f"/api/scenarios/{SCENARIO}/launch").raise_for_status().json()
            incident_id = launched["incident_id"]
            print(f"Launched {SCENARIO}: {incident_id}.")
        print(f"Waiting for the agent's proposal on {incident_id}.")

        def read() -> dict[str, Any]:
            return api.get(f"/api/incidents/{incident_id}").raise_for_status().json()

        found = wait_for(
            "the proposal",
            read,
            lambda found: (
                found["incident"]["investigation_status"] in ("awaiting_decision", "failed", "done")
            ),
        )
        proposed = found["incident"]["proposed_action"]
        if found["incident"]["investigation_status"] != "awaiting_decision" or proposed is None:
            sys.exit(f"the investigation ended without a proposal: {found['incident']}")
        print(f"Proposed: {proposed['name']} {proposed['params']}. Approving.")
        api.post(
            f"/api/incidents/{incident_id}/decisions", json={"decision": "approve"}
        ).raise_for_status()

        found = wait_for(
            "the incident to close",
            read,
            lambda found: (
                found["incident"]["state"] == "closed"
                and found["incident"]["investigation_status"] in ("done", "failed")
            ),
        )
        events = found["events"]
        types = [event["type"] for event in events]
        print("Events:", ", ".join(types))
        [result] = [event for event in events if event["type"] == "action_result"]
        approvals = [event for event in events if event["type"] == "approved"]
        assert approvals and approvals[0]["actor"]["id"] == CHECKER, approvals
        assert result["data"]["succeeded"], result
        assert "alert_action_result" in types, "no status was written back to the sources"
        assert found["incident"]["investigation_status"] == "done", found["incident"]
        print(f"Passed: {result['data']['detail']}")
    finally:
        api.put("/api/settings", json={**settings, "roster": roster}).raise_for_status()


if __name__ == "__main__":
    main()
