"""Check a live OIDC realm against the control plane's token contract.

``deploy/intranet/idp-realm.sh`` sets the realm up. That is not the same as knowing
the realm is still set up: an admin console click, a restored backup or a half-applied
change can relax any of these settings, and the script would keep exiting 0 because
the objects it creates all exist. So the script ends by dumping the live
configuration and handing it to this checker, which fails closed.

Every rule here exists because ``inv.identity.AccessTokens.verify`` refuses a token
without it, or because a browser client without it is exploitable:

* ``accessTokenLifespan`` at most 3600s -- ``verify`` rejects a longer window -- and
  exactly the pinned value, so a silent widening is drift rather than taste;
* the API client can not log anyone in: no standard flow, no direct grant, no
  implicit flow, no service account. It exists to name an audience;
* the portal client is public, so PKCE ``S256`` is mandatory and a direct grant is
  not available -- a password grant from a public client is a credential funnel;
* the RFC 9068 token type, or the header says ``typ: JWT`` and ``verify`` refuses it;
* the ``roles`` scope is absent, or its audience-resolve mapper turns ``aud`` into a
  list and ``verify`` uses ``strict_aud``, which forbids lists;
* an audience mapper naming the API client, and a ``client_id`` claim, which Keycloak
  does not emit on its own -- it emits ``azp``;
* ``auth_time`` from the server-side ``AUTH_TIME`` user-session note and the built-in
  AMR mapper, both access-token only. The client-local auth-time mapper intentionally
  pins the same value Keycloak 26's realm-wide ``basic`` scope may also emit;
* RFC 8176 execution references ``pwd`` and ``otp`` with a 300-second max age, so
  the AMR claim describes completed authenticators rather than a caller assertion;
* the ``inv.api`` scope, assigned AND with ``include.in.token.scope`` true. The
  assignment alone puts nothing in the token: with the attribute false the scope is
  listed on the client, the token has no ``inv.api``, the product answers 401, and a
  configurator that only checks the assignment reports success;
* both clients ``enabled``. A disabled client cannot issue or be an audience, and
  nothing else in this list notices;
* ``sslRequired`` not ``none``, so the realm does not stop requiring https on its
  own once the certificate is in place;
* every redirect URI and web origin is https, or loopback. Loopback never crosses the
  network, which is why native-app flows are allowed to use it; a plaintext origin on
  a real hostname is a credential path over the LAN.

With ``--observer-client`` the one confidential node-observer client is judged too
(``inv.identity.AccessTokens.verify_service``): confidential, service account only, no
login flow, no refresh token, RFC 9068 tokens with the API audience, a hard-coded
``client_id``, its own role as ``inv_service_roles``, the ``inv.api`` scope and not
``roles``, no person-login mappers, and a service account that holds exactly that role
and no realm role beyond Keycloak's defaults.

Input: one JSON object, ``--config FILE`` or stdin, of the shape
``deploy/intranet/idp-realm.sh`` assembles. Exit 0 when the realm matches, 1 on drift
(every failing rule is listed), 2 when the input itself is unusable.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
from pathlib import Path
import sys
from typing import Any
from urllib.parse import urlsplit

MAX_TOKEN_LIFESPAN = 3600  # inv.identity.verify: 0 < exp - iat <= 3600
PINNED_TOKEN_LIFESPAN = 300
RFC9068_ATTRIBUTE = "access.token.header.type.rfc9068"
PKCE_ATTRIBUTE = "pkce.code.challenge.method"
SCOPE_IN_TOKEN_ATTRIBUTE = "include.in.token.scope"
ALLOWED_SSL_REQUIRED = ("external", "all")
FORBIDDEN_SCOPES = ("roles",)  # its audience-resolve mapper makes aud a list
FRESH_AUTH_REFERENCE_MAX_AGE = "300"
LOGIN_FLAGS = (
    "standardFlowEnabled",
    "directAccessGrantsEnabled",
    "implicitFlowEnabled",
    "serviceAccountsEnabled",
)


class ConfigUnusable(ValueError):
    """The snapshot cannot be judged, which is not the same as the realm being wrong."""


def _loopback(host: str) -> bool:
    if host in {"localhost", "localhost.localdomain"}:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def insecure_url(value: str) -> bool:
    """True when this redirect or origin would carry a code over plaintext."""
    parts = urlsplit(value)
    if parts.scheme == "https":
        return False
    host = (parts.hostname or "").lower()
    return not (parts.scheme == "http" and _loopback(host))


def _client(config: Any, name: str) -> dict[str, Any]:
    clients = config.get("clients")
    if not isinstance(clients, dict):
        raise ConfigUnusable("config.clients must be an object")
    client = clients.get(name)
    if not isinstance(client, dict):
        raise ConfigUnusable(f"config.clients[{name}] is missing")
    return client


def _mappers(client: dict[str, Any]) -> dict[str, dict[str, Any]]:
    mappers = client.get("protocolMappers") or []
    if not isinstance(mappers, list):
        raise ConfigUnusable("protocolMappers must be a list")
    return {
        entry.get("name"): entry
        for entry in mappers
        if isinstance(entry, dict) and isinstance(entry.get("name"), str)
    }


SERVICE_ROLE_CLAIM = "inv_service_roles"  # inv.identity.SERVICE_ROLE_CLAIM
PERSON_LOGIN_MAPPERS = ("oidc-amr-mapper", "oidc-usersessionmodel-note-mapper")


def observer_drift(
    config: Any, *, realm: str, api_client: str, scope: str, observer_client: str, role: str
) -> list[str]:
    """The node observer client, judged on its own; the other clients are judged elsewhere."""
    if observer_client in (api_client,):
        raise ConfigUnusable("the observer client must be its own client")
    client = _client(config, observer_client)
    name = observer_client
    findings: list[str] = []
    if client.get("enabled") is not True:
        findings.append(f"{name} is disabled")
    if client.get("publicClient") is not False or client.get("bearerOnly") is True:
        findings.append(f"{name} is not a confidential client")
    if client.get("clientAuthenticatorType") != "client-secret":
        findings.append(f"{name} does not authenticate with its client secret")
    if client.get("serviceAccountsEnabled") is not True:
        findings.append(f"{name} has no service account")
    for flag in ("standardFlowEnabled", "directAccessGrantsEnabled", "implicitFlowEnabled"):
        if client.get(flag) is not False:
            findings.append(f"{name} has {flag} enabled; nobody may log in through it")
    for field in ("redirectUris", "webOrigins"):
        if client.get(field):
            findings.append(f"{name} has {field}; it has no browser use")
    attributes = client.get("attributes")
    if not isinstance(attributes, dict):
        findings.append(f"{name} has no attributes")
        attributes = {}
    if str(attributes.get(RFC9068_ATTRIBUTE)).lower() != "true":
        findings.append(f"{name} does not emit RFC 9068 access tokens (typ=at+jwt)")
    if str(attributes.get("client_credentials.use_refresh_token")).lower() == "true":
        findings.append(f"{name} issues refresh tokens for client credentials")
    # The API refuses an observer token living longer than 300 s (offline verification: this
    # bounds how long a revoked token stays usable). Pin the client override to that value.
    if attributes.get("access.token.lifespan") != str(PINNED_TOKEN_LIFESPAN):
        findings.append(f"{name} access token lifespan is not pinned to {PINNED_TOKEN_LIFESPAN}s")
    scopes = client.get("defaultClientScopes")
    if not isinstance(scopes, list):
        findings.append(f"{name} has no defaultClientScopes")
        scopes = []
    if scope not in scopes:
        findings.append(f"{name} is missing the {scope} default scope")
    for forbidden in FORBIDDEN_SCOPES:
        if forbidden in scopes:
            findings.append(f"{name} still has the {forbidden} scope, which makes aud a list")

    mappers = list(_mappers(client).values())
    if not any(
        entry.get("protocolMapper") == "oidc-audience-mapper"
        and (entry.get("config") or {}).get("included.client.audience") == api_client
        and str((entry.get("config") or {}).get("access.token.claim")).lower() == "true"
        for entry in mappers
    ):
        findings.append(f"{name} has no access-token audience mapper naming {api_client}")
    client_ids = [
        entry for entry in mappers if (entry.get("config") or {}).get("claim.name") == "client_id"
    ]
    if len(client_ids) != 1 or (client_ids[0].get("config") or {}).get("claim.value") != name:
        findings.append(f"{name} does not emit exactly client_id={name}")
    roles = [
        entry
        for entry in mappers
        if (entry.get("config") or {}).get("claim.name") == SERVICE_ROLE_CLAIM
    ]
    role_config = (roles[0].get("config") or {}) if len(roles) == 1 else {}
    if (
        len(roles) != 1
        or roles[0].get("protocolMapper") != "oidc-usermodel-client-role-mapper"
        or role_config.get("usermodel.clientRoleMapping.clientId") != name
        or str(role_config.get("multivalued")).lower() != "true"
        or str(role_config.get("access.token.claim")).lower() != "true"
    ):
        findings.append(f"{name} does not emit its own client role as {SERVICE_ROLE_CLAIM}")
    if any(entry.get("protocolMapper") in PERSON_LOGIN_MAPPERS for entry in mappers):
        findings.append(f"{name} carries a person-login mapper (auth_time or AMR)")

    assigned = client.get("serviceAccountClientRoles")
    if not isinstance(assigned, list):
        raise ConfigUnusable(f"config.clients[{name}].serviceAccountClientRoles is missing")
    if assigned != [role]:
        findings.append(f"{name} service account roles are {assigned}, not exactly [{role}]")
    realm_roles = client.get("serviceAccountRealmRoles")
    if not isinstance(realm_roles, list):
        raise ConfigUnusable(f"config.clients[{name}].serviceAccountRealmRoles is missing")
    allowed = {f"default-roles-{realm}", "offline_access", "uma_authorization"}
    extra = sorted(set(realm_roles) - allowed)
    if extra:
        findings.append(f"{name} service account holds realm roles beyond the defaults: {extra}")
    return findings


def drift(
    config: Any,
    *,
    realm: str,
    api_client: str,
    portal_client: str,
    scope: str,
    observer_client: str | None = None,
    observer_role: str = "inv-node-observer",
) -> list[str]:
    """Every way this realm departs from the contract, in one list."""
    if not isinstance(config, dict):
        raise ConfigUnusable("config must be an object")
    realm_config = config.get("realm")
    if not isinstance(realm_config, dict):
        raise ConfigUnusable("config.realm must be an object")

    findings: list[str] = []

    if realm_config.get("realm") != realm:
        findings.append(f"realm name is not {realm}")
    if realm_config.get("enabled") is not True:
        findings.append("realm is not enabled")
    lifespan = realm_config.get("accessTokenLifespan")
    if not isinstance(lifespan, int) or isinstance(lifespan, bool):
        findings.append("accessTokenLifespan is not an integer")
    elif lifespan > MAX_TOKEN_LIFESPAN:
        findings.append(f"accessTokenLifespan {lifespan}s exceeds the verifier's {MAX_TOKEN_LIFESPAN}s")
    elif lifespan != PINNED_TOKEN_LIFESPAN:
        findings.append(f"accessTokenLifespan drifted to {lifespan}s from {PINNED_TOKEN_LIFESPAN}s")
    ssl_required = realm_config.get("sslRequired")
    if ssl_required not in ALLOWED_SSL_REQUIRED:
        findings.append(f"sslRequired is {ssl_required!r}, not one of {ALLOWED_SSL_REQUIRED}")

    api = _client(config, api_client)
    if api.get("enabled") is not True:
        findings.append(f"{api_client} is disabled; it cannot be an audience")
    if api.get("publicClient") is not False:
        findings.append(f"{api_client} is a public client")
    for flag in LOGIN_FLAGS:
        if api.get(flag) is not False:
            findings.append(f"{api_client} has {flag} enabled; it must not log anyone in")

    portal = _client(config, portal_client)
    if portal.get("enabled") is not True:
        findings.append(f"{portal_client} is disabled; nobody can log in")
    if portal.get("publicClient") is not True:
        findings.append(f"{portal_client} is not a public client")
    if portal.get("standardFlowEnabled") is not True:
        findings.append(f"{portal_client} has the authorization code flow disabled")
    for flag in ("directAccessGrantsEnabled", "implicitFlowEnabled", "serviceAccountsEnabled"):
        if portal.get(flag) is not False:
            findings.append(f"{portal_client} has {flag} enabled")

    attributes = portal.get("attributes")
    if not isinstance(attributes, dict):
        findings.append(f"{portal_client} has no attributes")
        attributes = {}
    if attributes.get(PKCE_ATTRIBUTE) != "S256":
        findings.append(f"{portal_client} does not require PKCE S256")
    if str(attributes.get(RFC9068_ATTRIBUTE)).lower() != "true":
        findings.append(f"{portal_client} does not emit RFC 9068 access tokens (typ=at+jwt)")

    scopes = portal.get("defaultClientScopes")
    if not isinstance(scopes, list):
        findings.append(f"{portal_client} has no defaultClientScopes")
        scopes = []
    if scope not in scopes:
        findings.append(f"{portal_client} is missing the {scope} default scope")
    for forbidden in FORBIDDEN_SCOPES:
        if forbidden in scopes:
            findings.append(
                f"{portal_client} still has the {forbidden} scope, which makes aud a list"
            )

    # The scope's own representation, not just its name on the client. Assignment
    # without include.in.token.scope is the failure that looks like success.
    scope_representations = config.get("clientScopes")
    if not isinstance(scope_representations, dict) or scope not in scope_representations:
        raise ConfigUnusable(f"config.clientScopes[{scope}] is missing")
    representation = scope_representations[scope]
    if not isinstance(representation, dict):
        raise ConfigUnusable(f"config.clientScopes[{scope}] must be an object")
    scope_attributes = representation.get("attributes")
    if not isinstance(scope_attributes, dict):
        findings.append(f"the {scope} scope has no attributes")
        scope_attributes = {}
    if str(scope_attributes.get(SCOPE_IN_TOKEN_ATTRIBUTE)).lower() != "true":
        findings.append(
            f"the {scope} scope is assigned but {SCOPE_IN_TOKEN_ATTRIBUTE} is not true, "
            "so the token carries no scope and the verifier answers 401"
        )
    if representation.get("protocol") not in (None, "openid-connect"):
        findings.append(f"the {scope} scope is not an openid-connect scope")

    mappers = _mappers(portal)
    audience = next(
        (
            entry
            for entry in mappers.values()
            if entry.get("protocolMapper") == "oidc-audience-mapper"
            and (entry.get("config") or {}).get("included.client.audience") == api_client
        ),
        None,
    )
    if audience is None:
        findings.append(f"{portal_client} has no audience mapper naming {api_client}")
    elif str((audience.get("config") or {}).get("access.token.claim")).lower() != "true":
        findings.append("the audience mapper does not write to the access token")

    client_id = next(
        (
            entry
            for entry in mappers.values()
            if (entry.get("config") or {}).get("claim.name") == "client_id"
        ),
        None,
    )
    if client_id is None:
        findings.append("no mapper emits the required client_id claim")
    else:
        mapper_config = client_id.get("config") or {}
        if mapper_config.get("claim.value") != portal_client:
            findings.append(f"the client_id claim is not {portal_client}")
        if str(mapper_config.get("access.token.claim")).lower() != "true":
            findings.append("the client_id mapper does not write to the access token")

    auth_time = mappers.get("fresh-auth-time")
    if auth_time is None or auth_time.get("protocolMapper") != "oidc-usersessionmodel-note-mapper":
        findings.append("no fresh-auth-time user-session-note mapper is configured")
    else:
        mapper_config = auth_time.get("config") or {}
        expected = {
            "user.session.note": "AUTH_TIME",
            "claim.name": "auth_time",
            "jsonType.label": "long",
            "access.token.claim": "true",
            "id.token.claim": "false",
            "userinfo.token.claim": "false",
        }
        if any(str(mapper_config.get(key)).lower() != value.lower() for key, value in expected.items()):
            findings.append("the fresh-auth-time mapper does not exactly bind AUTH_TIME to access-token auth_time")

    amr = mappers.get("fresh-auth-amr")
    if amr is None or amr.get("protocolMapper") != "oidc-amr-mapper":
        findings.append("no fresh-auth-amr mapper is configured")
    else:
        mapper_config = amr.get("config") or {}
        if (
            str(mapper_config.get("access.token.claim")).lower() != "true"
            or str(mapper_config.get("id.token.claim")).lower() != "false"
            or str(mapper_config.get("lightweight.claim")).lower() != "false"
        ):
            findings.append("the fresh-auth-amr mapper is not access-token-only")

    references = config.get("authenticatorReferences")
    if not isinstance(references, dict):
        raise ConfigUnusable("config.authenticatorReferences must be an object")
    for provider, value in (
        ("auth-username-password-form", "pwd"),
        ("auth-otp-form", "otp"),
    ):
        reference = references.get(provider)
        if not isinstance(reference, dict):
            findings.append(f"{provider} has no authenticator reference configuration")
            continue
        reference_config = reference.get("config")
        if not isinstance(reference_config, dict):
            findings.append(f"{provider} authenticator reference has no config")
            continue
        if reference_config.get("default.reference.value") != value:
            findings.append(f"{provider} reference is not RFC 8176 {value}")
        if reference_config.get("default.reference.maxAge") != FRESH_AUTH_REFERENCE_MAX_AGE:
            findings.append(f"{provider} reference max age is not 300 seconds")

    for field in ("redirectUris", "webOrigins"):
        values = portal.get(field)
        if values is None:
            findings.append(f"{portal_client} has no {field}")
            continue
        if not isinstance(values, list):
            findings.append(f"{portal_client}.{field} is not a list")
            continue
        for value in values:
            if not isinstance(value, str) or not value.strip():
                findings.append(f"{portal_client}.{field} has an empty entry")
            elif value == "*" or insecure_url(value):
                findings.append(f"{portal_client}.{field} allows plaintext or wildcard: {value}")

    if observer_client is not None:
        if observer_client == portal_client:
            raise ConfigUnusable("the observer client must be its own client")
        findings += observer_drift(
            config,
            realm=realm,
            api_client=api_client,
            scope=scope,
            observer_client=observer_client,
            role=observer_role,
        )
    return findings


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n", 1)[0])
    result.add_argument("--config", type=Path, help="live realm snapshot; default stdin")
    result.add_argument("--realm", default="saintvision")
    result.add_argument("--api-client", default="sv-api")
    result.add_argument("--portal-client", default="sv-portal")
    result.add_argument("--scope", default="inv.api")
    result.add_argument("--observer-client", help="also judge the node-observer client")
    result.add_argument("--observer-role", default="inv-node-observer")
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        raw = args.config.read_text(encoding="utf-8") if args.config else sys.stdin.read()
        config = json.loads(raw)
        findings = drift(
            config,
            realm=args.realm,
            api_client=args.api_client,
            portal_client=args.portal_client,
            scope=args.scope,
            observer_client=args.observer_client,
            observer_role=args.observer_role,
        )
    except ConfigUnusable as error:
        print(f"unusable: {error}", file=sys.stderr)
        return 2
    except Exception as error:
        print(f"unusable: {type(error).__name__}", file=sys.stderr)
        return 2
    if findings:
        for finding in findings:
            print(f"drift: {finding}", file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "realm": args.realm,
                "portalClient": args.portal_client,
                "audience": args.api_client,
                "scope": args.scope,
                "observerClient": args.observer_client,
                "status": "matches the verifier's token contract",
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
