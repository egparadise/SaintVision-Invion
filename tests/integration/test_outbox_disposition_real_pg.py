"""Real PostgreSQL evidence for S04-DB O6 bounded idempotent audited outbox disposition."""

from __future__ import annotations

import datetime as dt
import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import text

from saintvision.db.session import tenant_scope
from saintvision.errors import (
    GRAPH_IDEMPOTENCY_CONFLICT,
    GRAPH_INVALID_TRANSITION,
    RES_LOCK_TIMEOUT,
    RES_OUTBOX_NOT_FOUND,
    InvError,
)
from saintvision.ids import new_id
from saintvision.services import evidence as evidence_service
from tools import dispose_outbox_events as cli


pytestmark = pytest.mark.postgres

NOW = dt.datetime(2026, 10, 1, 12, 0, 0, tzinfo=dt.timezone.utc)
USER_ID = "usr_01O6REALPGOPERATOR00000000"
TRACE_ID = "c" * 32


def _seed_failed_outbox_row(
    app_sessionmaker,
    tenant_id: uuid.UUID,
    *,
    payload_secret: str = "sensitive-payload-marker-01",
    error_secret: str = "broker-echoed-secret-01",
) -> tuple[str, str]:
    """Create a real failed outbox row via enqueue_event + 10 mark_publish_failed calls."""
    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, tenant_id):
                event_id = evidence_service.enqueue_event(
                    session,
                    tenant_id=tenant_id,
                    event_type="inv.run.completed",
                    aggregate_type="run",
                    aggregate_id=new_id("run"),
                    payload={"marker": payload_secret},
                    now=NOW - dt.timedelta(minutes=20),
                    trace_id=TRACE_ID,
                )
                outbox_id = session.execute(
                    text(
                        "SELECT outbox_id FROM outbox_events "
                        "WHERE tenant_id = :tenant AND event_id = :event_id"
                    ),
                    {"tenant": tenant_id, "event_id": event_id},
                ).scalar_one()
                for attempt in range(10):
                    evidence_service.mark_publish_failed(
                        session,
                        outbox_id,
                        error=f"attempt {attempt + 1}: {error_secret}",
                        max_attempts=10,
                    )
    return outbox_id, event_id


def _audit_rows_for_outbox(owner_engine, tenant_id: uuid.UUID, outbox_id: str) -> list[dict]:
    with owner_engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT event_id, action, outcome, actor_type, actor_id, target_type, target_id, detail "
                "FROM audit_events "
                "WHERE tenant_id = :tenant AND target_type = 'outbox_event' AND target_id = :outbox "
                "ORDER BY occurred_at, event_id"
            ),
            {"tenant": tenant_id, "outbox": outbox_id},
        ).mappings().all()
    return [dict(r) for r in rows]


def test_real_pg_requeue_is_idempotent_preserves_event_id_writes_one_audit_and_is_claimable(
    app_sessionmaker, owner_engine, two_tenants
):
    tenant_a, _ = two_tenants
    outbox_id, event_id = _seed_failed_outbox_row(app_sessionmaker, tenant_a)

    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, tenant_a):
                first = evidence_service.dispose_failed_outbox_event(
                    session,
                    tenant_id=tenant_a,
                    outbox_id=outbox_id,
                    disposition="requeue",
                    root_cause="broker outage resolved",
                    now=NOW,
                    actor_type="user",
                    actor_id=USER_ID,
                    trace_id=TRACE_ID,
                )

    assert first.replayed is False
    assert first.event_id == event_id
    assert first.status == "pending"
    assert first.publish_attempts == 0
    assert first.audit_action == "outbox.disposition.requeue"

    # Repeat call must replay without creating a second audit row.
    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, tenant_a):
                second = evidence_service.dispose_failed_outbox_event(
                    session,
                    tenant_id=tenant_a,
                    outbox_id=outbox_id,
                    disposition="requeue",
                    root_cause="broker outage resolved",
                    now=NOW + dt.timedelta(seconds=5),
                    actor_type="user",
                    actor_id=USER_ID,
                    trace_id=TRACE_ID,
                )

    assert second.replayed is True
    assert second.audit_event_id == first.audit_event_id
    assert second.event_id == event_id

    audits = _audit_rows_for_outbox(owner_engine, tenant_a, outbox_id)
    assert len(audits) == 1
    assert audits[0]["event_id"] == first.audit_event_id
    assert audits[0]["action"] == "outbox.disposition.requeue"
    assert audits[0]["outcome"] == "allow"
    assert audits[0]["detail"]["eventId"] == event_id
    assert audits[0]["detail"]["previousStatus"] == "failed"
    assert audits[0]["detail"]["newStatus"] == "pending"
    # Raw payload and last_error must never leak into audit detail or command receipt.
    serialized = json.dumps({"audit": audits[0]["detail"], "receipt": first.to_dict()})
    assert "sensitive-payload-marker-01" not in serialized
    assert "broker-echoed-secret-01" not in serialized

    # Verify the requeued row is claimable by claim_pending_events with the exact same event_id.
    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, tenant_a):
                claimed = evidence_service.claim_pending_events(session, limit=10)
    assert [row.outbox_id for row in claimed] == [outbox_id]
    assert claimed[0].event_id == event_id
    assert claimed[0].last_error is None


def test_real_pg_discard_keeps_row_parked_replays_idempotently_and_rejects_conflict(
    app_sessionmaker, owner_engine, two_tenants
):
    tenant_a, _ = two_tenants
    outbox_id, event_id = _seed_failed_outbox_row(app_sessionmaker, tenant_a)

    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, tenant_a):
                first = evidence_service.dispose_failed_outbox_event(
                    session,
                    tenant_id=tenant_a,
                    outbox_id=outbox_id,
                    disposition="discard",
                    root_cause="poisoned legacy payload removed",
                    now=NOW,
                    actor_type="user",
                    actor_id=USER_ID,
                    trace_id=TRACE_ID,
                )

    assert first.replayed is False
    assert first.status == "failed"
    assert first.event_id == event_id
    assert first.audit_action == "outbox.disposition.discard"

    # Repeat discard call is idempotent and does not write a second audit row.
    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, tenant_a):
                replay = evidence_service.dispose_failed_outbox_event(
                    session,
                    tenant_id=tenant_a,
                    outbox_id=outbox_id,
                    disposition="discard",
                    root_cause="poisoned legacy payload removed",
                    now=NOW + dt.timedelta(seconds=10),
                    actor_type="user",
                    actor_id=USER_ID,
                )
    assert replay.replayed is True
    assert replay.audit_event_id == first.audit_event_id

    # Conflicting disposition (requeue or different root_cause) is refused with 409.
    for disposition, cause in (
        ("requeue", "poisoned legacy payload removed"),
        ("discard", "different root cause"),
    ):
        with pytest.raises(InvError) as conflict:
            with app_sessionmaker() as session:
                with session.begin():
                    with tenant_scope(session, tenant_a):
                        evidence_service.dispose_failed_outbox_event(
                            session,
                            tenant_id=tenant_a,
                            outbox_id=outbox_id,
                            disposition=disposition,
                            root_cause=cause,
                            now=NOW + dt.timedelta(seconds=20),
                            actor_type="user",
                            actor_id=USER_ID,
                        )
        assert conflict.value.code == GRAPH_IDEMPOTENCY_CONFLICT
        assert conflict.value.status == 409

    # Discarded row stays unclaimable and has exactly one audit row.
    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, tenant_a):
                assert evidence_service.claim_pending_events(session, limit=10) == []

    audits = _audit_rows_for_outbox(owner_engine, tenant_a, outbox_id)
    assert len(audits) == 1
    assert audits[0]["action"] == "outbox.disposition.discard"
    assert audits[0]["detail"]["rootCause"] == "poisoned legacy payload removed"


def test_real_pg_lock_timeout_bounds_contention_and_concurrent_calls_write_one_audit(
    app_sessionmaker, owner_engine, two_tenants
):
    tenant_a, _ = two_tenants
    outbox_id, event_id = _seed_failed_outbox_row(app_sessionmaker, tenant_a)

    # Part 1: Hold row lock on connection 1; connection 2 must fail within 100ms lock_timeout.
    locked = threading.Event()
    release = threading.Event()
    holder_errors: list[BaseException] = []

    def hold_row_lock():
        try:
            with app_sessionmaker() as session:
                with session.begin():
                    with tenant_scope(session, tenant_a):
                        session.execute(
                            text(
                                "SELECT outbox_id FROM outbox_events "
                                "WHERE tenant_id = :tenant AND outbox_id = :outbox FOR UPDATE"
                            ),
                            {"tenant": tenant_a, "outbox": outbox_id},
                        ).scalar_one()
                        locked.set()
                        assert release.wait(timeout=10), "lock holder timed out"
        except BaseException as exc:  # noqa: BLE001
            holder_errors.append(exc)
            locked.set()

    holder = threading.Thread(target=hold_row_lock, daemon=True)
    holder.start()
    try:
        assert locked.wait(timeout=10)
        assert not holder_errors
        with pytest.raises(InvError) as lock_exc:
            with app_sessionmaker() as session:
                with session.begin():
                    with tenant_scope(session, tenant_a):
                        evidence_service.dispose_failed_outbox_event(
                            session,
                            tenant_id=tenant_a,
                            outbox_id=outbox_id,
                            disposition="requeue",
                            root_cause="bounded lock check",
                            now=NOW,
                            actor_type="user",
                            actor_id=USER_ID,
                            lock_timeout_ms=100,
                        )
        assert lock_exc.value.code == RES_LOCK_TIMEOUT
        assert lock_exc.value.status == 503
        assert lock_exc.value.retryable is True
    finally:
        release.set()
        holder.join(timeout=10)

    assert _audit_rows_for_outbox(owner_engine, tenant_a, outbox_id) == []

    # Part 2: Two concurrent disposition calls serialize cleanly and produce exactly 1 audit row.
    barrier = threading.Barrier(2)

    def run_concurrent():
        barrier.wait(timeout=10)
        with app_sessionmaker() as session:
            with session.begin():
                with tenant_scope(session, tenant_a):
                    return evidence_service.dispose_failed_outbox_event(
                        session,
                        tenant_id=tenant_a,
                        outbox_id=outbox_id,
                        disposition="requeue",
                        root_cause="concurrent operator retry",
                        now=NOW,
                        actor_type="user",
                        actor_id=USER_ID,
                        lock_timeout_ms=5000,
                    )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(run_concurrent)
        f2 = pool.submit(run_concurrent)
        r1, r2 = f1.result(timeout=15), f2.result(timeout=15)

    assert sorted([r1.replayed, r2.replayed]) == [False, True]
    assert r1.audit_event_id == r2.audit_event_id
    assert r1.event_id == r2.event_id == event_id
    audits = _audit_rows_for_outbox(owner_engine, tenant_a, outbox_id)
    assert len(audits) == 1
    assert audits[0]["event_id"] == r1.audit_event_id


def test_real_pg_audit_insert_failure_rolls_back_outbox_and_ledger(
    app_sessionmaker, owner_engine, two_tenants, monkeypatch
):
    tenant_a, _ = two_tenants
    outbox_id, _ = _seed_failed_outbox_row(app_sessionmaker, tenant_a)

    def fail_audit(*_a, **_kw):
        raise RuntimeError("simulated audit failure")

    monkeypatch.setattr(evidence_service, "record_event", fail_audit)
    with pytest.raises(RuntimeError, match="simulated audit failure"):
        with app_sessionmaker() as session:
            with session.begin():
                with tenant_scope(session, tenant_a):
                    evidence_service.dispose_failed_outbox_event(
                        session,
                        tenant_id=tenant_a,
                        outbox_id=outbox_id,
                        disposition="requeue",
                        root_cause="should rollback",
                        now=NOW,
                        actor_type="user",
                        actor_id=USER_ID,
                    )

    with owner_engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT status, publish_attempts FROM outbox_events "
                "WHERE tenant_id = :tenant AND outbox_id = :outbox"
            ),
            {"tenant": tenant_a, "outbox": outbox_id},
        ).one()
        ledger_count = conn.execute(
            text(
                "SELECT count(*) FROM idempotency_records "
                "WHERE tenant_id = :tenant AND endpoint = :endpoint"
            ),
            {"tenant": tenant_a, "endpoint": evidence_service.OUTBOX_DISPOSITION_ENDPOINT},
        ).scalar_one()
    assert row == ("failed", 10)
    assert ledger_count == 0
    assert _audit_rows_for_outbox(owner_engine, tenant_a, outbox_id) == []


def test_real_pg_tenant_rls_blocks_cross_tenant_disposition(
    app_sessionmaker, owner_engine, two_tenants
):
    tenant_a, tenant_b = two_tenants
    outbox_id, _ = _seed_failed_outbox_row(app_sessionmaker, tenant_a)

    with pytest.raises(InvError) as not_found:
        with app_sessionmaker() as session:
            with session.begin():
                with tenant_scope(session, tenant_b):
                    evidence_service.dispose_failed_outbox_event(
                        session,
                        tenant_id=tenant_b,
                        outbox_id=outbox_id,
                        disposition="requeue",
                        root_cause="cross-tenant probe",
                        now=NOW,
                        actor_type="user",
                        actor_id=USER_ID,
                    )
    assert not_found.value.code == RES_OUTBOX_NOT_FOUND
    assert not_found.value.status == 404
    assert _audit_rows_for_outbox(owner_engine, tenant_a, outbox_id) == []


def test_real_pg_cli_disposes_replays_and_distinguishes_t9_raw_sql_break_glass(
    app_engine, app_sessionmaker, owner_engine, two_tenants, tmp_path, monkeypatch, capsys
):
    tenant_a, _ = two_tenants
    audited_outbox_id, audited_event_id = _seed_failed_outbox_row(app_sessionmaker, tenant_a)
    raw_sql_outbox_id, _ = _seed_failed_outbox_row(app_sessionmaker, tenant_a)

    app_dsn = app_engine.url.render_as_string(hide_password=False)
    monkeypatch.setenv("INV_OUTBOX_DISPOSITION_DSN", app_dsn)

    receipt_1 = tmp_path / "cli-first.json"
    rc1 = cli.main(
        [
            "--tenant-id",
            str(tenant_a),
            "--outbox-id",
            audited_outbox_id,
            "--disposition",
            "requeue",
            "--root-cause",
            "cli loopback test",
            "--actor-type",
            "user",
            "--actor-id",
            USER_ID,
            "--now",
            NOW.isoformat(),
            "--output",
            str(receipt_1),
        ]
    )
    capsys.readouterr()
    assert rc1 == cli.EXIT_OK
    doc1 = json.loads(receipt_1.read_text(encoding="utf-8"))
    assert doc1["summary"] == {"requested": 1, "applied": 1, "replayed": 0, "failed": 0}
    assert doc1["results"][0]["eventId"] == audited_event_id
    assert doc1["results"][0]["status"] == "pending"
    assert doc1["results"][0]["replayed"] is False
    # Never leak DSN credentials, payload, or last_error into CLI receipt.
    raw_text = receipt_1.read_text(encoding="utf-8")
    assert "sensitive-payload-marker-01" not in raw_text
    assert "broker-echoed-secret-01" not in raw_text
    assert "postgresql" not in raw_text

    # Repeat CLI invocation replays cleanly with zero extra audit rows.
    receipt_2 = tmp_path / "cli-replay.json"
    rc2 = cli.main(
        [
            "--tenant-id",
            str(tenant_a),
            "--outbox-id",
            audited_outbox_id,
            "--disposition",
            "requeue",
            "--root-cause",
            "cli loopback test",
            "--actor-type",
            "user",
            "--actor-id",
            USER_ID,
            "--now",
            (NOW + dt.timedelta(seconds=5)).isoformat(),
            "--output",
            str(receipt_2),
        ]
    )
    capsys.readouterr()
    assert rc2 == cli.EXIT_OK
    doc2 = json.loads(receipt_2.read_text(encoding="utf-8"))
    assert doc2["summary"] == {"requested": 1, "applied": 0, "replayed": 1, "failed": 0}
    assert doc2["results"][0]["auditEventId"] == doc1["results"][0]["auditEventId"]
    assert len(_audit_rows_for_outbox(owner_engine, tenant_a, audited_outbox_id)) == 1

    # T9 control: raw SQL UPDATE bypasses lock/idempotency/audit seam -> 0 audit rows, CLI refuses it.
    with owner_engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE outbox_events SET status = 'pending', publish_attempts = 0 "
                "WHERE tenant_id = :tenant AND outbox_id = :outbox"
            ),
            {"tenant": tenant_a, "outbox": raw_sql_outbox_id},
        )
    assert _audit_rows_for_outbox(owner_engine, tenant_a, raw_sql_outbox_id) == []

    receipt_raw = tmp_path / "cli-raw-sql.json"
    rc_raw = cli.main(
        [
            "--tenant-id",
            str(tenant_a),
            "--outbox-id",
            raw_sql_outbox_id,
            "--disposition",
            "requeue",
            "--root-cause",
            "post-break-glass check",
            "--actor-type",
            "user",
            "--actor-id",
            USER_ID,
            "--now",
            NOW.isoformat(),
            "--output",
            str(receipt_raw),
        ]
    )
    capsys.readouterr()
    assert rc_raw == cli.EXIT_FAILURE
    doc_raw = json.loads(receipt_raw.read_text(encoding="utf-8"))
    assert doc_raw["results"][0]["errorCode"] == GRAPH_INVALID_TRANSITION
    assert _audit_rows_for_outbox(owner_engine, tenant_a, raw_sql_outbox_id) == []

    # CLI lock timeout returns EXIT_LOCK_TIMEOUT (3).
    locked_outbox_id, _ = _seed_failed_outbox_row(app_sessionmaker, tenant_a)
    locked = threading.Event()
    release = threading.Event()

    def hold():
        with app_sessionmaker() as session:
            with session.begin():
                with tenant_scope(session, tenant_a):
                    session.execute(
                        text(
                            "SELECT outbox_id FROM outbox_events "
                            "WHERE tenant_id = :tenant AND outbox_id = :outbox FOR UPDATE"
                        ),
                        {"tenant": tenant_a, "outbox": locked_outbox_id},
                    ).scalar_one()
                    locked.set()
                    release.wait(timeout=10)

    t = threading.Thread(target=hold, daemon=True)
    t.start()
    try:
        assert locked.wait(timeout=10)
        rc_lock = cli.main(
            [
                "--tenant-id",
                str(tenant_a),
                "--outbox-id",
                locked_outbox_id,
                "--disposition",
                "discard",
                "--root-cause",
                "lock contention test",
                "--actor-type",
                "user",
                "--actor-id",
                USER_ID,
                "--lock-timeout-ms",
                "100",
                "--now",
                NOW.isoformat(),
            ]
        )
        lock_out = json.loads(capsys.readouterr().out)
        assert rc_lock == cli.EXIT_LOCK_TIMEOUT
        assert lock_out["results"][0]["errorCode"] == RES_LOCK_TIMEOUT
    finally:
        release.set()
        t.join(timeout=10)
    assert _audit_rows_for_outbox(owner_engine, tenant_a, locked_outbox_id) == []
