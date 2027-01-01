"""The node observer is a separate kind of caller with exactly one read.

Synthetic tokens and an in-memory database only. A service token is accepted when client, audience,
issuer and role all match the configured observer, and then only for one project's node list; it
is never a person, never a project member and never an approver.
"""

from contextlib import contextmanager
import functools
from datetime import datetime, timezone
import re
import time
from uuid import uuid4

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from inv.app import create_app
from inv.approvals import Principal
from inv.contracts import validate_contract
from inv.errors import DomainError
from inv.identity import (
    AccessTokens,
    NODE_OBSERVER_ROLE,
    SERVICE_ROLE_CLAIM,
    ServiceIdentity,
    public_subject,
)
from jwt_support import jwt_fixture

PROJECT = "prj_01J0000000000000000000000A"
OTHER_PROJECT = "prj_01J0000000000000000000000B"
NODE = "nod_01J0000000000000000000000A"
OBSERVER_CLIENT = "inv-node-observer"
SERVICE_SUBJECT = "0b6f6f9a-service-account"
OBSERVED_AT = datetime(2026, 12, 30, 6, 0, 0, 500000, tzinfo=timezone.utc)
HEARTBEAT_AT = datetime(2026, 12, 30, 6, 0, 0, tzinfo=timezone.utc)


def _tokens(auth, **observer):
    return AccessTokens(
        tenant_id=auth.tenant,
        issuer=auth.issuer,
        audience=auth.audience,
        client_ids=["synthetic-web"],
        jwks_file=auth.path,
        node_observer={"client_id": OBSERVER_CLIENT, "project_id": PROJECT, **observer},
    )


@pytest.fixture
def auth(tmp_path):
    a = jwt_fixture(tmp_path, str(uuid4()))
    a.service_auth = _tokens(a)

    def service_token(*, claims=None, drop=(), headers=None):
        data = {
            "client_id": OBSERVER_CLIENT,
            "azp": OBSERVER_CLIENT,
            SERVICE_ROLE_CLAIM: [NODE_OBSERVER_ROLE],
        }
        data.update(claims or {})
        token = a.token(SERVICE_SUBJECT, claims=data, headers=headers)
        if drop:
            import jwt

            payload = jwt.decode(token, options={"verify_signature": False})
            for key in drop:
                payload.pop(key)
            token = jwt.encode(
                payload, a.key, algorithm="RS256", headers={"kid": "synthetic-1", "typ": "at+jwt"}
            )
        return token

    a.service_token = service_token
    return a


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


class _Connection:
    def __init__(self, nodes):
        self.nodes = nodes
        self.statements = []

    def execute(self, sql, params=()):
        self.statements.append(" ".join(sql.split()))
        if "FROM inv.projects" in sql:
            return _Rows([{"?column?": 1}] if params[0] == PROJECT else [])
        if "WITH clock AS MATERIALIZED" in sql:
            return _Rows(self.nodes)
        raise AssertionError("the node observer reached an unexpected statement: " + sql[:60])


class _Database:
    recovery_epoch = str(uuid4())

    def __init__(self, nodes=None):
        self.conn = _Connection(
            nodes
            if nodes is not None
            else [
                {
                    "observed_at": OBSERVED_AT,
                    "node_id": NODE,
                    "status": "online",
                    "heartbeat_at": HEARTBEAT_AT,
                    "heartbeat_authenticated": True,
                }
            ]
        )
        self.tenant_ids = []

    @contextmanager
    def transaction(self, tenant_id):
        self.tenant_ids.append(tenant_id)
        yield self.conn


def _client(tokens, database=None, **options):
    database = database or _Database()
    return TestClient(create_app(database, tokens, **options), raise_server_exceptions=False), database


def _bearer(token):
    return {"Authorization": "Bearer " + token, "Idempotency-Key": "observer-test"}


# --- token checks ---------------------------------------------------------------------------


def test_the_configured_observer_token_becomes_a_service_identity_not_a_person(auth):
    service = auth.service_auth.verify_service(auth.service_token())
    assert isinstance(service, ServiceIdentity) and service.kind == "service"
    assert service.tenant_id == auth.tenant and service.project_id == PROJECT
    assert service.client_id == OBSERVER_CLIENT and service.role == NODE_OBSERVER_ROLE
    assert service.subject_id == "service:" + public_subject(auth.issuer, SERVICE_SUBJECT)
    # Not a Principal and carries none: grants, approvals and approver counts take a Principal.
    assert not isinstance(service, Principal) and not hasattr(service, "principal")
    with pytest.raises(ValueError):
        Principal(service.tenant_id, service)  # cannot even be wrapped as one


@pytest.mark.parametrize(
    "claims, drop",
    [
        ({"client_id": "another-client", "azp": "another-client"}, ()),
        ({"azp": "another-client"}, ()),
        ({}, ("azp",)),
        ({"client_id": "synthetic-web", "azp": "synthetic-web"}, ()),  # a user client with the role
        ({}, (SERVICE_ROLE_CLAIM,)),
        ({SERVICE_ROLE_CLAIM: []}, ()),
        ({SERVICE_ROLE_CLAIM: ["inv-node-admin"]}, ()),
        ({SERVICE_ROLE_CLAIM: [NODE_OBSERVER_ROLE, "inv-operator"]}, ()),
        ({SERVICE_ROLE_CLAIM: NODE_OBSERVER_ROLE}, ()),
        ({"amr": ["pwd"]}, ()),  # an interactive login is a person, not the service account
        ({"iss": "https://attacker.invalid/realm"}, ()),
        ({"aud": "another-api"}, ()),
        ({"aud": ["saintvision-api", "account"]}, ()),
        ({"scope": "openid"}, ()),
        ({"exp": int(time.time()) - 10}, ()),
        ({"exp": int(time.time()) + 7200}, ()),
        ({"iat": int(time.time()) - 1, "exp": int(time.time()) + 300}, ()),  # 301 s: over the cap
    ],
    ids=[
        "other-client", "azp-mismatch", "azp-missing", "user-client-with-role", "role-missing",
        "role-empty", "role-wrong", "role-extra", "role-not-list", "amr-present",
        "issuer", "audience", "audience-list", "scope", "expired", "lifetime-too-long",
        "service-lifetime-301s",
    ],
)
def test_a_service_token_must_match_client_audience_issuer_and_role(auth, claims, drop):
    with pytest.raises(DomainError) as error:
        auth.service_auth.verify_service(auth.service_token(claims=claims, drop=drop))
    assert (error.value.status, error.value.code) == (401, "AUTH-0050")


def test_a_pinned_service_subject_must_match(auth):
    pinned = _tokens(auth, subject=SERVICE_SUBJECT)
    assert pinned.verify_service(auth.service_token()).project_id == PROJECT
    other = _tokens(auth, subject="another-service-account")
    with pytest.raises(DomainError):
        other.verify_service(auth.service_token())


def test_without_configuration_no_token_is_a_service_identity(auth):
    with pytest.raises(DomainError):
        auth.auth.verify_service(auth.service_token())


def test_the_user_path_refuses_the_service_token_and_any_token_with_a_service_role(auth):
    with pytest.raises(DomainError) as error:
        auth.service_auth.verify(auth.service_token())
    assert error.value.status == 401
    with pytest.raises(DomainError):
        auth.service_auth.verify(auth.token(claims={SERVICE_ROLE_CLAIM: [NODE_OBSERVER_ROLE]}))
    # An ordinary person is unaffected by the observer configuration.
    person = auth.service_auth.verify(auth.token("alice"))
    assert person.principal == Principal(auth.tenant, auth.subject("alice"))


@pytest.mark.parametrize(
    "observer, message",
    [
        ({"client_id": "synthetic-web", "project_id": PROJECT}, "invalid"),
        ({"client_id": OBSERVER_CLIENT, "project_id": "project-1"}, "invalid"),
        ({"client_id": OBSERVER_CLIENT}, "client_id and project_id"),
        ({"client_id": OBSERVER_CLIENT, "project_id": PROJECT, "projects": [OTHER_PROJECT]},
         "client_id and project_id"),
        ({"client_id": OBSERVER_CLIENT, "project_id": PROJECT, "role": "Admin Role"}, "invalid"),
        ({"client_id": "", "project_id": PROJECT}, "invalid"),
    ],
)
def test_observer_configuration_is_one_client_one_project_one_role(auth, observer, message):
    with pytest.raises(ValueError, match=message):
        AccessTokens(
            tenant_id=auth.tenant,
            issuer=auth.issuer,
            audience=auth.audience,
            client_ids=["synthetic-web"],
            jwks_file=auth.path,
            node_observer=observer,
        )


# --- the HTTP surface -----------------------------------------------------------------------


def test_the_observer_reads_its_project_node_list_without_a_grant(auth):
    client, database = _client(auth.service_auth)
    response = client.get(f"/v1/projects/{PROJECT}/nodes", headers=_bearer(auth.service_token()))
    assert response.status_code == 200
    body = response.json()
    validate_contract("ProjectNodeListResponse", body)
    assert body == {
        "items": [
            {
                "nodeId": NODE,
                "status": "online",
                "lastHeartbeatAt": HEARTBEAT_AT.isoformat(),
                "heartbeatAuthenticated": True,
            }
        ],
        "observedAt": OBSERVED_AT.isoformat(),
    }
    assert database.tenant_ids == [auth.tenant]
    assert not any("project_grants" in sql for sql in database.conn.statements)


def test_an_empty_project_still_returns_the_database_clock(auth):
    database = _Database(
        nodes=[
            {
                "observed_at": OBSERVED_AT,
                "node_id": None,
                "status": None,
                "heartbeat_at": None,
                "heartbeat_authenticated": False,
            }
        ]
    )
    client, _ = _client(auth.service_auth, database)
    response = client.get(f"/v1/projects/{PROJECT}/nodes", headers=_bearer(auth.service_token()))
    assert response.json() == {"items": [], "observedAt": OBSERVED_AT.isoformat()}


def test_another_project_is_refused_before_the_database(auth):
    client, database = _client(auth.service_auth)
    response = client.get(
        f"/v1/projects/{OTHER_PROJECT}/nodes", headers=_bearer(auth.service_token())
    )
    assert (response.status_code, response.json()["code"]) == (403, "AUTH-0064")
    assert database.tenant_ids == []


def _concrete(path):
    values = {
        "project": PROJECT,
        "project_id": PROJECT,
        "node_id": NODE,
        "run_id": "run_01J0000000000000000000000A",
        "parent": "run_01J0000000000000000000000A",
        "approval_id": "apr_01J0000000000000000000000A",
        "model_id": "mdl_01J0000000000000000000000A",
        "version": "1",
        "request_id": "req_01J0000000000000000000000A",
        "build_id": "bld_01J0000000000000000000000A",
        "checkout_id": "chk_01J0000000000000000000000A",
        "operation_id": "gop_01J0000000000000000000000A",
        "workspace_id": "wsp_01J0000000000000000000000A",
        "session_id": "ses_01J0000000000000000000000A",
        "lock_id": "lck_01J0000000000000000000000A",
    }
    for name, value in values.items():
        path = path.replace("{" + name + "}", value)
    # Any other identifier gets a synthetic, well-formed placeholder.
    return re.sub(r"\{[a-z_]+(:path)?\}", "x_01J0000000000000000000000A", path)


PUBLIC = {("GET", "/healthz"), ("GET", "/readyz")}
THE_ONE_READ = ("GET", "/v1/projects/{project}/nodes")


def test_every_other_route_refuses_the_observer_writes_and_reads_alike(auth):
    """Walk the whole API: writes, other reads, approvals, sessions -- all refused, no DB use."""
    client, database = _client(auth.service_auth)
    token = auth.service_token()
    checked = []
    for route in client.app.routes:
        if not isinstance(route, APIRoute):
            continue
        for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
            if (method, route.path) in PUBLIC or (method, route.path) == THE_ONE_READ:
                continue
            response = client.request(
                method, _concrete(route.path), headers=_bearer(token), json={}
            )
            checked.append((method, route.path))
            # Refused by the identity dependency itself, before any body, path or DB work.
            assert (response.status_code, response.json()["code"]) == (403, "AUTH-0064"), (
                method,
                route.path,
            )
    assert database.tenant_ids == [] and database.conn.statements == []
    writes = [c for c in checked if c[0] != "GET"]
    assert len(writes) >= 30 and len(checked) >= 60


def test_the_observer_cannot_open_a_session_or_list_projects(auth):
    client, _ = _client(auth.service_auth)
    for path in ("/v1/session", "/v1/projects", f"/v1/projects/{PROJECT}/permission"):
        response = client.get(path, headers=_bearer(auth.service_token()))
        assert (response.status_code, response.json()["code"]) == (403, "AUTH-0064")


def test_without_observer_configuration_the_service_token_is_just_unauthenticated(auth):
    client, database = _client(auth.auth)
    response = client.get(f"/v1/projects/{PROJECT}/nodes", headers=_bearer(auth.service_token()))
    assert (response.status_code, response.json()["code"]) == (401, "AUTH-0050")
    assert database.tenant_ids == []


def test_refusals_are_audited_as_the_service_principal_never_as_a_user(auth, monkeypatch):
    from saintvision.api import denial_recorder

    recorded = []

    def capture(engine, request, *, code, trace_id, now, **_):
        recorded.append(
            (
                code,
                request.state.actor_type,
                request.state.actor_id,
                request.state.tenant_id,
            )
        )

    monkeypatch.setattr(denial_recorder, "record_denial", capture)
    client, _ = _client(auth.service_auth, denial_engine=object())
    token = auth.service_token()
    assert client.post(f"/v1/projects/{PROJECT}/runs", headers=_bearer(token), json={}).status_code == 403
    assert client.get(f"/v1/projects/{OTHER_PROJECT}/nodes", headers=_bearer(token)).status_code == 403
    subject = "service:" + public_subject(auth.issuer, SERVICE_SUBJECT)
    assert recorded == [
        ("AUTH-0064", "system", subject, auth.tenant),
        ("AUTH-0064", "system", subject, auth.tenant),
    ]
    assert not any(actor_type == "user" for _, actor_type, _, _ in recorded)


# kernel_grant asks this first: does a removal of this member wait?
MEMBER_REMOVAL_QUEUE = (
    "SELECT pg_catalog.pg_try_advisory_xact_lock_shared(pg_catalog.hashtextextended( "
    "'member-remove:' || tenant_id::text || ':' || %s || ':' || user_id, 0)) AS admitted "
    "FROM inv.business_subjects WHERE subject_id=%s"
)


class _NoGrantConnection(_Connection):
    person = None

    def execute(self, sql, params=()):
        if " ".join(sql.split()) == MEMBER_REMOVAL_QUEUE and params == (PROJECT, self.person):
            return _Rows([])
        if "FROM inv.project_grants" in sql:
            return _Rows([])
        return super().execute(sql, params)


@pytest.mark.parametrize(
    "sql, params",
    [
        (MEMBER_REMOVAL_QUEUE, (PROJECT, "someone-else")),
        (MEMBER_REMOVAL_QUEUE, ("another-project", "person")),
        (MEMBER_REMOVAL_QUEUE + " LIMIT 1", (PROJECT, "person")),
        ("SELECT user_id FROM inv.business_subjects WHERE subject_id=%s", ("person",)),
    ],
)
def test_the_connection_without_grants_knows_no_other_lookup(sql, params):
    conn = _NoGrantConnection([])
    conn.person = "person"
    assert conn.execute(MEMBER_REMOVAL_QUEUE, (PROJECT, "person")).fetchall() == []
    with pytest.raises(AssertionError, match="unexpected statement"):
        conn.execute(sql, params)


def test_a_person_with_the_same_sub_is_audited_apart_from_the_observer(auth, monkeypatch):
    """Audit rows alone separate the two: actor_type and the ``service:`` namespace both differ."""
    from saintvision.api import denial_recorder

    recorded = []

    def writer(engine, **row):
        recorded.append((row["actor_type"], row["actor_id"], row["reason_code"]))

    # The production recorder decides every column; only its out-of-band writer is replaced.
    monkeypatch.setattr(
        denial_recorder,
        "record_denial",
        functools.partial(denial_recorder.record_denial, writer=writer),
    )
    database = _Database()
    database.conn.__class__ = _NoGrantConnection
    database.conn.person = person_id = public_subject(auth.issuer, SERVICE_SUBJECT)
    client, _ = _client(auth.service_auth, database, denial_engine=object())
    person = auth.token(SERVICE_SUBJECT)  # the person client, the same IdP subject
    service = auth.service_token()
    refused = client.post(
        f"/v1/projects/{PROJECT}/approvals/apr_01J0000000000000000000000A/decision",
        headers=_bearer(service),
        json={"decision": "approve"},
    )
    assert (refused.status_code, refused.json()["code"]) == (403, "AUTH-0064")
    human = client.get(f"/v1/projects/{PROJECT}/nodes", headers=_bearer(person))
    assert (human.status_code, human.json()["code"]) == (403, "AUTH-0030")
    assert recorded == [
        ("system", "service:" + person_id, "AUTH-0064"),
        ("user", person_id, "AUTH-0030"),
    ]
    assert not any(
        statement.startswith(("INSERT", "UPDATE", "DELETE")) for statement in database.conn.statements
    )


def test_a_service_token_lives_at_most_300_seconds_even_where_a_person_may_hold_longer(auth):
    now = int(time.time())
    assert auth.service_auth.verify_service(
        auth.service_token(claims={"iat": now, "exp": now + 300})
    ).expires_at == now + 300
    longer = {"iat": now, "exp": now + 600}
    with pytest.raises(DomainError):
        auth.service_auth.verify_service(auth.service_token(claims=longer))
    # The cap is the service principal's only: the person path keeps its own 3600 s bound.
    assert auth.service_auth.verify(auth.token(claims=longer)).principal.tenant_id == auth.tenant


def test_a_revoked_or_expired_service_token_is_refused_on_the_very_next_read(auth):
    """No acceptance is cached: every read re-verifies, so a revoked token (which the API
    cannot see) still dies at its exp, at most 300 s after issue, and is then refused at once."""
    client, database = _client(auth.service_auth)
    now = int(time.time())
    token = auth.service_token(claims={"iat": now - 298, "exp": now + 2})
    assert client.get(f"/v1/projects/{PROJECT}/nodes", headers=_bearer(token)).status_code == 200
    while int(time.time()) <= now + 2:
        time.sleep(0.2)
    refused = client.get(f"/v1/projects/{PROJECT}/nodes", headers=_bearer(token))
    assert (refused.status_code, refused.json()["code"]) == (401, "AUTH-0050")
