"""The deploy check: one scenario end to end on AWS, driven and checked through the HTTP API.

`make check-aws` runs it after `make up` and `make seed-memory`. It adds a check user to the user
pool, signs in with admin password sign-in (which needs AWS credentials, so no browser can use it)
and puts the user on the roster. Then it launches a scenario on the demo service, waits for the
incident its CloudWatch alarm opens, waits for the agent's proposal, approves it, and waits for the
incident to close with the action applied, recovery seen in CloudWatch, and status written back to
the sources. Last, it reads the incident's metric chart, which the API reads through the Gateway,
and checks on the legacy monitor's own page that closing the incident resolved its check.
At the end it restores the roster and deletes the user. It runs the deployed model, so it calls
OpenRouter and costs a few cents; like the evals, it runs only when asked.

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
LEGACY_MONITOR = "legacy-monitor"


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


def launch(api: httpx.Client) -> str:
    """Launch the scenario, and wait for the incident its alarm opens: on the demo service the
    launch runs in the background, so the API answers before the incident exists."""
    before = {incident["id"] for incident in api.get("/api/incidents").raise_for_status().json()}
    launched = api.post(f"/api/scenarios/{SCENARIO}/launch").raise_for_status().json()
    if launched["incident_id"] is not None:
        print(f"Launched {SCENARIO}: {launched['incident_id']}.")
        return launched["incident_id"]
    print(f"Launched {SCENARIO}. Waiting for its alarm to open an incident.")
    started = time.monotonic()
    while time.monotonic() - started < 300:
        incidents = api.get("/api/incidents").raise_for_status().json()
        new = [incident for incident in incidents if incident["id"] not in before]
        if new:
            sources = [alert["source"] for alert in new[0]["alerts"]]
            print(f"  {new[0]['id']} opened, from {', '.join(sources)}")
            return new[0]["id"]
        time.sleep(5)
    sys.exit("gave up waiting for the alarm's incident")


def legacy_results(found: dict[str, Any]) -> dict[str, str]:
    return {
        event["data"]["action"]: event["data"]["status"]
        for event in found["events"]
        if event["type"] == "alert_action_result" and event["data"]["source"] == LEGACY_MONITOR
    }


def check_legacy_monitor(read: Callable[[], dict[str, Any]]) -> None:
    """The legacy monitor's alert joined the incident from its own Lambda, with a link to its
    check's page, and closing the incident resolved the check there (#140). The resolve goes
    through the outbox after the incident closes, so its result can arrive a moment later."""
    found = wait_for("the legacy monitor's resolve", read, lambda f: "resolve" in legacy_results(f))
    [legacy] = [ref for ref in found["incident"]["alerts"] if ref["source"] == LEGACY_MONITOR]
    results = legacy_results(found)
    assert results.get("resolve") == "applied", results
    page = httpx.get(legacy["url"], timeout=30).raise_for_status().text
    assert 'class="OK"' in page or ">OK<" in page, page[:500]
    print(f"Legacy monitor: {legacy['source_alert_id']} resolved there, {sorted(results)} applied.")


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
        incident_id = os.environ.get("INCIMESH_CHECK_INCIDENT") or launch(api)
        # The Deploy workflow names this incident in its summary if the check fails (#160).
        print(f"Incident: {incident_id}", flush=True)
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
        # The API reads the chart through the Gateway, as the Lambdas' role: Policy must permit it.
        series = api.get(f"/api/incidents/{incident_id}/metrics").raise_for_status().json()
        assert series and series[0]["points"], series
        print(f"Metric chart: {len(series[0]['points'])} points of {series[0]['metric']}.")
        check_legacy_monitor(read)
        print(f"Passed: {result['data']['detail']}")
    finally:
        api.put("/api/settings", json={**settings, "roster": roster}).raise_for_status()


if __name__ == "__main__":
    main()
