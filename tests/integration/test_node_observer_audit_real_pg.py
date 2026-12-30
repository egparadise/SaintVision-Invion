"""The node observer in the real audit table, beside a person with the very same ``sub``.

Real kernel database (inv schema) for grants, projects and approvals; real audit database for the
denial rows, written by the production recorder through the application role and read back as
the owner. What only these databases can show:

* an audit row alone tells the service principal from a person: ``actor_type`` is ``system``
  (not ``user``) and ``actor_id`` is ``service:oidc:<hash>``, distinct even from a person whose
  IdP ``sub`` is identical;
* the observer's successful read writes no audit row, no approval vote and no approval audit,
  and its attempt at an approval decision is refused before anything is recorded as a vote.

The dedicated ``service`` actor_type is a follow-up: audit_events allows only
user/node/agent/system/anonymous and this change adds no migration.
"""

from __future__ import annotations

from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from inv.app import create_app
from inv.db import Database
from inv.identity import NODE_OBSERVER_ROLE, SERVICE_ROLE_CLAIM, AccessTokens, public_subject
from inv.ids import new_id
from jwt_support import jwt_fixture

pytestmark = pytest.mark.postgres

OBSERVER_CLIENT = "inv-node-observer"
SHARED_SUB = "5d1c-synthetic-shared-sub"  # one IdP subject used by a person and the service


def _denials(owner_engine, tenant):
    with owner_engine.begin() as connection:
        return connection.execute(
            text(
                "SELECT actor_type, actor_id, reason_code, outcome FROM audit_events "
                "WHERE tenant_id = :t ORDER BY occurred_at, actor_type"
            ),
            {"t": tenant},
        ).mappings().all()


def _count(conn, table, tenant):
    return conn.execute(
        f"SELECT count(*) AS n FROM inv.{table} WHERE tenant_id=%s", (tenant,)
    ).fetchone()[0]


def test_audit_rows_tell_the_observer_from_a_person_and_its_read_is_never_an_approval(
    postgres, owner_engine, app_engine, two_tenants, tmp_path
):
    tenant = str(two_tenants[0])
    project = new_id("prj")
    epoch = str(uuid4())
    with psycopg.connect(postgres.owner) as conn:
        conn.execute(
            "INSERT INTO inv.control_epoch(singleton,epoch) VALUES (true,%s) "
            "ON CONFLICT(singleton) DO UPDATE SET epoch=excluded.epoch",
            (epoch,),
        )
        conn.execute("INSERT INTO inv.tenants VALUES (%s,'observer-audit')", (tenant,))
        conn.execute("INSERT INTO inv.projects VALUES (%s,%s)", (tenant, project))

    jwt = jwt_fixture(tmp_path, tenant)
    tokens = AccessTokens(
        tenant_id=tenant,
        issuer=jwt.issuer,
        audience=jwt.audience,
        client_ids=["synthetic-web"],
        jwks_file=jwt.path,
        node_observer={"client_id": OBSERVER_CLIENT, "project_id": project},
    )
    client = TestClient(
        create_app(Database(postgres.runtime, recovery_epoch=epoch), tokens, denial_engine=app_engine),
        raise_server_exceptions=False,
    )
    service = jwt.token(
        SHARED_SUB,
        claims={
            "client_id": OBSERVER_CLIENT,
            "azp": OBSERVER_CLIENT,
            SERVICE_ROLE_CLAIM: [NODE_OBSERVER_ROLE],
        },
    )
    person = jwt.token(SHARED_SUB)  # the same sub through the person client, with no grant

    def call(method, path, token, **kwargs):
        headers = {"Authorization": "Bearer " + token, "Idempotency-Key": "observer-audit"}
        return client.request(method, path, headers=headers, **kwargs)

    nodes = f"/v1/projects/{project}/nodes"
    decision = f"/v1/projects/{project}/approvals/{new_id('apr')}/decision"

    read = call("GET", nodes, service)
    assert read.status_code == 200 and read.json()["items"] == []
    assert _denials(owner_engine, tenant) == []  # an allowed read is not an audited act

    refused = call("POST", decision, service, json={"decision": "approve"})
    assert (refused.status_code, refused.json()["code"]) == (403, "AUTH-0064")
    human = call("GET", nodes, person)
    assert (human.status_code, human.json()["code"]) == (403, "AUTH-0030")

    rows = [dict(row) for row in _denials(owner_engine, tenant)]
    person_id = public_subject(jwt.issuer, SHARED_SUB)
    service_id = "service:" + person_id
    assert sorted((r["actor_type"], r["actor_id"], r["reason_code"]) for r in rows) == [
        ("system", service_id, "AUTH-0064"),
        ("user", person_id, "AUTH-0030"),
    ]
    assert all(row["outcome"] == "deny" for row in rows)
    # Either column alone separates them: a review that keeps actor_type='user' never sees the
    # observer, and no person's actor_id can start with "service:".
    service_rows = [r for r in rows if r["actor_type"] == "system"]
    person_rows = [r for r in rows if r["actor_type"] == "user"]
    assert all(r["actor_id"].startswith("service:oidc:") for r in service_rows)
    assert all(r["actor_id"].startswith("oidc:") for r in person_rows)
    assert person_id != service_id

    with psycopg.connect(postgres.owner) as conn:
        for table in ("approval_requests", "approval_votes", "approval_audit", "project_grants"):
            assert _count(conn, table, tenant) == 0, table
