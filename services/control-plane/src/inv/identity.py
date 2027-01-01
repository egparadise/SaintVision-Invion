"""Offline OAuth resource-server verification. No discovery or token-header URLs.

The operator supplies a short-lived public JWKS bundle and the trusted tenant.
Project permissions come from the DB, never JWT roles or browser identity headers.
"""

import base64
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import time
from uuid import UUID
import jwt
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from .approvals import Principal
from .errors import DomainError


def strict_object(raw):
    def pairs(values):
        obj = {}
        for key, value in values:
            if key in obj:
                raise ValueError("duplicate JSON key")
            obj[key] = value
        return obj

    def invalid(value):
        raise ValueError("non-finite JSON")

    value = json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid)
    if not isinstance(value, dict):
        raise ValueError("JSON object required")
    return value


def public_subject(issuer, subject):
    # Stable across token/key rotation; identical sub in different issuers is distinct.
    return (
        "oidc:"
        + hashlib.sha256(
            json.dumps([issuer, subject], separators=(",", ":")).encode()
        ).hexdigest()
    )


def trusted_file(path):
    p = Path(path)
    info = p.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_size > 65536
        or (os.name != "nt" and info.st_mode & 0o022)
    ):
        raise ValueError("operator-owned regular public configuration required")
    return p.read_bytes()


@dataclass(frozen=True)
class Identity:
    principal: Principal
    expires_at: int
    # These values are copied only after the JWT signature and all of the
    # resource-server claims above have been verified.  They are optional on
    # purpose: ordinary read access keeps working for tokens minted before the
    # fresh-auth rollout, while a privileged caller must treat either absence
    # or malformed input as "not freshly authenticated".
    auth_time: int | None = None
    amr: tuple[str, ...] = ()
    # Which issuer and which client the signature above was checked against. They are
    # already verified by the time an Identity exists -- `issuer` is this verifier's own
    # configured issuer and `client_id` was compared to the allowed set -- so carrying
    # them is handing over what was checked, not re-deriving it. A release acceptance
    # receipt records them (#282 §2-1); nothing else here reads them.
    issuer: str | None = None
    client_id: str | None = None
    approval_nonce: str | None = None


# This verifier normalises; it does not decide which methods are strong enough.
#
# It used to carry its own allowlist and erase the claims when a value was outside it.
# That made **two** allowlists -- this one and the product's -- and Codex measured what
# that costs: adding ``sms`` to the product set alone left 59 tests passing, because the
# refusal of ``mfa+sms`` was happening here, at the verifier, and not at the policy that
# claims to own the decision (#286 F1). A policy nobody exercises is not a policy.
#
# So an unknown-but-well-formed value travels as a verified AMR value, and
# ``saintvision.identity.principal.has_fresh_interactive_auth()`` is the one place that
# says whether a set of methods is interactive enough (#286 Codex 결정 02:38 §2).
#
# What stays here is what a resource server must not pass on unbounded: a list, of
# bounded length, of distinct, bounded, printable tokens. Those are properties of the
# transport, not judgements about authentication.
_AMR_MAX_VALUES = 8
_AMR_VALUE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


def _fresh_auth_claims(claims):
    auth_time = claims.get("auth_time")
    amr = claims.get("amr")
    if type(auth_time) is not int:
        return None, ()
    if (
        not isinstance(amr, list)
        or not 1 <= len(amr) <= _AMR_MAX_VALUES
        or any(not isinstance(value, str) or not _AMR_VALUE.fullmatch(value) for value in amr)
        or len(set(amr)) != len(amr)
    ):
        return None, ()
    return auth_time, tuple(sorted(amr))


# The service-role claim a non-human caller carries. A Keycloak client-role mapper on the
# dedicated observer client writes it (deploy/intranet/idp-realm.sh); no user token may carry it.
SERVICE_ROLE_CLAIM = "inv_service_roles"
NODE_OBSERVER_ROLE = "inv-node-observer"
# A service token is verified offline, so revoking the client or its secret cannot recall a token
# already issued. Its whole lifetime is therefore capped here, independently of the IdP setting:
# a revoked observer token stops working at most this many seconds after it was issued.
SERVICE_TOKEN_MAX_LIFETIME_SECONDS = 300
_CLIENT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_ROLE = re.compile(r"^[a-z][a-z0-9-]{0,63}$")
_PROJECT_ID = re.compile(r"^prj_[0-9A-HJKMNP-TV-Z]{26}$")


@dataclass(frozen=True)
class ServiceIdentity:
    """A verified non-human caller: one client, one role, one project, one read.

    Deliberately not a ``Principal``. Grants, approvals, approver counts and every user route
    take a ``Principal``; a service identity cannot be passed where a person is expected, so it
    cannot act for, impersonate or be counted as one. Its ``subject_id`` is namespaced
    (``service:``) so even its audit identifier cannot collide with a user's.
    """

    tenant_id: str
    subject_id: str
    client_id: str
    role: str
    project_id: str
    expires_at: int
    kind: str = "service"


@dataclass(frozen=True)
class NodeObserverPolicy:
    """The only service principal the API accepts: read one project's node list."""

    client_id: str
    project_id: str
    role: str = NODE_OBSERVER_ROLE
    subject: str | None = None

    @classmethod
    def parse(cls, value, user_client_ids):
        if not isinstance(value, dict) or not {"client_id", "project_id"} <= set(value) <= {
            "client_id",
            "project_id",
            "role",
            "subject",
        }:
            raise ValueError("node observer needs client_id and project_id")
        client_id, project_id = value["client_id"], value["project_id"]
        role = value.get("role", NODE_OBSERVER_ROLE)
        subject = value.get("subject")
        if (
            not isinstance(client_id, str)
            or not _CLIENT_ID.fullmatch(client_id)
            or client_id in user_client_ids
            or not isinstance(project_id, str)
            or not _PROJECT_ID.fullmatch(project_id)
            or not isinstance(role, str)
            or not _ROLE.fullmatch(role)
            or (subject is not None and (not isinstance(subject, str) or not 1 <= len(subject) <= 200))
        ):
            # A user client can never double as the service client, or a user token would be
            # one client-id check away from the service path.
            raise ValueError("node observer client, project, role or subject is invalid")
        return cls(client_id, project_id, role, subject)


class AccessTokens:
    def __init__(
        self, *, tenant_id, issuer, audience, client_ids, jwks_file, node_observer=None
    ):
        self.tenant_id = str(UUID(tenant_id))
        if (
            not isinstance(issuer, str)
            or not issuer.startswith("https://")
            or not audience
            or not client_ids
        ):
            raise ValueError("Explicit issuer, audience and clients required")
        self.issuer, self.audience = issuer, audience
        self.client_ids = frozenset(client_ids)
        if "sv-approval" in self.client_ids or (isinstance(node_observer, dict) and node_observer.get("client_id") == "sv-approval"):
            raise ValueError("Approval client must be isolated")
        self.jwks_file = Path(jwks_file)
        # Off unless configured: without it no token is ever read as a service principal.
        self.node_observer = (
            None
            if node_observer is None
            else NodeObserverPolicy.parse(node_observer, self.client_ids)
        )
        self._keys()  # Refuse startup with incomplete trust; no dev fallback.

    def _keys(self):
        bundle = strict_object(trusted_file(self.jwks_file))
        now = time.time()
        if (
            set(bundle) != {"issuer", "expiresAt", "keys"}
            or bundle["issuer"] != self.issuer
            or type(bundle["expiresAt"]) is not int
            or not now < bundle["expiresAt"] <= now + 7 * 86400
        ):
            raise ValueError("trust bundle expired or scoped incorrectly")
        if not isinstance(bundle["keys"], list) or not 1 <= len(bundle["keys"]) <= 8:
            raise ValueError("bounded trusted signing keys required")
        keys = {}
        for value in bundle["keys"]:
            if (
                not isinstance(value, dict)
                or value.get("kty") != "RSA"
                or value.get("alg") != "RS256"
                or value.get("use") != "sig"
                or "d" in value
            ):
                raise ValueError("RS256 public signing key required")
            kid = value.get("kid")
            if not isinstance(kid, str) or not 1 <= len(kid) <= 128 or kid in keys:
                raise ValueError("unique key ID required")
            key = jwt.PyJWK.from_dict(value, algorithm="RS256").key
            if not isinstance(key, RSAPublicKey) or not 2048 <= key.key_size <= 4096:
                raise ValueError("RSA key size rejected")
            keys[kid] = key
        return keys

    def _verified_claims(self, token):
        """Signature, issuer, audience, lifetime and inv.api scope; raises on any doubt."""
        if not isinstance(token, str) or len(token) > 16384:
            raise ValueError()
        segments = token.split(".")
        if len(segments) != 3 or any(
            not re.fullmatch(r"[A-Za-z0-9_-]+", s) for s in segments
        ):
            raise ValueError()
        decoded = [
            base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)) for s in segments
        ]
        if any(
            base64.urlsafe_b64encode(b).decode().rstrip("=") != s
            for b, s in zip(decoded, segments)
        ):
            raise ValueError()
        header, untrusted = strict_object(decoded[0]), strict_object(decoded[1])
        if (
            set(header) != {"alg", "typ", "kid"}
            or header["alg"] != "RS256"
            or header["typ"] not in {"at+jwt", "application/at+jwt"}
        ):
            raise ValueError()
        claims = jwt.decode(
            token,
            self._keys()[header["kid"]],
            algorithms=["RS256"],
            issuer=self.issuer,
            audience=self.audience,
            options={
                "require": ["iss", "aud", "sub", "iat", "exp", "jti", "client_id"],
                "strict_aud": True,
            },
        )
        if claims != untrusted or any(
            type(claims[k]) is not int for k in ["iat", "exp"]
        ):
            raise ValueError()
        if "nbf" in claims and type(claims["nbf"]) is not int:
            raise ValueError()
        if not 0 < claims["exp"] - claims["iat"] <= 3600:
            raise ValueError()
        if any(
            not isinstance(claims[k], str) or not 1 <= len(claims[k]) <= 200
            for k in ["sub", "jti", "client_id"]
        ):
            raise ValueError()
        scope = claims.get("scope")
        if not isinstance(scope, str) or "inv.api" not in scope.split(" "):
            raise ValueError()
        return claims

    _REJECTED = (
        ValueError,
        TypeError,
        KeyError,
        OSError,
        RecursionError,
        jwt.PyJWTError,
    )

    def verify(self, token):
        """A person signed in through one of the user clients. Never a service principal."""
        try:
            claims = self._verified_claims(token)
            # A user token never carries a service role; one that does is refused outright
            # rather than read as a person.
            if claims["client_id"] not in self.client_ids or claims.get("azp") == "sv-approval" or SERVICE_ROLE_CLAIM in claims:
                raise ValueError()
            auth_time, amr = _fresh_auth_claims(claims)
            return Identity(
                Principal(self.tenant_id, public_subject(self.issuer, claims["sub"])),
                claims["exp"],
                auth_time,
                amr,
                self.issuer,
                claims["client_id"],
            )
        except self._REJECTED:
            raise DomainError(
                "AUTH-0050", "A current access token is required", 401
            ) from None

    def verify_approval(self, token):
        """Only explicitly opted-in approval endpoints call this verifier."""
        try:
            claims = self._verified_claims(token)
            nonce = claims.get("nonce")
            if (claims["client_id"] != "sv-approval" or claims.get("azp") != "sv-approval"
                    or SERVICE_ROLE_CLAIM in claims or not isinstance(nonce, str)
                    or not re.fullmatch(r"[A-Za-z0-9_-]{43}", nonce)
                    or claims["exp"] - claims["iat"] > 300):
                raise ValueError()
            auth_time, amr = _fresh_auth_claims(claims)
            return Identity(Principal(self.tenant_id, public_subject(self.issuer, claims["sub"])),
                            claims["exp"], auth_time, amr, self.issuer, "sv-approval", nonce)
        except self._REJECTED:
            raise DomainError("AUTH-0082", "Fresh approval login required", 403) from None

    def verify_service(self, token):
        """The configured node observer, and only when client, audience, issuer and role match.

        Issuer, audience, signature, lifetime and scope are the same checks as for a person.
        The client must be the observer client (``client_id`` and ``azp`` agree), the token must
        carry exactly the observer role, it must not carry any interactive-login claim, and when
        the operator pinned the service account's subject it must be that subject.
        """
        try:
            policy = self.node_observer
            if policy is None:
                raise ValueError()
            claims = self._verified_claims(token)
            roles = claims.get(SERVICE_ROLE_CLAIM)
            if (
                claims["client_id"] != policy.client_id
                or claims.get("azp") != policy.client_id
                or not isinstance(roles, list)
                or roles != [policy.role]
                or "amr" in claims
                or claims["exp"] - claims["iat"] > SERVICE_TOKEN_MAX_LIFETIME_SECONDS
                or (policy.subject is not None and claims["sub"] != policy.subject)
            ):
                raise ValueError()
            return ServiceIdentity(
                self.tenant_id,
                "service:" + public_subject(self.issuer, claims["sub"]),
                policy.client_id,
                policy.role,
                policy.project_id,
                claims["exp"],
            )
        except self._REJECTED:
            raise DomainError(
                "AUTH-0050", "A current access token is required", 401
            ) from None
