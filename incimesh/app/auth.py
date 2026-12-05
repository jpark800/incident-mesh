"""Who is calling the API (#27, #119).

Locally auth is off, and requests name the roster member they act as. With `auth: oidc`, requests
carry an OIDC ID token as a bearer token. The check is generic: it reads the issuer's keys from
its discovery document and verifies the token's signature, issuer, audience and expiry, so moving
to another provider is a configuration change. The caller acts as the roster member with the
token's email, or as the email itself when nobody on the roster has it.
"""

from collections.abc import Sequence
from functools import cached_property
from typing import Any

import httpx
import jwt

from incimesh.core.models import Model, RosterEntry


class Caller(Model):
    actor: str
    """The roster member's name, or the email of someone not on the roster."""
    email: str
    groups: frozenset[str]


class OidcVerifier:
    def __init__(self, issuer: str, client_id: str, groups_claim: str):
        """`client_id` may list several clients, separated by commas: a token for any of them is
        accepted, as for the dashboard's and the deploy check's on AWS (#142)."""
        self.issuer = issuer.rstrip("/")
        self.client_ids = [found.strip() for found in client_id.split(",") if found.strip()]
        self.groups_claim = groups_claim

    @cached_property
    def keys(self) -> jwt.PyJWKClient:
        discovery = httpx.get(f"{self.issuer}/.well-known/openid-configuration", timeout=10)
        discovery.raise_for_status()
        return jwt.PyJWKClient(discovery.json()["jwks_uri"], cache_keys=True)

    def claims(self, token: str) -> dict[str, Any]:
        """The token's claims. Raises `jwt.PyJWTError` if it isn't a valid ID token for us."""
        key = self.keys.get_signing_key_from_jwt(token)
        return jwt.decode(
            token,
            key.key,
            algorithms=["RS256"],
            audience=self.client_ids,
            issuer=self.issuer,
            options={"require": ["exp", "iss", "aud", "email"]},
        )

    def caller(self, token: str, roster: Sequence[RosterEntry]) -> Caller:
        claims = self.claims(token)
        email = str(claims["email"])
        named = [entry.name for entry in roster if (entry.email or "").lower() == email.lower()]
        groups: list[str] = claims.get(self.groups_claim, [])
        return Caller(actor=named[0] if named else email, email=email, groups=frozenset(groups))
