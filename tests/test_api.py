"""The AC-02 journey over the real API.

AC-02: enrolled nodes can be registered and read back, a bootstrap token cannot
be reused, and one project's information is not reachable from another.

Browser evidence is S02-FE and belongs to Gemini; this file covers the API half.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import datetime as dt
from threading import Barrier
import uuid

import pytest
from fastapi.testclient import TestClient
from fastapi.exceptions import ResponseValidationError
from sqlalchemy import text

from saintvision.api.app import create_app
from saintvision.api import schemas
from saintvision.config import Settings
from saintvision.db.session import tenant_scope
from saintvision.identity.principal import Principal, StaticPrincipalVerifier
from saintvision.identity.tokens import issue_bootstrap_token
from saintvision.ids import new_id, new_trace_id

pytestmark = pytest.mark.postgres

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 9, 9, 7, 0, 0, tzinfo=UTC)


@pytest.fixture
def seeded(owner_engine, two_tenants):
    """One user per tenant, plus a project each, inserted as the owner."""
    tenant_a, tenant_b = two_tenants
    user_a, user_b = new_id("user"), new_id("user")
    project_a, project_b = new_id("project"), new_id("project")
    with owner_engine.begin() as connection:
        for tenant, user, project, code in (
            (tenant_a, user_a, project_a, "alpha"),
            (tenant_b, user_b, project_b, "beta"),
        ):
            connection.execute(
                text(
                    "INSERT INTO users (user_id, tenant_id, external_subject, display_name, "
                    "status, created_at, updated_at, version) "
                    "VALUES (:u, :t, :s, :s, 'active', now(), now(), 1)"
                ),
                {"u": user, "t": tenant, "s": f"sub-{code}"},
            )
            connection.execute(
                text(
                    "INSERT INTO projects (project_id, tenant_id, code, display_name, "
                    "status, created_at, version) VALUES (:p, :t, :c, :c, 'active', now(), 1)"
                ),
                {"p": project, "t": tenant, "c": code},
            )
    return {
        "tenant_a": tenant_a,
        "tenant_b": tenant_b,
        "user_a": user_a,
        "user_b": user_b,
        "project_a": project_a,
        "project_b": project_b,
    }


PROXY_ADDRESS = "10.9.9.9"


@pytest.fixture
def client(app_engine, seeded, monkeypatch):
    monkeypatch.setenv("INV_ENV", "test")
    # The heartbeat route authenticates a node by its client certificate. A
    # TestClient cannot perform mTLS, so these tests take the trusted-proxy
    # path — which is itself only open because the address is allowlisted here.
    monkeypatch.setenv("INV_TRUSTED_PROXY_ADDRESSES", f"{PROXY_ADDRESS}/32")
    principals = {
        "token-a": Principal(
            user_id=seeded["user_a"],
            tenant_id=seeded["tenant_a"],
            external_subject="sub-alpha",
            project_ids=frozenset({seeded["project_a"]}),
        ),
        "token-b": Principal(
            user_id=seeded["user_b"],
            tenant_id=seeded["tenant_b"],
            external_subject="sub-beta",
            project_ids=frozenset({seeded["project_b"]}),
        ),
    }
    app = create_app(
        engine=app_engine,
        settings=Settings(database_url="unused"),
        verifier=StaticPrincipalVerifier(principals),
        clock=lambda: NOW,
    )
    with TestClient(app, client=(PROXY_ADDRESS, 40000)) as test_client:
        yield test_client


def mint_token(app_engine, tenant_id, user_id) -> str:
    from sqlalchemy.orm import sessionmaker

    factory = sessionmaker(bind=app_engine, expire_on_commit=False)
    with factory() as session:
        with session.begin():
            with tenant_scope(session, tenant_id):
                issued = issue_bootstrap_token(
                    session, tenant_id=tenant_id, issued_by_user_id=user_id, now=NOW
                )
                return issued.secret


def node_headers(fingerprint: str = "b" * 64) -> dict:
    """Headers a terminating proxy would set after verifying the client cert."""
    return {"X-Inv-Node-Cert-Sha256": fingerprint}


def enroll_payload(secret: str, hostname: str = "lab-01") -> dict:
    return {
        "bootstrapToken": secret,
        "hostname": hostname,
        "osType": "linux",
        "osVersion": "22.04",
        "agentVersion": "0.1.0",
        "capabilities": [
            {
                "kind": "ram",
                "totalQuantity": 64,
                "unit": "GiB",
                "divisible": True,
                "offeredQuantity": 48,
            },
            {
                "kind": "gpu",
                "deviceIndex": 0,
                "totalQuantity": 1,
                "unit": "device",
                "vendor": "NVIDIA",
                "model": "RTX",
                "offeredQuantity": 1,
            },
        ],
        "certificateFingerprint": "b" * 64,
        "labels": {"room": "lab"},
    }


# --------------------------------------------------------------------------
# AC-02: register and read back
# --------------------------------------------------------------------------


def test_enrolled_node_is_registered_and_readable(client, app_engine, seeded):
    secret = mint_token(app_engine, seeded["tenant_a"], seeded["user_a"])
    response = client.post(
        "/v1/nodes",
        json=enroll_payload(secret),
        headers={"X-Inv-Tenant": str(seeded["tenant_a"])},
    )
    assert response.status_code == 201, response.text
    enrolled = schemas.NodeEnrollResponse.model_validate(response.json())
    node_id = enrolled.node.node_id
    assert enrolled.node.last_heartbeat_at is None
    assert enrolled.node.heartbeat_sequence == 0
    assert response.headers["Location"] == f"/v1/nodes/{node_id}"

    listed = client.get("/v1/nodes", headers={"Authorization": "Bearer token-a"})
    assert listed.status_code == 200
    assert [n["nodeId"] for n in listed.json()["items"]] == [node_id]

    detail = client.get(f"/v1/nodes/{node_id}", headers={"Authorization": "Bearer token-a"})
    assert detail.status_code == 200
    kinds = sorted(c["kind"] for c in detail.json()["capabilities"])
    assert kinds == ["gpu", "ram"]


def test_node_enrollment_db_route_rejects_invalid_response_shape(
    client, app_engine, owner_engine, seeded, monkeypatch
):
    """Exercise response validation after a real PostgreSQL enrollment commit."""
    from saintvision.api.v1 import nodes as node_routes

    secret = mint_token(app_engine, seeded["tenant_a"], seeded["user_a"])
    hostname = "db-response-contract-" + uuid.uuid4().hex[:12]
    build_node_body = node_routes._node_body

    def unexpected_field(node):
        body = build_node_body(node)
        body["unexpected"] = "injected-contract-violation"
        return body

    monkeypatch.setattr(node_routes, "_node_body", unexpected_field)
    with pytest.raises(ResponseValidationError):
        client.post(
            "/v1/nodes",
            json=enroll_payload(secret, hostname),
            headers={"X-Inv-Tenant": str(seeded["tenant_a"])},
        )

    # Serialization failed only after the real route wrote the node and audit row.
    with owner_engine.connect() as connection:
        persisted = connection.execute(
            text("SELECT hostname FROM nodes WHERE tenant_id=:tenant AND hostname=:hostname"),
            {"tenant": seeded["tenant_a"], "hostname": hostname},
        ).scalar_one()
    assert persisted == hostname


# --------------------------------------------------------------------------
# AC-02: token reuse is blocked
# --------------------------------------------------------------------------


def test_bootstrap_token_cannot_be_used_twice(client, app_engine, seeded):
    secret = mint_token(app_engine, seeded["tenant_a"], seeded["user_a"])
    headers = {"X-Inv-Tenant": str(seeded["tenant_a"])}

    first = client.post("/v1/nodes", json=enroll_payload(secret, "lab-01"), headers=headers)
    assert first.status_code == 201

    second = client.post("/v1/nodes", json=enroll_payload(secret, "lab-02"), headers=headers)
    assert second.status_code == 403
    body = second.json()
    assert body["code"] == "AUTH-BOOTSTRAP-TOKEN-CONSUMED"
    assert body["retryable"] is False
    assert body["category"] == "AUTH"


def test_unknown_bootstrap_token_is_rejected(client, seeded):
    response = client.post(
        "/v1/nodes",
        json=enroll_payload("not-a-real-token-value-0000"),
        headers={"X-Inv-Tenant": str(seeded["tenant_a"])},
    )
    assert response.status_code == 403
    assert response.json()["code"] == "AUTH-BOOTSTRAP-TOKEN-INVALID"


def test_a_tokens_tenant_is_binding(client, app_engine, seeded):
    """A token minted for tenant A cannot enroll a node into tenant B."""
    secret = mint_token(app_engine, seeded["tenant_a"], seeded["user_a"])
    response = client.post(
        "/v1/nodes",
        json=enroll_payload(secret),
        headers={"X-Inv-Tenant": str(seeded["tenant_b"])},
    )
    assert response.status_code == 403
    assert response.json()["code"].startswith("AUTH-BOOTSTRAP-TOKEN")


def test_denials_are_recorded(client, app_engine, seeded, owner_engine):
    client.post(
        "/v1/nodes",
        json=enroll_payload("not-a-real-token-value-0000"),
        headers={"X-Inv-Tenant": str(seeded["tenant_a"])},
    )
    # Read as the owner: the denial may carry no tenant, so RLS would hide it.
    with owner_engine.connect() as connection:
        rows = (
            connection.execute(
                text("SELECT reason_code, outcome FROM audit_events WHERE outcome = 'deny'")
            )
            .mappings()
            .all()
        )
    assert any(r["reason_code"] == "AUTH-BOOTSTRAP-TOKEN-INVALID" for r in rows)


# --------------------------------------------------------------------------
# AC-02: another tenant's information is unreachable
# --------------------------------------------------------------------------


def test_another_tenants_node_is_not_listed(client, app_engine, seeded):
    secret = mint_token(app_engine, seeded["tenant_a"], seeded["user_a"])
    client.post(
        "/v1/nodes",
        json=enroll_payload(secret),
        headers={"X-Inv-Tenant": str(seeded["tenant_a"])},
    )
    other = client.get("/v1/nodes", headers={"Authorization": "Bearer token-b"})
    assert other.status_code == 200
    assert other.json()["items"] == []


def test_another_tenants_node_is_not_readable_by_id(client, app_engine, seeded):
    secret = mint_token(app_engine, seeded["tenant_a"], seeded["user_a"])
    created = client.post(
        "/v1/nodes",
        json=enroll_payload(secret),
        headers={"X-Inv-Tenant": str(seeded["tenant_a"])},
    )
    node_id = created.json()["node"]["nodeId"]
    response = client.get(f"/v1/nodes/{node_id}", headers={"Authorization": "Bearer token-b"})
    # Reported as absent, not forbidden: "forbidden" would confirm it exists.
    assert response.status_code == 404
    assert response.json()["code"] == "RES-0004"
    assert response.json()["detail"] == "No such resource."


def test_project_scope_is_checked_separately_from_tenancy(seeded):
    """RLS gives tenant isolation; every user in a tenant passes it.

    Project isolation is therefore a service-layer check, and this is it.
    """
    from saintvision.errors import InvError

    principal = Principal(
        user_id=seeded["user_a"],
        tenant_id=seeded["tenant_a"],
        external_subject="sub-alpha",
        project_ids=frozenset({seeded["project_a"]}),
    )
    principal.require_project(seeded["project_a"])
    with pytest.raises(InvError) as caught:
        principal.require_project(seeded["project_b"])
    assert caught.value.code == "AUTH-PROJECT-SCOPE"


def test_missing_credential_is_refused(client):
    response = client.get("/v1/nodes")
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert response.json()["code"] == "AUTH-MISSING-CREDENTIAL"


def test_a_denial_with_no_tenant_is_still_recorded(client, owner_engine):
    """AC-02 for the row RLS cannot cover.

    A request with no credential resolves to no tenant, so the row has
    ``tenant_id IS NULL`` and no tenant policy can admit it. Since
    0047_audit_events_isolation it is written by ``public.record_auth_denial``;
    if that path ever broke, the denial would vanish silently rather than fail
    the request, which is why this asserts the row and not just the 401.
    """
    assert client.get("/v1/nodes").status_code == 401
    with owner_engine.connect() as connection:
        rows = (
            connection.execute(
                text(
                    "SELECT outcome, actor_type, action FROM audit_events "
                    "WHERE tenant_id IS NULL AND reason_code = 'AUTH-MISSING-CREDENTIAL'"
                )
            )
            .mappings()
            .all()
        )
    assert len(rows) == 1
    assert rows[0]["outcome"] == "deny"
    assert rows[0]["actor_type"] == "anonymous"
    assert rows[0]["action"] == "GET /v1/nodes"


def test_a_long_route_without_a_credential_is_401_and_its_denial_is_recorded(
    client, owner_engine, seeded
):
    """The shared boundary behind Codex #184 F3: with prefixed ids in the path,
    ``PUT /v1/projects/{p}/members/{u}`` is 86 characters and the raw-path
    action overflowed ``audit_events.action`` (64), so the denial INSERT failed
    and the 401 surfaced as a 500. The action now records the matched template."""
    path = f"/v1/projects/{seeded['project_a']}/members/{seeded['user_b']}"
    assert len(f"PUT {path}") > 64
    response = client.put(path, json={"role": "operator"})
    assert response.status_code == 401, response.text
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert response.json()["code"] == "AUTH-MISSING-CREDENTIAL"
    with owner_engine.connect() as connection:
        rows = (
            connection.execute(
                text(
                    "SELECT outcome, actor_type, action FROM audit_events "
                    "WHERE tenant_id IS NULL AND reason_code = 'AUTH-MISSING-CREDENTIAL'"
                )
            )
            .mappings()
            .all()
        )
    assert len(rows) == 1
    assert rows[0]["outcome"] == "deny" and rows[0]["actor_type"] == "anonymous"
    assert rows[0]["action"] == "PUT /v1/projects/{project_id}/members/{user_id}"
    assert (
        seeded["project_a"] not in rows[0]["action"] and seeded["user_b"] not in rows[0]["action"]
    )


def test_the_raw_path_action_reproduces_the_overflow_on_a_long_route(
    client, owner_engine, seeded, monkeypatch
):
    """Revert-fail pin: with the previous ``METHOD path`` derivation the denial
    write itself raises on the real column, and no row is recorded. The
    client raises server exceptions, so the DBAPI cause is asserted directly."""
    from sqlalchemy.exc import DataError

    from saintvision.api import app as app_module

    monkeypatch.setattr(
        app_module, "audit_action", lambda request: f"{request.method} {request.url.path}"
    )
    path = f"/v1/projects/{seeded['project_a']}/members/{seeded['user_b']}"
    with pytest.raises(DataError) as caught:
        client.put(path, json={"role": "operator"})
    assert type(caught.value.orig).__name__ == "StringDataRightTruncation"
    with owner_engine.connect() as connection:
        count = connection.execute(
            text("SELECT count(*) FROM audit_events WHERE reason_code = 'AUTH-MISSING-CREDENTIAL'")
        ).scalar_one()
    assert count == 0


def test_unknown_credential_is_refused(client):
    response = client.get("/v1/nodes", headers={"Authorization": "Bearer nope"})
    assert response.status_code == 403
    assert response.json()["code"] == "AUTH-INVALID-CREDENTIAL"


# --------------------------------------------------------------------------
# Heartbeat
# --------------------------------------------------------------------------


def test_heartbeat_advances_and_replays_are_ignored(client, app_engine, seeded):
    secret = mint_token(app_engine, seeded["tenant_a"], seeded["user_a"])
    headers = {"X-Inv-Tenant": str(seeded["tenant_a"])}
    node_id = client.post("/v1/nodes", json=enroll_payload(secret), headers=headers).json()["node"][
        "nodeId"
    ]

    first = client.post(
        f"/v1/nodes/{node_id}/heartbeats", json={"sequence": 1}, headers=node_headers()
    )
    assert first.status_code == 202
    assert first.json()["applied"] is True

    # A captured heartbeat replayed: must not refresh liveness (ADR-007).
    replay = client.post(
        f"/v1/nodes/{node_id}/heartbeats", json={"sequence": 1}, headers=node_headers()
    )
    assert replay.json()["applied"] is False
    assert replay.json()["heartbeatSequence"] == 1

    ahead = client.post(
        f"/v1/nodes/{node_id}/heartbeats", json={"sequence": 5}, headers=node_headers()
    )
    assert ahead.json()["applied"] is True
    assert ahead.json()["heartbeatSequence"] == 5


def test_heartbeat_observations_land_in_the_right_partition(client, app_engine, seeded):
    secret = mint_token(app_engine, seeded["tenant_a"], seeded["user_a"])
    headers = {"X-Inv-Tenant": str(seeded["tenant_a"])}
    created = client.post("/v1/nodes", json=enroll_payload(secret), headers=headers).json()
    node_id = created["node"]["nodeId"]
    detail = client.get(f"/v1/nodes/{node_id}", headers={"Authorization": "Bearer token-a"}).json()
    # By kind, not by position. GiB is a unit of memory and the first
    # capability in the list is whichever id sorted lowest — reporting GiB
    # against a GPU is now refused, which is the point.
    capability_id = next(c["capabilityId"] for c in detail["capabilities"] if c["kind"] == "ram")

    response = client.post(
        f"/v1/nodes/{node_id}/heartbeats",
        json={
            "sequence": 2,
            "observations": [{"capabilityId": capability_id, "usedQuantity": 3.5, "unit": "GiB"}],
        },
        headers=node_headers(),
    )
    assert response.status_code == 202

    # The node reported GiB; what is stored is bytes.
    from sqlalchemy import text as _text

    with app_engine.begin() as connection:
        # SET LOCAL takes no bind parameter; set_config is the parameterised form.
        connection.execute(
            _text("SELECT set_config('inv.tenant_id', :t, true)"),
            {"t": str(seeded["tenant_a"])},
        )
        stored = connection.execute(
            _text("SELECT used_quantity FROM resource_snapshots WHERE capability_id = :c"),
            {"c": capability_id},
        ).scalar_one()
    assert stored == int(3.5 * 1024**3)
    listed = client.get(f"/v1/nodes/{node_id}", headers={"Authorization": "Bearer token-a"})
    assert listed.status_code == 200


def test_liveness_sweep_marks_a_silent_node_lost(client, app_engine, seeded):
    """AC-02's observation half: a node that stops reporting is detected.

    The clock is fixed at NOW for the app, so the sweep is driven by inserting a
    heartbeat that is already older than the timeout rather than by waiting.
    """
    secret = mint_token(app_engine, seeded["tenant_a"], seeded["user_a"])
    headers = {"X-Inv-Tenant": str(seeded["tenant_a"])}
    node_id = client.post("/v1/nodes", json=enroll_payload(secret), headers=headers).json()["node"][
        "nodeId"
    ]
    client.post(f"/v1/nodes/{node_id}/heartbeats", json={"sequence": 1}, headers=node_headers())

    auth = {"Authorization": "Bearer token-a"}
    # Still fresh: the sweep must not touch it.
    quiet = client.post("/v1/nodes/liveness-sweeps", headers=auth)
    assert quiet.status_code == 200
    assert quiet.json()["markedLost"] == 0

    from sqlalchemy.orm import sessionmaker

    factory = sessionmaker(bind=app_engine, expire_on_commit=False)
    with factory() as session:
        with session.begin():
            with tenant_scope(session, seeded["tenant_a"]):
                session.execute(
                    text("UPDATE nodes SET last_heartbeat_at = :t WHERE node_id = :i"),
                    {"t": NOW - dt.timedelta(seconds=120), "i": node_id},
                )

    swept = client.post("/v1/nodes/liveness-sweeps", headers=auth)
    assert swept.json()["markedLost"] == 1
    detail = client.get(f"/v1/nodes/{node_id}", headers=auth)
    assert detail.json()["node"]["status"] == "lost"

    # A later heartbeat brings it back, rather than stranding it as lost.
    client.post(f"/v1/nodes/{node_id}/heartbeats", json={"sequence": 2}, headers=node_headers())
    assert client.get(f"/v1/nodes/{node_id}", headers=auth).json()["node"]["status"] == "active"


def test_liveness_sweep_does_not_cross_tenants(client, app_engine, seeded):
    secret = mint_token(app_engine, seeded["tenant_a"], seeded["user_a"])
    client.post(
        "/v1/nodes",
        json=enroll_payload(secret),
        headers={"X-Inv-Tenant": str(seeded["tenant_a"])},
    )
    from sqlalchemy.orm import sessionmaker

    factory = sessionmaker(bind=app_engine, expire_on_commit=False)
    with factory() as session:
        with session.begin():
            with tenant_scope(session, seeded["tenant_a"]):
                session.execute(
                    text("UPDATE nodes SET last_heartbeat_at = :t"),
                    {"t": NOW - dt.timedelta(seconds=600)},
                )

    other = client.post("/v1/nodes/liveness-sweeps", headers={"Authorization": "Bearer token-b"})
    assert other.json()["markedLost"] == 0


def test_a_heartbeat_for_a_node_you_are_not_is_refused(client, app_engine, seeded):
    """A tenant header can no longer redirect a beat.

    The node identity comes from the certificate, so claiming another node's id
    in the path is a mismatch rather than a tenant question.
    """
    secret = mint_token(app_engine, seeded["tenant_a"], seeded["user_a"])
    node_id = client.post(
        "/v1/nodes",
        json=enroll_payload(secret),
        headers={"X-Inv-Tenant": str(seeded["tenant_a"])},
    ).json()["node"]["nodeId"]

    response = client.post(
        f"/v1/nodes/{node_id}/heartbeats",
        json={"sequence": 9},
        headers=node_headers("f" * 64),
    )
    # An unknown certificate is not a credential at all, so this never reaches
    # the node lookup.
    assert response.status_code == 403
    assert response.json()["code"] == "AUTH-INVALID-CREDENTIAL"


# --------------------------------------------------------------------------
# Storage contributions
# --------------------------------------------------------------------------


def register_node(client, app_engine, seeded, hostname="store-01") -> str:
    secret = mint_token(app_engine, seeded["tenant_a"], seeded["user_a"])
    return client.post(
        "/v1/nodes",
        json=enroll_payload(secret, hostname),
        headers={"X-Inv-Tenant": str(seeded["tenant_a"])},
    ).json()["node"]["nodeId"]


def test_contribution_is_registered_with_a_normalised_path(client, app_engine, seeded):
    node_id = register_node(client, app_engine, seeded)
    response = client.post(
        "/v1/storage/contributions",
        json={"nodeId": node_id, "declaredPath": "/srv/inv/./share", "mode": "read_only"},
        headers={"Authorization": "Bearer token-a"},
    )
    assert response.status_code == 201, response.text
    registration = schemas.ContributionRegistrationResponse.model_validate(response.json())
    contribution = registration.contribution
    assert contribution.normalized_path == "/srv/inv/share"
    assert contribution.status == "pending"


def test_unsafe_contribution_path_is_rejected(client, app_engine, seeded):
    node_id = register_node(client, app_engine, seeded)
    response = client.post(
        "/v1/storage/contributions",
        json={"nodeId": node_id, "declaredPath": "/etc"},
        headers={"Authorization": "Bearer token-a"},
    )
    assert response.status_code == 422
    assert response.json()["code"] == "VAL-PATH-UNSAFE"


def test_contribution_registration_is_idempotent(client, app_engine, seeded):
    node_id = register_node(client, app_engine, seeded)
    body = {"nodeId": node_id, "declaredPath": "/srv/inv/share"}
    headers = {"Authorization": "Bearer token-a", "Idempotency-Key": "key-1"}

    first = client.post("/v1/storage/contributions", json=body, headers=headers)
    second = client.post("/v1/storage/contributions", json=body, headers=headers)
    assert first.status_code == 201
    first_contract = schemas.ContributionRegistrationResponse.model_validate(first.json())
    second_contract = schemas.ContributionRegistrationResponse.model_validate(second.json())
    assert second_contract == first_contract
    assert second.json() == first.json()

    listed = client.get("/v1/storage/contributions", headers={"Authorization": "Bearer token-a"})
    assert len(listed.json()["items"]) == 1


def test_concurrent_first_contribution_requests_replay_one_response(client, app_engine, seeded):
    node_id = register_node(client, app_engine, seeded)
    body = {"nodeId": node_id, "declaredPath": "/srv/inv/concurrent"}
    headers = {"Authorization": "Bearer token-a", "Idempotency-Key": "concurrent-key"}
    start = Barrier(2, timeout=30)

    def send():
        start.wait()
        return client.post("/v1/storage/contributions", json=body, headers=headers)

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = (executor.submit(send), executor.submit(send))
        responses = [future.result(timeout=30) for future in futures]

    assert [response.status_code for response in responses] == [201, 201]
    assert responses[0].json() == responses[1].json()
    listed = client.get("/v1/storage/contributions", headers={"Authorization": "Bearer token-a"})
    assert len(listed.json()["items"]) == 1


def test_duplicate_contribution_without_key_is_a_registered_409(client, app_engine, seeded):
    node_id = register_node(client, app_engine, seeded)
    body = {"nodeId": node_id, "declaredPath": "/srv/inv/no-key-duplicate"}
    headers = {"Authorization": "Bearer token-a"}

    first = client.post("/v1/storage/contributions", json=body, headers=headers)
    duplicate = client.post("/v1/storage/contributions", json=body, headers=headers)

    assert first.status_code == 201
    assert duplicate.status_code == 409
    assert duplicate.json()["code"] == "GRAPH-INVALID-TRANSITION"


def test_db_idempotency_replay_is_checked_by_response_contract(
    client, app_engine, owner_engine, seeded
):
    """A corrupt durable replay must fail at the route response-model boundary."""
    from saintvision.api.schemas import ContributionRegistrationResponse

    node_id = register_node(client, app_engine, seeded)
    body = {"nodeId": node_id, "declaredPath": "/srv/inv/replay-contract"}
    key = "db-contract-" + uuid.uuid4().hex
    headers = {"Authorization": "Bearer token-a", "Idempotency-Key": key}
    first = client.post("/v1/storage/contributions", json=body, headers=headers)
    assert first.status_code == 201, first.text
    valid = ContributionRegistrationResponse.model_validate(first.json())
    assert valid.contribution.normalized_path == "/srv/inv/replay-contract"

    # Corrupt only this test's durable response, then exercise the actual DB replay.
    # If the route response_model is removed, the second request returns this body.
    with owner_engine.begin() as connection:
        changed = connection.execute(
            text(
                "UPDATE idempotency_records "
                "SET response_body = response_body || CAST(:extra AS jsonb) "
                "WHERE tenant_id=:tenant AND endpoint=:endpoint AND idempotency_key=:key"
            ),
            {
                "extra": '{"unexpected":"injected-contract-violation"}',
                "tenant": seeded["tenant_a"],
                "endpoint": "POST /v1/storage/contributions",
                "key": key,
            },
        )
        assert changed.rowcount == 1

    with pytest.raises(ResponseValidationError):
        client.post("/v1/storage/contributions", json=body, headers=headers)


def test_same_key_with_a_different_body_is_a_conflict(client, app_engine, seeded):
    node_id = register_node(client, app_engine, seeded)
    headers = {"Authorization": "Bearer token-a", "Idempotency-Key": "key-2"}
    client.post(
        "/v1/storage/contributions",
        json={"nodeId": node_id, "declaredPath": "/srv/inv/one"},
        headers=headers,
    )
    conflict = client.post(
        "/v1/storage/contributions",
        json={"nodeId": node_id, "declaredPath": "/srv/inv/two"},
        headers=headers,
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "GRAPH-IDEMPOTENCY-CONFLICT"


def test_another_tenant_cannot_see_the_contribution(client, app_engine, seeded):
    node_id = register_node(client, app_engine, seeded)
    client.post(
        "/v1/storage/contributions",
        json={"nodeId": node_id, "declaredPath": "/srv/inv/share"},
        headers={"Authorization": "Bearer token-a"},
    )
    other = client.get("/v1/storage/contributions", headers={"Authorization": "Bearer token-b"})
    assert other.json()["items"] == []


# --------------------------------------------------------------------------
# Cross-cutting
# --------------------------------------------------------------------------


def test_unknown_fields_are_rejected(client, app_engine, seeded):
    node_id = register_node(client, app_engine, seeded)
    response = client.post(
        "/v1/storage/contributions",
        json={"nodeId": node_id, "declaredPath": "/srv/inv/share", "sneaky": 1},
        headers={"Authorization": "Bearer token-a"},
    )
    assert response.status_code == 422
    assert response.json()["code"] == "VAL-SCHEMA"


def test_page_limit_is_capped(client, app_engine, seeded):
    response = client.get("/v1/nodes?limit=100000", headers={"Authorization": "Bearer token-a"})
    assert response.status_code == 200


def test_invalid_cursor_is_rejected(client):
    response = client.get("/v1/nodes?cursor=nonsense", headers={"Authorization": "Bearer token-a"})
    assert response.status_code == 422
    assert response.json()["code"] == "VAL-CURSOR"


def test_traceparent_is_honoured_and_echoed(client):
    trace_id = new_trace_id()
    response = client.get("/v1/health", headers={"traceparent": f"00-{trace_id}-{'a'*16}-01"})
    assert trace_id in response.headers["traceparent"]


def test_health_reports_unresolved_s01_settings(client):
    """Undecided settings show as unresolved rather than silently defaulted (AC-01).

    This used to assert on INV_OIDC_ISSUER. That decision has since been made —
    on the execution side, where inv.identity.AccessTokens verifies offline
    against an operator-supplied trust bundle — so the setting is configured
    rather than pending, and asserting it is still pending would keep a settled
    question looking open.

    Asserted against the live constant rather than a literal, so the next
    decision that lands shrinks this list without anyone having to remember to
    edit a test.
    """
    from saintvision.config import S01_PENDING

    body = client.get("/v1/health").json()
    assert set(body["unresolvedSettings"]) <= S01_PENDING
    # There is still at least one open decision; when the last one closes this
    # test should be replaced rather than weakened.
    assert S01_PENDING


def test_readiness_reports_partition_lead(client):
    """Every partitioned table is reported, whichever sprint added it.

    Asserted against the live constant rather than a literal: a hardcoded list
    here went stale the moment S03 added evidence_envelopes, and a readiness
    probe that silently omits a table is worse than one that fails.
    """
    from saintvision.db.models import PARTITIONED_TABLES

    body = client.get("/v1/readiness").json()
    assert body["status"] == "ok"
    assert {p["table"] for p in body["partitions"]} == set(PARTITIONED_TABLES)
    assert all(p["monthsAhead"] >= 1 for p in body["partitions"])


def test_readiness_is_not_a_success_when_partitions_run_out(client, monkeypatch):
    from saintvision.api import app as app_module
    from saintvision.db.partitions import PartitionExhausted

    def exhausted(*_, **__):
        raise PartitionExhausted("partition lead below minimum 1 month(s): audit_events=0mo")

    monkeypatch.setattr(app_module, "assert_partitions_available", exhausted)
    response = client.get("/v1/readiness")
    assert response.status_code == 503
    assert response.json() == {
        "status": "degraded", "reason": "partition lead below minimum 1 month(s): audit_events=0mo"}
