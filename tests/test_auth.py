"""The API with auth on, using OIDC ID tokens signed with a test key: no test calls a provider."""

import dataclasses
import time
from pathlib import Path
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from jwt.algorithms import RSAAlgorithm

from incimesh.app.auth import OidcVerifier
from incimesh.app.main import create_app
from incimesh.core.models import RosterEntry, Settings
from tests.helpers import events, fire, local_runtime

ISSUER = "https://issuer.example"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class Keys:
    def get_signing_key_from_jwt(self, token: str) -> Any:
        return jwt.PyJWK.from_dict(
            {**RSAAlgorithm.to_jwk(KEY.public_key(), as_dict=True), "alg": "RS256"}
        )


def token(email: str, groups: tuple[str, ...] = (), **claims: Any) -> dict[str, str]:
    signed = jwt.encode(
        {
            "iss": ISSUER,
            "aud": "client-1",
            "exp": int(time.time()) + 300,
            "email": email,
            "cognito:groups": list(groups),
            **claims,
        },
        KEY,
        algorithm="RS256",
    )
    return {"Authorization": f"Bearer {signed}"}


@pytest.fixture
def signed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, Any]:
    monkeypatch.setattr(OidcVerifier, "keys", property(lambda self: Keys()))
    runtime = local_runtime(tmp_path)
    runtime.settings.save(
        Settings(roster=(RosterEntry(name="Ana", email="Ana@Example.com"), RosterEntry(name="Ben")))
    )
    config = runtime.config.model_copy(
        update={"auth": "oidc", "oidc_issuer": ISSUER, "oidc_client_id": "client-1,client-2"}
    )
    runtime = dataclasses.replace(runtime, config=config)
    return TestClient(create_app(runtime, background=False)), runtime


def test_reading_incidents_needs_no_login(signed: tuple[TestClient, Any]):
    client, _ = signed
    assert client.get("/api/incidents").status_code == 200
    assert client.get("/api/scenarios").status_code == 200


def test_actions_settings_and_the_inbox_need_a_valid_token(signed: tuple[TestClient, Any]):
    client, runtime = signed
    incident = fire(runtime, "bad-deploy-checkout")
    decide = f"/api/incidents/{incident.id}/decisions"
    assert client.post(decide, json={"decision": "acknowledge"}).status_code == 401
    assert client.get("/api/settings").status_code == 401
    assert client.get("/api/inbox").status_code == 401
    assert client.post("/api/scenarios/bad-deploy-checkout/launch").status_code == 401
    expired = token("ana@example.com", exp=int(time.time()) - 10)
    assert client.post(decide, json={"decision": "acknowledge"}, headers=expired).status_code == 401
    other = token("ana@example.com", aud="someone-else")
    assert client.post(decide, json={"decision": "acknowledge"}, headers=other).status_code == 401


def test_a_token_for_any_listed_client_is_accepted(signed: tuple[TestClient, Any]):
    client, _ = signed
    assert client.get("/api/inbox", headers=token("ana@example.com", aud="client-2")).is_success
    assert (
        client.get("/api/inbox", headers=token("ana@example.com", aud="client-3")).status_code
        == 401
    )


def test_the_caller_acts_as_the_roster_member_with_their_email(signed: tuple[TestClient, Any]):
    client, runtime = signed
    incident = fire(runtime, "bad-deploy-checkout")
    response = client.post(
        f"/api/incidents/{incident.id}/decisions",
        json={"decision": "acknowledge", "actor": "Ben"},
        headers=token("ana@example.com"),
    )
    assert response.status_code == 200
    [acknowledged] = events(runtime, incident.id, "acknowledged")
    assert acknowledged.actor.id == "Ana"


def test_only_admins_change_settings(signed: tuple[TestClient, Any]):
    client, _ = signed
    body = {"roster": [{"name": "Ana", "email": "ana@example.com"}], "escalation_minutes": 5}
    assert client.get("/api/settings", headers=token("x@example.com")).status_code == 200
    demo = token("x@example.com", groups=("demo",))
    assert client.put("/api/settings", json=body, headers=demo).status_code == 403
    admin = token("x@example.com", groups=("admin",))
    assert client.put("/api/settings", json=body, headers=admin).status_code == 200


def test_with_auth_off_requests_name_their_actor(tmp_path: Path):
    runtime = local_runtime(tmp_path)
    client = TestClient(create_app(runtime, background=False))
    incident = fire(runtime, "bad-deploy-checkout")
    decide = f"/api/incidents/{incident.id}/decisions"
    assert client.post(decide, json={"decision": "acknowledge"}).status_code == 422
    assert client.post(decide, json={"decision": "acknowledge", "actor": "Ana"}).status_code == 200


def limited(signed: tuple[TestClient, Any], per_person: int | None, per_day: int | None):
    _, runtime = signed
    config = runtime.config.model_copy(
        update={"launches_per_person": per_person, "launches_per_day": per_day}
    )
    return TestClient(create_app(dataclasses.replace(runtime, config=config), background=False))


LAUNCH = "/api/scenarios/bad-deploy-checkout/launch"


def test_each_person_launches_up_to_the_daily_limit(signed: tuple[TestClient, Any]):
    client = limited(signed, 2, None)
    ana = token("ana@example.com")

    assert [client.post(LAUNCH, headers=ana).is_success for _ in range(2)] == [True, True]
    refused = client.post(LAUNCH, headers=token("ANA@example.com"))

    assert refused.status_code == 429
    assert refused.json()["detail"] == (
        "you have launched 2 scenarios today, the most one person can: try again after midnight UTC"
    )
    assert client.post(LAUNCH, headers=token("ben@example.com")).is_success
    admin = token("ana@example.com", groups=("admin",))
    assert client.post(LAUNCH, headers=admin).is_success


def test_everyone_shares_the_daily_total(signed: tuple[TestClient, Any]):
    client = limited(signed, None, 2)

    assert client.post(LAUNCH, headers=token("ana@example.com")).is_success
    assert client.post(LAUNCH, headers=token("ben@example.com")).is_success
    refused = client.post(LAUNCH, headers=token("cy@example.com", groups=("admin",)))

    assert refused.status_code == 429
    assert refused.json()["detail"] == (
        "the demo has run its 2 launches for today: try again after midnight UTC"
    )
