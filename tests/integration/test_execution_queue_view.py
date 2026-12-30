"""The operator's view of waiting work, read from actual PostgreSQL as the runtime role."""

from uuid import uuid4

import psycopg
import pytest

from inv.approvals import Principal
from inv.contracts import validate_contract
from inv.dispatch import DeliveryQueue
from inv.execution_queue import observe
from db_integrity import suspended_triggers
from test_approvals import approval
from test_control_api import api
from test_dispatch_queue import queued
from test_tool_admission import gateway

pytestmark = pytest.mark.postgres

URL = "/v1/operations/execution-queue"
EMPTY = {
    "assessment": "no_basis",
    "waitingCount": 0,
    "oldestWaitingSeconds": None,
    "lastProcessedAt": None,
}


@pytest.fixture
def view(api, gateway):
    a = api
    owner(
        a,
        "INSERT INTO inv.operator_grants(tenant_id,subject_id,person_id,can_contain,can_resume,can_approve)"
        " VALUES(%s,%s,%s,true,false,false)",
        (a.e.tenant, a.people["requester"].subject_id, uuid4()),
    )
    return a


def owner(a, statement, values=()):
    with psycopg.connect(a.e.owner) as conn:
        conn.execute(statement, values)


def read(a):
    response = a.client.get(URL, headers=a.headers())
    assert response.status_code == 200, response.text
    body = response.json()
    validate_contract("ExecutionQueueView", body)
    assert body.pop("observedAt")
    return body


def test_an_empty_queue_is_no_basis_and_never_a_live_worker(view):
    assert read(view) == EMPTY


def test_waiting_work_shows_its_age_and_an_insert_is_not_processing(view):
    a = view
    queued(a)
    with psycopg.connect(a.e.owner) as conn, suspended_triggers(conn, "inv.execution_deliveries"):
        conn.execute(
            "UPDATE inv.execution_deliveries SET created_at=created_at-interval '1 hour' WHERE tenant_id=%s",
            (a.e.tenant,),
        )
    body = read(a)
    assert 3600 <= body.pop("oldestWaitingSeconds") < 3900
    assert body == {"assessment": "work_waiting", "waitingCount": 1, "lastProcessedAt": None}


def test_a_worker_reservation_ends_the_wait_and_is_the_last_processing(view):
    a = view
    queued(a)
    assert DeliveryQueue(a.e.db).acquire(a.e.tenant) is not None
    body = read(a)
    assert body.pop("lastProcessedAt") is not None
    # Processed once and nothing waits: still no statement about the worker now.
    assert body == {k: v for k, v in EMPTY.items() if k != "lastProcessedAt"}


def test_a_device_withdrawal_is_not_worker_processing(view):
    a = view
    queued(a)
    assert DeliveryQueue(a.e.db).acquire(a.e.tenant) is not None
    check = "ALTER TABLE inv.execution_deliveries {} CONSTRAINT withdrawal_install_required {}"
    move = "UPDATE inv.execution_deliveries SET phase=%s WHERE tenant_id=%s"
    # Only an installed withdrawal may write this phase; build the state it leaves.
    with psycopg.connect(a.e.owner) as conn:
        conn.execute(check.format("DROP", ""))
        conn.execute(move, ("withdrawn", a.e.tenant))
    try:
        assert read(a) == EMPTY
    finally:
        with psycopg.connect(a.e.owner) as conn:
            with suspended_triggers(conn, "inv.execution_deliveries"):
                conn.execute(move, ("uncertain", a.e.tenant))
            conn.execute(check.format("ADD", "CHECK (phase<>'withdrawn')"))


def test_only_an_operator_of_the_same_tenant_sees_the_queue(view):
    a = view
    queued(a)
    assert a.client.get(URL).status_code == 401
    assert a.client.get(URL, headers=a.headers("alice")).status_code == 403
    other = str(uuid4())
    subject = a.people["requester"].subject_id
    owner(a, "INSERT INTO inv.tenants(tenant_id,name) VALUES(%s,'other')", (other,))
    owner(
        a,
        "INSERT INTO inv.operator_grants(tenant_id,subject_id,person_id,can_contain,can_resume,can_approve)"
        " VALUES(%s,%s,%s,true,false,false)",
        (other, subject, uuid4()),
    )
    with a.e.db.transaction(other) as conn:
        seen = observe(conn, Principal(other, subject))
    assert seen["waitingCount"] == 0 and seen["assessment"] == "no_basis"
    assert read(a)["waitingCount"] == 1
    owner(a, "UPDATE inv.operator_grants SET enabled=false WHERE tenant_id=%s", (a.e.tenant,))
    assert a.client.get(URL, headers=a.headers()).status_code == 403
