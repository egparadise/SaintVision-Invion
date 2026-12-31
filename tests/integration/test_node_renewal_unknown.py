"""Disposable PostgreSQL tests for signed-list closure after revocation."""

from hashlib import sha256

import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding
from inv.errors import DomainError
from inv.node_channels import provision_channel, revoke_channel
from inv.ids import new_id
from inv.tooling import NodePrincipal
from test_approvals import approval
from test_tool_admission import gateway
from test_dispatch_queue import cancel, queued
from test_regular_renewal_fence import fixture_leaf
from test_postgres import planned
from inv.object_store import LOCAL_PROVIDER_ID
from inv.results import ResultStore
from inv.snapshots import SnapshotStore
from test_results import output, prepare, stopped, complete
from tools import node_renewal_unknown as unknown

pytestmark = pytest.mark.postgres


def isolate(c, e, node_id):
    principal = NodePrincipal(e.tenant, node_id)
    cert = fixture_leaf(e, principal, Ed25519PrivateKey.generate(), 731)
    provision_channel(
        c,
        principal,
        epoch=e.epoch,
        endpoint="https://192.0.2.2",
        certificate_der=cert.public_bytes(Encoding.DER),
        expected_version=0,
    )
    revoke_channel(c, principal, expected_version=1)
    c.execute(
        "UPDATE inv.nodes SET status='quarantined' WHERE tenant_id=%s AND node_id=%s",
        (e.tenant, node_id),
    )


def begin(c, e):
    c.execute("SELECT set_config('inv.tenant_id',%s,true)", (e.tenant,))
    return c, e.tenant, e.node


@pytest.mark.parametrize("running", [False, True])
def test_exact_closure(gateway, running):
    a = gateway
    e = a.e
    queued(a)
    attempt = a.queue.acquire(e.tenant) if running else None
    key = a.run["runId"]
    with psycopg.connect(e.owner) as c:
        args = begin(c, e)
        isolate(c, e, e.node)
        sha = unknown.snapshot(*args)
        with pytest.raises(ValueError):
            unknown.close_work(*args, "0" * 64)
        with psycopg.connect(e.owner) as other:
            other.execute("SELECT run_id FROM inv.runs WHERE run_id=%s FOR UPDATE", (key,))
            with pytest.raises(psycopg.errors.LockNotAvailable):
                unknown.close_work(*args, sha)
        unknown.close_work(*args, sha)
        unknown.require_closed(*args, sha)
        with pytest.raises(ValueError):
            unknown.close_work(*args, unknown.snapshot(*args))
        assert c.execute("SELECT state FROM inv.runs WHERE run_id=%s", (key,)).fetchone() == (
            "failed",
        )
        assert c.execute(
            "SELECT envelope->>'action' FROM inv.evidence WHERE run_id=%s", (key,)
        ).fetchall() == [(unknown.ACTION,)]
        assert c.execute(
            "SELECT count(*) FROM inv.node_stop_receipts WHERE tenant_id=%s", (e.tenant,)
        ).fetchone() == (0,)
        assert c.execute(
            "SELECT count(*) FROM inv.resource_leases WHERE tenant_id=%s AND released_at IS NULL",
            (e.tenant,),
        ).fetchone() == (2,)
    assert a.queue.acquire(e.tenant) is None
    if attempt:
        assert a.queue.finish(attempt) == "superseded"
    with psycopg.connect(e.owner) as c:
        unknown.require_closed(*begin(c, e), sha)
        with pytest.raises(ValueError):
            unknown.close_work(*begin(c, e), sha)


def lease(c, e, key, resource):
    c.execute(
        """INSERT INTO inv.resource_leases
        (tenant_id,project_id,run_id,resource_id,lease_id,amount,recovery_epoch,expires_at)
        VALUES (%s,%s,%s,%s,%s,1,%s,clock_timestamp()+interval '1 minute')""",
        (e.tenant, e.project, key, resource, new_id("lse"), e.epoch),
    )


def test_empty_drift_and_rollback(env):
    e = env
    key, other = [planned(e)["runId"] for _ in range(2)]
    node, resource = new_id("nod"), new_id("res")
    with psycopg.connect(e.owner) as c:
        with pytest.raises(ValueError):
            unknown.snapshot(c, e.tenant, e.node)
        args = begin(c, e)
        with pytest.raises(ValueError):
            unknown.snapshot(*args)
        c.execute(
            """INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch,clock_skew_seconds)
                     VALUES (%s,%s,'online',%s,0)""",
            (e.tenant, node, e.epoch),
        )
        c.execute(
            "INSERT INTO inv.resources VALUES (%s,%s,%s,'cpu',10,10)", (e.tenant, resource, node)
        )
        lease(c, e, other, resource)
        isolate(c, e, e.node)
        empty = unknown.snapshot(*args)
        unknown.close_work(*args, empty)
        unknown.require_closed(*args, empty)
        with c.transaction(force_rollback=True):
            lease(c, e, key, e.resource)
            full = unknown.snapshot(*args)
            with pytest.raises(ValueError):
                unknown.close_work(*args, empty)
            with pytest.raises(ValueError):
                unknown.require_closed(*args, empty)
            with c.transaction(force_rollback=True):
                c.execute(
                    "UPDATE inv.runs SET state='awaiting_approval',version=version+1 WHERE run_id=%s",
                    (key,),
                )
                with pytest.raises(ValueError):
                    unknown.close_work(*args, full)
            unknown.close_work(*args, full)
            unknown.require_closed(*args, full)
            assert c.execute("SELECT state FROM inv.runs WHERE run_id=%s", (other,)).fetchone() == (
                "planned",
            )
            assert c.execute("SELECT state FROM inv.runs WHERE run_id=%s", (key,)).fetchone() == (
                "failed",
            )
        with pytest.raises(ValueError):
            unknown.close_work(*args, full)
        assert unknown.snapshot(*args) == empty
        assert c.execute("SELECT state FROM inv.runs WHERE run_id=%s", (key,)).fetchone() == (
            "planned",
        )


class MemoryFiles:
    provider_id = LOCAL_PROVIDER_ID

    def __init__(self):
        self.data = {}

    def put(self, key, body, digest):
        assert sha256(body).hexdigest() == digest
        self.data[key] = body

    def get(self, key, digest, size):
        body = self.data[key]
        assert sha256(body).hexdigest() == digest and len(body) == size
        return body


def test_late_receipt_and_prepared_output(gateway):
    a = gateway
    e = a.e
    queued(a)
    assert a.queue.acquire(e.tenant).operation == "execute"
    with psycopg.connect(e.owner) as c:
        c.execute(
            "INSERT INTO inv.storage_budgets VALUES(%s,%s,%s)", (e.tenant, e.project, 134217728)
        )
    files = MemoryFiles()
    a.results = ResultStore(e.db, files)
    a.oid, a.evidence = output(a, SnapshotStore(e.db, files))
    prepare(a)
    original = files.data.copy()
    with psycopg.connect(e.owner) as c:
        args = begin(c, e)
        isolate(c, e, e.node)
        unknown.close_work(*args, unknown.snapshot(*args))
    stopped(a)
    a.run = e.runs.get(e.tenant, a.run["runId"])
    assert a.run["state"] == "failed"
    with pytest.raises(DomainError):
        complete(a)
    assert original and files.data == original
    with e.db.transaction(e.tenant) as c:
        assert c.execute(
            "SELECT * FROM inv.result_commitments WHERE run_id=%s", (a.run["runId"],)
        ).fetchone()
        assert not c.execute(
            "SELECT * FROM inv.result_completions WHERE run_id=%s", (a.run["runId"],)
        ).fetchone()


def test_session_and_changed_post_state(gateway):
    a = gateway
    e = a.e
    queued(a)
    with psycopg.connect(e.owner) as c:
        args = begin(c, e)
        isolate(c, e, e.node)
        c.execute(
            """INSERT INTO inv.execution_sessions
            (tenant_id,project_id,run_id,node_id,command_id,instance_id,permit_digest,
             start_before,timeout_seconds,lease_window_seconds,node_state)
            SELECT tenant_id,project_id,run_id,node_id,command_id,gen_random_uuid(),repeat('a',64),
                   clock_timestamp(),600,30,'unknown' FROM inv.tool_claims WHERE command_id=%s""",
            (a.command["commandId"],),
        )
        c.execute(
            "UPDATE inv.execution_sessions SET node_state='running' WHERE command_id=%s",
            (a.command["commandId"],),
        )
        sha = unknown.snapshot(*args)
        unknown.close_work(*args, sha)
        assert (
            c.execute(
                """SELECT node_state,ended_reason,stop_cause FROM inv.execution_sessions
                            WHERE command_id=%s""",
                (a.command["commandId"],),
            ).fetchone()
            == ("unconfirmed", "authority_lost", "unknown")
        )
        c.execute(
            "UPDATE inv.execution_sessions SET observed_at=clock_timestamp() WHERE command_id=%s",
            (a.command["commandId"],),
        )
        with pytest.raises(ValueError):
            unknown.require_closed(*args, sha)


def test_prior_cancel_is_preserved(gateway):
    a = gateway
    e = a.e
    queued(a)
    cancel(a)
    with psycopg.connect(e.owner) as c:
        args = begin(c, e)
        isolate(c, e, e.node)
        sha = unknown.snapshot(*args)
        unknown.close_work(*args, sha)
        unknown.require_closed(*args, sha)
        assert c.execute(
            "SELECT state FROM inv.runs WHERE run_id=%s", (a.run["runId"],)
        ).fetchone() == ("cancelled",)
    assert a.queue.acquire(e.tenant) is None


def test_two_runs_are_bound_as_one_list(env):
    e = env
    keys = [planned(e)["runId"] for _ in range(2)]
    with psycopg.connect(e.owner) as c:
        args = begin(c, e)
        isolate(c, e, e.node)
        lease(c, e, keys[0], e.resource)
        single = unknown.snapshot(*args)
        lease(c, e, keys[1], e.resource)
        both = unknown.snapshot(*args)
    with psycopg.connect(e.owner) as c:
        args = begin(c, e)
        assert unknown.snapshot(*args) == both
        with pytest.raises(ValueError):
            unknown.close_work(*args, single)
        with c.transaction(force_rollback=True):
            c.execute(
                "UPDATE inv.runs SET state='scheduled',version=version+1 WHERE run_id=%s",
                (keys[1],),
            )
            with pytest.raises(ValueError):
                unknown.close_work(*args, both)
            assert c.execute(
                "SELECT state FROM inv.runs WHERE run_id=%s", (keys[0],)
            ).fetchone() == ("planned",)
        unknown.close_work(*args, both)
        unknown.require_closed(*args, both)
        assert (
            c.execute(
                """SELECT count(*) FROM inv.runs WHERE tenant_id=%s AND run_id=ANY(%s)
                            AND state='failed'""",
                (e.tenant, keys),
            ).fetchone()
            == (2,)
        )
        with pytest.raises(ValueError):
            unknown.require_closed(*args, single)
