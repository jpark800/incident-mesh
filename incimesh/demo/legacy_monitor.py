"""The simulated legacy monitor on AWS (#140): a monitoring system outside IncidentMesh, on Lambda.

It stands in for an older in-house monitor, with its own alert format. It runs behind a Lambda
function URL and keeps its checks in a DynamoDB table of its own. Like `checkout`, it needs only
the boto3 the Lambda runtime has.

| Route | Who | What |
| :--- | :--- | :--- |
| `GET /` | Anyone | The status page: every check and its state |
| `GET /checks/<check ID>` | Anyone | One check, its notes and the actions applied to it |
| `POST /api/checks/<ID>/state` | API key | Set a check's state, for testing; sends the webhook |
| `POST /api/checks/<ID>/actions` | API key | Acknowledge, resolve, silence, unsilence or annotate |

Each action applies once per action ID, and never if its sequence isn't newer than the last one
applied to the check, as for every simulated source. After a resolve, the check is OK and the
monitor sends its webhook again, which IncidentMesh recognizes as an echo. The monitor doesn't check
approvals: IncidentMesh's adapter checks a silence's approval before it asks (#140).

The webhook goes to IncidentMesh's intake with the intake token, both from the environment. Its
link to the check's page uses the address the request came to, the function URL's own.
"""

import hmac
import html
import json
import os
import re
import time
import urllib.request
from datetime import UTC, datetime
from typing import Any

import boto3

CHECK_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
ACTIONS = {"acknowledge", "resolve", "silence", "unsilence", "annotate"}
CACHE_SECONDS = 300.0

cache: dict[str, tuple[float, str]] = {}


def secret(name: str) -> str:
    """The SSM SecureString's value, read again once it is `CACHE_SECONDS` old."""
    now = time.monotonic()
    if name not in cache or now - cache[name][0] > CACHE_SECONDS:
        value = boto3.client("ssm").get_parameter(Name=name, WithDecryption=True)
        cache[name] = (now, value["Parameter"].get("Value", ""))
    return cache[name][1]


def table() -> Any:
    return boto3.resource("dynamodb").Table(os.environ["TABLE"])


def now() -> str:
    return datetime.now(UTC).isoformat()


def notification(check_id: str, check: dict[str, Any], site: str) -> dict[str, Any]:
    """The monitor's own webhook format, the same as the local one's, plus the check's page on
    `site`, the monitor's own address."""
    verb = "failing" if check["state"] == "CRITICAL" else "passing"
    return {
        "check_id": check_id,
        "check": check["check"],
        "service": check["service"],
        "state": check["state"],
        "message": check.get("message") or f"{check['check']} is {verb}",
        "at": check["changed_at"],
        "url": f"{site}/checks/{check_id}",
    }


def send_webhook(payload: dict[str, Any]) -> None:
    request = urllib.request.Request(
        os.environ["WEBHOOK_URL"],
        data=json.dumps(payload).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {secret(os.environ['WEBHOOK_TOKEN_PARAMETER'])}",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=25) as response:  # noqa: S310 (an https URL)
        response.read()


def load(check_id: str) -> dict[str, Any] | None:
    return table().get_item(Key={"pk": f"check#{check_id}", "sk": "check"}).get("Item")


def set_state(check_id: str, body: dict[str, Any], site: str) -> dict[str, Any]:
    """Set the check's state and send the webhook. A check that starts failing again starts
    unacknowledged; its notes and the sequence of the last action stay."""
    if body.get("state") not in ("CRITICAL", "OK"):
        raise ValueError("state is CRITICAL or OK")
    names = {"#state": "state", "#check": "check"}
    values = {
        ":check": str(body["check"]),
        ":service": str(body["service"]),
        ":state": body["state"],
        ":message": str(body.get("message") or ""),
        ":at": str(body.get("at") or now()),
    }
    update = "SET #check = :check, service = :service, #state = :state, message = :message, "
    update += "changed_at = :at"
    if body["state"] == "CRITICAL":
        update += ", acknowledged = :no"
        values[":no"] = False
    found = table().update_item(
        Key={"pk": f"check#{check_id}", "sk": "check"},
        UpdateExpression=update,
        ExpressionAttributeNames=names,
        ExpressionAttributeValues=values,
        ReturnValues="ALL_NEW",
    )["Attributes"]
    payload = notification(check_id, found, site)
    send_webhook(payload)
    return payload


def effect(action: dict[str, Any]) -> tuple[str, dict[str, str], dict[str, Any]]:
    """The update an action makes to its check: the SET or REMOVE clauses, names and values."""
    match action["action"]:
        case "acknowledge":
            return "SET acknowledged = :yes", {}, {":yes": True}
        case "resolve":
            return (
                "SET #state = :ok, changed_at = :at",
                {"#state": "state"},
                {
                    ":ok": "OK",
                    ":at": now(),
                },
            )
        case "silence":
            return "SET silenced_until = :until", {}, {":until": action.get("silence_until")}
        case "unsilence":
            return "REMOVE silenced_until", {}, {}
        case _:
            note = str(action.get("note") or "")
            return (
                "SET notes = list_append(if_not_exists(notes, :none), :note)",
                {},
                {":none": [], ":note": [note]},
            )


def apply(check_id: str, action: dict[str, Any], site: str) -> dict[str, Any]:
    """Apply the action once, in order, and say how it went, as `{status, detail}`."""
    if action.get("action") not in ACTIONS:
        raise ValueError(f"the monitor can't {action.get('action')}")
    action_id, sequence = str(action["action_id"]), int(action["sequence"])
    db = table()
    pk = f"check#{check_id}"
    if db.get_item(Key={"pk": pk, "sk": f"action#{action_id}"}).get("Item"):
        return {"status": "applied", "detail": "already applied"}
    before = load(check_id) or {}
    clause, names, values = effect(action)
    set_last = "last_sequence = :sequence"
    update = f"{clause}, {set_last}" if clause.startswith("SET ") else f"SET {set_last} {clause}"
    client = db.meta.client
    try:
        client.transact_write_items(
            TransactItems=[
                {
                    "Put": {
                        "TableName": db.name,
                        "Item": {
                            "pk": pk,
                            "sk": f"action#{action_id}",
                            "action": action["action"],
                            "sequence": sequence,
                            "note": action.get("note"),
                            "applied_at": now(),
                            "order": time.time_ns(),
                        },
                        "ConditionExpression": "attribute_not_exists(pk)",
                    }
                },
                {
                    "Update": {
                        "TableName": db.name,
                        "Key": {"pk": pk, "sk": "check"},
                        "UpdateExpression": update,
                        "ConditionExpression": (
                            "attribute_not_exists(last_sequence) OR last_sequence < :sequence"
                        ),
                        **({"ExpressionAttributeNames": names} if names else {}),
                        "ExpressionAttributeValues": values | {":sequence": sequence},
                    }
                },
            ]
        )
    except client.exceptions.TransactionCanceledException as error:
        reasons = [reason.get("Code") for reason in error.response.get("CancellationReasons", [])]
        if reasons and reasons[0] == "ConditionalCheckFailed":
            return {"status": "applied", "detail": "already applied"}
        last = int((load(check_id) or {}).get("last_sequence", 0))
        return {"status": "skipped", "detail": f"sequence {sequence} is not newer than {last}"}
    if action["action"] == "resolve" and before.get("state") == "CRITICAL":
        after = load(check_id)
        if after is not None:
            send_webhook(notification(check_id, after, site))
    return {"status": "applied", "detail": None}


def checks() -> list[tuple[str, dict[str, Any]]]:
    found: list[dict[str, Any]] = []
    scan: dict[str, Any] = {
        "FilterExpression": "sk = :check",
        "ExpressionAttributeValues": {":check": "check"},
    }
    db = table()
    while True:
        page = db.scan(**scan)
        found += page.get("Items", [])
        if "LastEvaluatedKey" not in page:
            break
        scan["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    listed = [(str(item["pk"]).removeprefix("check#"), item) for item in found if "check" in item]
    return sorted(listed, key=lambda pair: str(pair[1].get("changed_at", "")), reverse=True)


def actions(check_id: str) -> list[dict[str, Any]]:
    found = table().query(
        KeyConditionExpression="pk = :pk AND begins_with(sk, :action)",
        ExpressionAttributeValues={":pk": f"check#{check_id}", ":action": "action#"},
    )["Items"]
    return sorted(found, key=lambda item: int(item["order"]))


STYLE = """
body { font: 14px/1.5 ui-monospace, Menlo, Consolas, monospace; margin: 2rem; color: #1b1b1b;
  background: #f4f1e8; }
h1 { font-size: 1.25rem; margin: 0 0 .25rem; } p.sub { margin: 0 0 1.5rem; color: #5b5b5b; }
table { border-collapse: collapse; width: 100%; max-width: 64rem; }
th, td { text-align: left; padding: .35rem .75rem .35rem 0; border-bottom: 1px solid #cfc8b8;
  vertical-align: top; }
.CRITICAL { color: #a3121f; font-weight: bold; } .OK { color: #1d6b2f; font-weight: bold; }
a { color: inherit; }
@media (prefers-color-scheme: dark) {
  body { color: #e6e1d6; background: #1c1b18; } p.sub { color: #a39d90; }
  th, td { border-color: #3d3a33; } .CRITICAL { color: #ff8a8a; } .OK { color: #8fd19e; }
}
"""


def page(title: str, body: str) -> dict[str, Any]:
    document = (
        f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{html.escape(title)}'
        f'</title><meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<style>{STYLE}</style></head><body><h1>{html.escape(title)}</h1>"
        '<p class="sub">Legacy Monitor, simulated for the IncidentMesh demo.</p>'
        f"{body}</body></html>"
    )
    return {
        "statusCode": 200,
        "headers": {
            "Content-Type": "text/html; charset=utf-8",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
        "body": document,
    }


def cell(value: Any) -> str:
    return f"<td>{html.escape('' if value is None else str(value))}</td>"


def status_page() -> dict[str, Any]:
    rows = "".join(
        f'<tr><td><a href="/checks/{html.escape(check_id)}">{html.escape(check_id)}</a></td>'
        f"{cell(item.get('service'))}"
        f'<td class="{html.escape(str(item["state"]))}">{html.escape(str(item["state"]))}</td>'
        f"{cell('yes' if item.get('acknowledged') else 'no')}{cell(item.get('silenced_until'))}"
        f"{cell(item.get('changed_at'))}</tr>"
        for check_id, item in checks()
    )
    head = "<tr><th>Check</th><th>Service</th><th>State</th><th>Acknowledged</th>"
    head += "<th>Silenced until</th><th>Changed</th></tr>"
    body = f"<table>{head}{rows}</table>" if rows else "<p>No checks have run yet.</p>"
    return page("Checks", body)


def check_page(check_id: str) -> dict[str, Any]:
    item = load(check_id)
    if item is None or "check" not in item:
        return {
            "statusCode": 404,
            "headers": {"Content-Type": "text/plain"},
            "body": "no such check",
        }
    details = "".join(
        f"<tr><th>{name}</th>{cell(value)}</tr>"
        for name, value in [
            ("Check", item.get("check")),
            ("Service", item.get("service")),
            ("State", item.get("state")),
            ("Message", item.get("message")),
            ("Acknowledged", "yes" if item.get("acknowledged") else "no"),
            ("Silenced until", item.get("silenced_until")),
            ("Changed", item.get("changed_at")),
        ]
    )
    notes = "".join(f"<li>{html.escape(str(note))}</li>" for note in item.get("notes", []))
    log = "".join(
        f"<tr>{cell(found.get('applied_at'))}{cell(found.get('action'))}"
        f"{cell(found.get('note'))}</tr>"
        for found in actions(check_id)
    )
    body = f"<table>{details}</table><h2>Notes</h2>"
    body += f"<ul>{notes}</ul>" if notes else "<p>None.</p>"
    body += "<h2>Actions</h2>"
    body += (
        f"<table><tr><th>Applied</th><th>Action</th><th>Note</th></tr>{log}</table>"
        if log
        else "<p>None.</p>"
    )
    body += '<p><a href="/">All checks</a></p>'
    return page(check_id, body)


def answer(status: int, body: dict[str, Any]) -> dict[str, Any]:
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body),
    }


def authorized(event: dict[str, Any]) -> bool:
    headers: dict[str, str] = event.get("headers") or {}
    given = headers.get("authorization", "")
    expected = f"Bearer {secret(os.environ['KEY_PARAMETER'])}"
    return hmac.compare_digest(given.encode(), expected.encode())


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    method = event["requestContext"]["http"]["method"]
    site = f"https://{event['requestContext']['domainName']}"  # the function URL's own address
    parts = [part for part in event.get("rawPath", "/").split("/") if part]
    if method == "GET" and not parts:
        return status_page()
    if method == "GET" and len(parts) == 2 and parts[0] == "checks" and CHECK_ID.match(parts[1]):
        return check_page(parts[1])
    api = len(parts) == 4 and parts[:2] == ["api", "checks"] and CHECK_ID.match(parts[2])
    if method != "POST" or not api or parts[3] not in ("state", "actions"):
        return answer(404, {"error": "not found"})
    if not authorized(event):
        return answer(401, {"error": "a valid API key is required"})
    try:
        body = json.loads(event.get("body") or "{}")
        if parts[3] == "state":
            return answer(200, set_state(parts[2], body, site))
        return answer(200, apply(parts[2], body, site))
    except (ValueError, KeyError, TypeError) as error:
        return answer(400, {"error": str(error)})
