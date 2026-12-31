"""Fail-closed sequencing for the admitted S08-BE build transport boundary."""

import asyncio
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest

import inv.build_adapter as adapter_module
from inv.build_adapter import (
    BuildExecutionAdapter,
    _AdmittedBuild,
    _lock_live_build_authority,
)
from inv.build_governance import BuildProviderObservation
from inv.errors import DomainError
from inv.policy import action_digest

TENANT = "123e4567-e89b-12d3-a456-426614174000"
EPOCH = "223e4567-e89b-12d3-a456-426614174000"
NOW = datetime(2026, 10, 1, 7, 0, tzinfo=timezone.utc)


class _ClockConnection:
    def execute(self, sql, _params=None):
        assert sql == "SELECT clock_timestamp() AS now"
        return self

    def fetchone(self):
        return {"now": NOW}


class _Database:
    recovery_epoch = EPOCH

    def __init__(self):
        self.active_transactions = 0
        self.transaction_count = 0

    @contextmanager
    def transaction(self, tenant_id):
        assert tenant_id == TENANT
        assert self.active_transactions == 0
        self.active_transactions += 1
        self.transaction_count += 1
        try:
            yield _ClockConnection()
        finally:
            self.active_transactions -= 1


class _Transport:
    def __init__(self, database, *, dispatch_error=None, cleanup_error=None):
        self.database = database
        self.dispatch_error = dispatch_error
        self.cleanup_error = cleanup_error
        self.calls = []
        self.admitted = None

    def observe(self, plan):
        assert self.database.active_transactions == 0
        self.calls.append("observe")
        return BuildProviderObservation(
            builder_instance_id="builder-1",
            builder_profile_id="rootless-v1",
            observation_digest="a" * 64,
            recovery_epoch=7,
            observed_at=NOW,
        )

    def dispatch(self, admitted):
        assert self.database.active_transactions == 0
        assert isinstance(admitted, _AdmittedBuild)
        assert len(admitted.binding_digest) == 64
        assert admitted.binding_digest != admitted.roof_binding_digest
        assert admitted.roof_binding_digest == "b" * 64
        assert admitted.leased_node_id == "node-1"
        assert admitted.binding_digest == action_digest(
            {
                "roofBindingDigest": admitted.roof_binding_digest,
                "runId": admitted.run_id,
                "leasedNodeId": admitted.leased_node_id,
                "leaseId": admitted.plan["lease"]["leaseId"],
                "resourceId": admitted.plan["lease"]["resourceId"],
                "fencingToken": admitted.plan["lease"]["fencingToken"],
            }
        )
        self.calls.append("dispatch")
        self.admitted = admitted
        admitted.plan["transportMutation"] = True
        if self.dispatch_error:
            raise self.dispatch_error
        return {"receipt": "strict"}

    def cancel_and_quarantine(self, admitted, reason_code):
        assert self.database.active_transactions == 0
        assert admitted is self.admitted
        self.calls.append(("cancel", reason_code))
        if self.cleanup_error:
            raise self.cleanup_error


def _inputs():
    return (
        object(),
        {"tenantId": TENANT, "projectId": "project-1"},
        {
            "lease": {
                "leaseId": "lease-1",
                "resourceId": "resource-1",
                "fencingToken": f"{EPOCH}:7",
            }
        },
        {"decisionId": "decision-1"},
    )


def _patch_boundary(monkeypatch, *, authorize_error=None, finalize_error=None):
    calls = []
    claims = set()
    monkeypatch.setattr(adapter_module, "validate_contract", lambda *_args: None)

    def authorize(_conn, _principal, request, plan, _decision, **_kwargs):
        calls.append(("authorize", deepcopy(request), deepcopy(plan)))
        if authorize_error:
            raise authorize_error
        return {"bindingDigest": "b" * 64}

    def live(_conn, request, plan, run_id, **_kwargs):
        calls.append(("live", deepcopy(request), deepcopy(plan), run_id))
        return "node-1"

    def claim(_conn, request, plan, decision, run_id, binding_digest, **_kwargs):
        identity = decision["decisionId"]
        calls.append(
            ("claim", identity, binding_digest, _kwargs.get("intent_claim_fencing_token"))
        )
        if identity in claims:
            raise DomainError("IDEM-0001", "Build dispatch identity is already consumed", 409)
        claims.add(identity)
        return True

    def quarantine(_database, _request, admitted, reason_code):
        calls.append(("quarantine", admitted.binding_digest, reason_code))

    def finalize(_conn, _principal, request, plan, _decision, receipt, **_kwargs):
        calls.append(("finalize", deepcopy(request), deepcopy(plan), deepcopy(receipt)))
        if finalize_error:
            raise finalize_error
        return {"result": "succeeded"}

    monkeypatch.setattr(adapter_module, "authorize_build", authorize)
    monkeypatch.setattr(adapter_module, "_lock_live_build_authority", live)
    monkeypatch.setattr(adapter_module, "_claim_build_dispatch", claim)
    monkeypatch.setattr(adapter_module, "_record_build_quarantine", quarantine)
    monkeypatch.setattr(adapter_module, "finalize_build", finalize)
    return calls


def _execute(adapter, *, intent_claim_fencing_token=None):
    principal, request, plan, decision = _inputs()
    return adapter.execute(
        principal,
        request,
        plan,
        decision,
        policy_version="s08-build-v1",
        run_id="run-1",
        evidence_id="evidence-1",
        actor_id="operator-1",
        intent_claim_fencing_token=intent_claim_fencing_token,
    )


def test_transport_receives_only_admitted_binding_between_two_short_transactions(monkeypatch):
    calls = _patch_boundary(monkeypatch)
    database = _Database()
    transport = _Transport(database)

    result = _execute(BuildExecutionAdapter(database, transport))

    assert database.transaction_count == 2
    assert transport.calls == ["observe", "dispatch", "observe"]
    assert [call[0] for call in calls] == [
        "authorize",
        "live",
        "claim",
        "live",
        "finalize",
    ]
    assert "transportMutation" not in calls[-1][2]
    assert result.evidence == {"result": "succeeded"}


def test_intent_generation_reaches_the_pre_dispatch_ledger_boundary(monkeypatch):
    calls = _patch_boundary(monkeypatch)
    database = _Database()
    transport = _Transport(database)

    _execute(
        BuildExecutionAdapter(database, transport),
        intent_claim_fencing_token=7,
    )

    claim = next(call for call in calls if call[0] == "claim")
    assert claim[3] == 7


def test_failed_admission_has_zero_dispatch_side_effect(monkeypatch):
    _patch_boundary(
        monkeypatch,
        authorize_error=DomainError("AUTH-0061", "Tenant is contained", 423),
    )
    database = _Database()
    transport = _Transport(database)

    with pytest.raises(DomainError, match="AUTH-0061"):
        _execute(BuildExecutionAdapter(database, transport))

    assert database.transaction_count == 1
    assert transport.calls == ["observe"]


def test_failed_live_lease_admission_has_zero_dispatch_side_effect(monkeypatch):
    _patch_boundary(monkeypatch)

    def reject_live_lease(*_args, **_kwargs):
        raise DomainError("LEASE-0002", "Stale live lease", 409)

    monkeypatch.setattr(adapter_module, "_lock_live_build_authority", reject_live_lease)
    database = _Database()
    transport = _Transport(database)

    with pytest.raises(DomainError, match="LEASE-0002"):
        _execute(BuildExecutionAdapter(database, transport))

    assert database.transaction_count == 1
    assert transport.calls == ["observe"]


def test_consumed_admission_cannot_dispatch_twice(monkeypatch):
    _patch_boundary(monkeypatch)
    database = _Database()
    transport = _Transport(database)
    adapter = BuildExecutionAdapter(database, transport)

    _execute(adapter)
    with pytest.raises(DomainError, match="IDEM-0001"):
        _execute(adapter)

    assert transport.calls.count("dispatch") == 1


class _ClaimConnection:
    def __init__(self, *, inserted, prior_hash=None, intent_owner=None):
        self.inserted = inserted
        self.prior_hash = prior_hash
        self.intent_owner = intent_owner
        self.statements = []

    def execute(self, sql, params=None):
        normalized = " ".join(sql.split())
        self.statements.append((normalized, params))
        if "FROM inv.build_execution_intents" in normalized:
            return _One(self.intent_owner)
        if "INSERT INTO inv.idempotency" in normalized:
            return _One({"key": "claim"} if self.inserted else None)
        if "SELECT request_hash FROM inv.idempotency" in normalized:
            return _One({"request_hash": self.prior_hash} if self.prior_hash is not None else None)
        raise AssertionError(normalized)


def test_atomic_claim_uses_unique_ledger_and_redacted_audit(monkeypatch):
    events = []
    monkeypatch.setattr(
        adapter_module,
        "_audit_event",
        lambda _conn, tenant, run, kind, payload: events.append((tenant, run, kind, payload)),
    )
    conn = _ClaimConnection(inserted=True)
    _, request, plan, decision = _inputs()

    adapter_module._claim_build_dispatch(conn, request, plan, decision, "run-1", "c" * 64)

    assert "ON CONFLICT DO NOTHING RETURNING key" in conn.statements[0][0]
    assert "'build.dispatch'" in conn.statements[0][0]
    assert conn.statements[0][1][4].obj == {
        "state": "claimed",
        "bindingDigest": "c" * 64,
        "decisionId": decision["decisionId"],
    }
    assert events == [
        (
            TENANT,
            "run-1",
            "inv.build.dispatch_claimed",
            {
                "bindingDigest": "c" * 64,
                "resourceId": "resource-1",
                "leaseId": "lease-1",
            },
        )
    ]


def test_stale_intent_generation_is_audited_before_the_one_shot_ledger(monkeypatch):
    events = []
    monkeypatch.setattr(
        adapter_module,
        "_audit_event",
        lambda _conn, tenant, run, kind, payload: events.append((tenant, run, kind, payload)),
    )
    conn = _ClaimConnection(
        inserted=True,
        intent_owner={"status": "claimed", "attempt_count": 2},
    )
    _, request, plan, decision = _inputs()

    claimed = adapter_module._claim_build_dispatch(
        conn,
        request,
        plan,
        decision,
        "run-1",
        "c" * 64,
        intent_claim_fencing_token=1,
    )

    assert claimed is False
    assert not any("INSERT INTO inv.idempotency" in statement for statement, _ in conn.statements)
    assert events == [
        (
            TENANT,
            "run-1",
            "inv.build.dispatch_fenced",
            {
                "claimFencingToken": 1,
                "currentClaimFencingToken": 2,
                "currentIntentStatus": "claimed",
            },
        )
    ]


def test_atomic_claim_identity_is_policy_decision_only(monkeypatch):
    monkeypatch.setattr(adapter_module, "_audit_event", lambda *_args, **_kwargs: None)
    _, request, plan, decision = _inputs()
    first = _ClaimConnection(inserted=True)
    second = _ClaimConnection(inserted=True)
    second_plan = deepcopy(plan)
    second_plan["lease"]["leaseId"] = "lease-2"

    adapter_module._claim_build_dispatch(first, request, plan, decision, "run-1", "c" * 64)
    adapter_module._claim_build_dispatch(second, request, second_plan, decision, "run-2", "d" * 64)

    assert first.statements[0][1][2] == second.statements[0][1][2]
    assert first.statements[0][1][2] == action_digest({"decisionId": decision["decisionId"]})


@pytest.mark.parametrize("prior_hash", ["c" * 64, "d" * 64])
def test_atomic_claim_rejects_same_or_different_replay(monkeypatch, prior_hash):
    monkeypatch.setattr(
        adapter_module,
        "_audit_event",
        lambda *_args, **_kwargs: pytest.fail("replay must not emit a claim event"),
    )
    conn = _ClaimConnection(inserted=False, prior_hash=prior_hash)
    _, request, plan, decision = _inputs()

    with pytest.raises(DomainError, match="IDEM-0001"):
        adapter_module._claim_build_dispatch(conn, request, plan, decision, "run-1", "c" * 64)

    assert "FOR UPDATE" in conn.statements[1][0]


def test_quarantine_audit_is_redacted_and_persisted_after_cleanup(monkeypatch):
    events = []
    monkeypatch.setattr(
        adapter_module,
        "lock_run",
        lambda _conn, run, project: {"run_id": run, "project_id": project},
    )
    monkeypatch.setattr(
        adapter_module,
        "_audit_event",
        lambda _conn, tenant, run, kind, payload: events.append((tenant, run, kind, payload)),
    )
    _, request, plan, decision = _inputs()
    admitted = _AdmittedBuild(
        request=request,
        plan=plan,
        decision=decision,
        policy_version="s08-build-v1",
        run_id="run-1",
        evidence_id="evidence-1",
        actor_id="operator-1",
        leased_node_id="node-1",
        roof_binding_digest="b" * 64,
        binding_digest="c" * 64,
    )
    database = _Database()

    adapter_module._record_build_quarantine(database, request, admitted, "LEASE-0002")

    assert database.transaction_count == 1
    assert events == [
        (
            TENANT,
            "run-1",
            "inv.build.dispatch_quarantined",
            {
                "bindingDigest": "c" * 64,
                "leasedNodeId": "node-1",
                "reasonCode": "LEASE-0002",
            },
        )
    ]


def test_final_authority_drift_cancels_and_quarantines(monkeypatch):
    _patch_boundary(
        monkeypatch,
        finalize_error=DomainError("LEASE-0002", "Fence changed", 409),
    )
    database = _Database()
    transport = _Transport(database)

    with pytest.raises(DomainError, match="LEASE-0002"):
        _execute(BuildExecutionAdapter(database, transport))

    assert transport.calls == [
        "observe",
        "dispatch",
        "observe",
        ("cancel", "LEASE-0002"),
    ]


def test_final_builder_node_drift_cancels_and_quarantines(monkeypatch):
    _patch_boundary(monkeypatch)
    nodes = iter(("node-1", "node-2"))
    monkeypatch.setattr(
        adapter_module,
        "_lock_live_build_authority",
        lambda *_args, **_kwargs: next(nodes),
    )
    database = _Database()
    transport = _Transport(database)

    with pytest.raises(DomainError, match="NODE-0033"):
        _execute(BuildExecutionAdapter(database, transport))

    assert transport.calls == [
        "observe",
        "dispatch",
        "observe",
        ("cancel", "NODE-0033"),
    ]


def test_ambiguous_dispatch_failure_also_cancels_and_quarantines(monkeypatch):
    calls = _patch_boundary(monkeypatch)
    database = _Database()
    transport = _Transport(database, dispatch_error=RuntimeError("unknown side effect"))

    with pytest.raises(RuntimeError, match="unknown side effect"):
        _execute(BuildExecutionAdapter(database, transport))

    assert transport.calls == ["observe", "dispatch", ("cancel", "SYS-0001")]
    assert calls[-1][0] == "quarantine"


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt(), asyncio.CancelledError()])
def test_base_exception_dispatch_failure_still_cancels_and_quarantines(monkeypatch, interrupt):
    _patch_boundary(monkeypatch)
    database = _Database()
    transport = _Transport(database, dispatch_error=interrupt)

    with pytest.raises(type(interrupt)):
        _execute(BuildExecutionAdapter(database, transport))

    assert transport.calls == ["observe", "dispatch", ("cancel", "SYS-0001")]


def test_unverified_cancel_is_a_cleanup_failure(monkeypatch):
    _patch_boundary(monkeypatch)
    database = _Database()
    transport = _Transport(
        database,
        dispatch_error=RuntimeError("unknown side effect"),
        cleanup_error=RuntimeError("cancel unobserved"),
    )

    with pytest.raises(DomainError, match="VERIFY-0022"):
        _execute(BuildExecutionAdapter(database, transport))


def test_unpersisted_quarantine_audit_is_a_cleanup_failure(monkeypatch):
    _patch_boundary(monkeypatch)

    def fail_audit(*_args, **_kwargs):
        raise RuntimeError("audit failed")

    monkeypatch.setattr(
        adapter_module,
        "_record_build_quarantine",
        fail_audit,
    )
    database = _Database()
    transport = _Transport(database, dispatch_error=RuntimeError("ambiguous"))

    with pytest.raises(DomainError, match="VERIFY-0022"):
        _execute(BuildExecutionAdapter(database, transport))


def _channel():
    return {
        "tenant_id": UUID(TENANT),
        "node_id": "node-1",
        "recovery_epoch": UUID(EPOCH),
        "version": 1,
        "endpoint": "https://node.invalid:8443",
        "certificate_sha256": "c" * 64,
        "enabled": True,
        "current": True,
    }


_OPEN = object()


class _LeaseConnection:
    def __init__(self, lease, node, channel=_OPEN):
        self.lease = lease
        self.node = node
        self.channel = _channel() if channel is _OPEN else channel

    def execute(self, sql, _params=None):
        if "FROM inv.resource_leases" in sql:
            return _One(self.lease)
        if "FROM inv.nodes" in sql:
            return _One(self.node)
        if "FROM inv.node_channels" in sql:
            return _One(self.channel)
        raise AssertionError(sql)


class _One:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row

    def fetchall(self):
        return self.row


def _live_rows():
    lease = {
        "lease_id": "lease-1",
        "tenant_id": UUID(TENANT),
        "project_id": "project-1",
        "run_id": "run-1",
        "resource_id": "resource-1",
        "released_at": None,
        "expires_at": NOW + timedelta(seconds=10),
        "recovery_epoch": UUID(EPOCH),
        "fencing_token": 7,
    }
    node = {
        "status": "online",
        "recovery_epoch": UUID(EPOCH),
        "heartbeat_at": NOW - timedelta(seconds=1),
        "clock_skew_seconds": 0,
    }
    request = {"tenantId": TENANT, "projectId": "project-1"}
    plan = {
        "lease": {
            "leaseId": "lease-1",
            "resourceId": "resource-1",
            "fencingToken": f"{EPOCH}:7",
            "expiresAt": (NOW + timedelta(seconds=10)).isoformat(),
        }
    }
    return lease, node, request, plan


def _patch_locks(monkeypatch):
    monkeypatch.setattr(
        adapter_module,
        "lock_run",
        lambda _conn, run, project: {
            "run_id": run,
            "project_id": project,
            "state": "scheduled",
        },
    )
    monkeypatch.setattr(
        adapter_module,
        "lock_resources",
        lambda _conn, ids: {ids[0]: {"resource_id": ids[0], "node_id": "node-1"}},
    )


def test_live_build_authority_accepts_exact_fresh_online_lease(monkeypatch):
    _patch_locks(monkeypatch)
    lease, node, request, plan = _live_rows()
    assert (
        _lock_live_build_authority(
            _LeaseConnection(lease, node),
            request,
            plan,
            "run-1",
            database_recovery_epoch=EPOCH,
            now=NOW,
        )
        == "node-1"
    )


class _LockOrderConnection:
    def __init__(self, lease, node):
        self.lease = lease
        self.node = node
        self.statements = []

    def execute(self, sql, _params=None):
        normalized = " ".join(sql.split())
        self.statements.append(normalized)
        if "FROM inv.runs" in normalized:
            assert _params == ("run-1",)
            return _One(
                {
                    "run_id": "run-1",
                    "project_id": "project-1",
                    "state": "scheduled",
                }
            )
        if normalized == "SELECT resource_id,node_id FROM inv.resources WHERE resource_id=ANY(%s)":
            assert _params == (["resource-1"],)
            return _One([{"resource_id": "resource-1", "node_id": "node-1"}])
        if normalized == (
            'SELECT node_id FROM inv.nodes WHERE node_id=ANY(%s) '
            'ORDER BY node_id COLLATE "C" FOR UPDATE'
        ):
            assert _params == (["node-1"],)
            return _One([{"node_id": "node-1"}])
        if normalized == (
            'SELECT * FROM inv.resources WHERE resource_id=ANY(%s) '
            'ORDER BY resource_id COLLATE "C" FOR UPDATE'
        ):
            assert _params == (["resource-1"],)
            return _One([{"resource_id": "resource-1", "node_id": "node-1"}])
        if "FROM inv.resource_leases" in normalized:
            assert _params == ("lease-1", "run-1", "resource-1")
            return _One(self.lease)
        if "SELECT status,recovery_epoch,heartbeat_at,clock_skew_seconds" in normalized:
            return _One(self.node)
        if "FROM inv.node_channels" in normalized:
            return _One(_channel())
        raise AssertionError(normalized)


def test_live_build_authority_uses_run_node_resource_lease_lock_order():
    lease, node, request, plan = _live_rows()
    conn = _LockOrderConnection(lease, node)

    assert (
        _lock_live_build_authority(
            conn,
            request,
            plan,
            "run-1",
            database_recovery_epoch=EPOCH,
            now=NOW,
        )
        == "node-1"
    )
    assert len(conn.statements) == 7
    assert "FROM inv.runs" in conn.statements[0] and "FOR UPDATE" in conn.statements[0]
    assert "resource_id=ANY" in conn.statements[1]
    assert "FOR UPDATE" not in conn.statements[1]
    assert "FROM inv.nodes" in conn.statements[2] and "FOR UPDATE" in conn.statements[2]
    assert "FROM inv.resources" in conn.statements[3] and "FOR UPDATE" in conn.statements[3]
    assert "FROM inv.resource_leases" in conn.statements[4] and "FOR UPDATE" in conn.statements[4]
    assert "SELECT status,recovery_epoch,heartbeat_at,clock_skew_seconds" in conn.statements[5]
    assert "FROM inv.node_channels" in conn.statements[6] and "FOR SHARE" in conn.statements[6]


@pytest.mark.parametrize(
    "channel,retryable",
    [
        (None, False),
        ({"enabled": False}, False),
        ({"recovery_epoch": UUID("523e4567-e89b-12d3-a456-426614174000")}, False),
        ({"current": False}, True),
    ],
    ids=["missing", "revoked", "other-epoch", "expired"],
)
def test_live_build_authority_rejects_a_node_without_an_open_channel(monkeypatch, channel, retryable):
    _patch_locks(monkeypatch)
    lease, node, request, plan = _live_rows()
    row = None if channel is None else {**_channel(), **channel}
    with pytest.raises(DomainError, match="NODE-0033") as refused:
        _lock_live_build_authority(
            _LeaseConnection(lease, node, row),
            request,
            plan,
            "run-1",
            database_recovery_epoch=EPOCH,
            now=NOW,
        )
    assert refused.value.retryable is retryable


@pytest.mark.parametrize("state", ["planned", "cancelled", "failed", "succeeded", "recovering"])
def test_live_build_authority_rejects_non_dispatchable_run_states(monkeypatch, state):
    lease, node, request, plan = _live_rows()
    monkeypatch.setattr(
        adapter_module,
        "lock_run",
        lambda _conn, run, project: {
            "run_id": run,
            "project_id": project,
            "state": state,
        },
    )

    with pytest.raises(DomainError, match="RES-0005"):
        _lock_live_build_authority(
            _LeaseConnection(lease, node),
            request,
            plan,
            "run-1",
            database_recovery_epoch=EPOCH,
            now=NOW,
        )


def test_live_build_authority_rejects_exact_but_expired_database_lease(monkeypatch):
    _patch_locks(monkeypatch)
    lease, node, request, plan = _live_rows()
    lease["expires_at"] = NOW
    plan["lease"]["expiresAt"] = NOW.isoformat()

    with pytest.raises(DomainError, match="LEASE-0002"):
        _lock_live_build_authority(
            _LeaseConnection(lease, node),
            request,
            plan,
            "run-1",
            database_recovery_epoch=EPOCH,
            now=NOW,
        )


def test_live_build_authority_rejects_node_recovery_epoch_drift_independently(monkeypatch):
    _patch_locks(monkeypatch)
    lease, node, request, plan = _live_rows()
    node["recovery_epoch"] = UUID("523e4567-e89b-12d3-a456-426614174000")

    with pytest.raises(DomainError, match="NODE-0033"):
        _lock_live_build_authority(
            _LeaseConnection(lease, node),
            request,
            plan,
            "run-1",
            database_recovery_epoch=EPOCH,
            now=NOW,
        )


@pytest.mark.parametrize(
    "mutate,code",
    [
        (
            lambda lease, _node, _plan: lease.__setitem__(
                "tenant_id", UUID("323e4567-e89b-12d3-a456-426614174000")
            ),
            "LEASE-0002",
        ),
        (
            lambda lease, _node, _plan: lease.__setitem__("project_id", "project-2"),
            "LEASE-0002",
        ),
        (lambda lease, _node, _plan: lease.__setitem__("released_at", NOW), "LEASE-0002"),
        (lambda lease, _node, _plan: lease.__setitem__("expires_at", NOW), "LEASE-0002"),
        (
            lambda lease, _node, _plan: lease.__setitem__(
                "recovery_epoch", UUID("423e4567-e89b-12d3-a456-426614174000")
            ),
            "LEASE-0002",
        ),
        (
            lambda _lease, _node, plan: plan["lease"].__setitem__("fencingToken", f"{EPOCH}:8"),
            "LEASE-0002",
        ),
        (
            lambda _lease, _node, plan: plan["lease"].__setitem__(
                "expiresAt", (NOW + timedelta(seconds=11)).isoformat()
            ),
            "LEASE-0002",
        ),
        (lambda _lease, node, _plan: node.__setitem__("status", "draining"), "NODE-0033"),
        (
            lambda _lease, node, _plan: node.__setitem__(
                "recovery_epoch", UUID("523e4567-e89b-12d3-a456-426614174000")
            ),
            "NODE-0033",
        ),
        (
            lambda _lease, node, _plan: node.__setitem__(
                "heartbeat_at", NOW - timedelta(seconds=16)
            ),
            "RES-0003",
        ),
        (
            lambda _lease, node, _plan: node.__setitem__(
                "heartbeat_at", NOW + timedelta(microseconds=1)
            ),
            "RES-0003",
        ),
        (lambda _lease, node, _plan: node.__setitem__("clock_skew_seconds", 6), "RES-0003"),
        (lambda _lease, node, _plan: node.__setitem__("clock_skew_seconds", None), "RES-0003"),
    ],
)
def test_live_build_authority_rejects_lease_fence_drain_and_observation_drift(
    monkeypatch, mutate, code
):
    _patch_locks(monkeypatch)
    lease, node, request, plan = _live_rows()
    mutate(lease, node, plan)

    with pytest.raises(DomainError, match=code):
        _lock_live_build_authority(
            _LeaseConnection(lease, node),
            request,
            plan,
            "run-1",
            database_recovery_epoch=EPOCH,
            now=NOW,
        )
