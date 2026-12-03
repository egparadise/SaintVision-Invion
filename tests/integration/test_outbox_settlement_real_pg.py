"""Publisher settlements of core outbox rows against a real PostgreSQL.

A settlement (``mark_published`` / ``mark_publish_failed``) applies only to a
``pending`` row.  These tests show, on a real database, that genuine retries
across transactions still park after the budget with redacted error text, that
a late failure report cannot unpublish a delivered event (also while the
publishing transaction is still in flight), and that a parked row leaves
``failed`` only through the audited O6 disposition command.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import threading
import time
import uuid

import pytest
from sqlalchemy import text

from jwt_support import jwt_fixture
from saintvision.db.session import tenant_scope
from saintvision.errors import GRAPH_INVALID_TRANSITION, InvError
from saintvision.ids import new_id
from saintvision.services import evidence as evidence_service
from test_outbox_disposition_real_pg import (
    _audit_rows_for_outbox,
    _seed_failed_outbox_row,
    _seed_user,
)

pytestmark = pytest.mark.postgres

NOW = dt.datetime(2026, 12, 3, 9, 0, 0, tzinfo=dt.timezone.utc)
SECRET_ERROR = (
    "broker refused: Authorization: Bearer eyJhbGciOi.settle-secret "
    "password=pg-broker-secret key=sk-SETTLEMENTSECRET0123456789"
)
SECRET_FRAGMENTS = ("eyJhbGciOi", "pg-broker-secret", "sk-SETTLEMENTSECRET")


def _enqueue(app_sessionmaker, tenant_id: uuid.UUID) -> str:
    with app_sessionmaker() as session, session.begin(), tenant_scope(session, tenant_id):
        event_id = evidence_service.enqueue_event(
            session,
            tenant_id=tenant_id,
            event_type="inv.run.succeeded",
            aggregate_type="run",
            aggregate_id=new_id("run"),
            payload={"runId": "settlement"},
            now=NOW,
        )
        return session.execute(
            text("SELECT outbox_id FROM outbox_events WHERE event_id = :e"), {"e": event_id}
        ).scalar_one()


def _stored(owner_engine, outbox_id: str) -> dict:
    with owner_engine.connect() as conn:
        return dict(
            conn.execute(
                text(
                    "SELECT status, publish_attempts, last_error, published_at "
                    "FROM outbox_events WHERE outbox_id = :o"
                ),
                {"o": outbox_id},
            )
            .mappings()
            .one()
        )


def _claimed_ids(session) -> list[str]:
    return [row.outbox_id for row in evidence_service.claim_pending_events(session, limit=50)]


def test_genuine_retries_across_transactions_park_after_the_budget_with_redacted_errors(
    app_sessionmaker, owner_engine, two_tenants
):
    tenant, _ = two_tenants
    outbox_id = _enqueue(app_sessionmaker, tenant)
    for attempt in (1, 2, 3):
        with app_sessionmaker() as session, session.begin(), tenant_scope(session, tenant):
            assert outbox_id in _claimed_ids(session)
            assert evidence_service.mark_publish_failed(
                session, outbox_id, error=f"attempt {attempt}: {SECRET_ERROR}", max_attempts=3
            )
        stored = _stored(owner_engine, outbox_id)
        expected = "pending" if attempt < 3 else "failed"
        assert (stored["status"], stored["publish_attempts"]) == (expected, attempt)
        assert stored["last_error"].startswith(f"attempt {attempt}: broker refused: [redacted]")
        assert not any(fragment in stored["last_error"] for fragment in SECRET_FRAGMENTS)
    with app_sessionmaker() as session, session.begin(), tenant_scope(session, tenant):
        assert outbox_id not in _claimed_ids(session)


def test_a_late_failure_after_a_committed_publish_changes_nothing(
    app_sessionmaker, owner_engine, two_tenants
):
    tenant, _ = two_tenants
    outbox_id = _enqueue(app_sessionmaker, tenant)
    with app_sessionmaker() as session, session.begin(), tenant_scope(session, tenant):
        assert outbox_id in _claimed_ids(session)
        assert evidence_service.mark_published(session, outbox_id, now=NOW)
    published = _stored(owner_engine, outbox_id)
    assert (published["status"], published["publish_attempts"]) == ("published", 1)

    with app_sessionmaker() as session, session.begin(), tenant_scope(session, tenant):
        # max_attempts=1 would park the row at once if the report were applied.
        assert not evidence_service.mark_publish_failed(
            session, outbox_id, error=SECRET_ERROR, max_attempts=1
        )
        assert not evidence_service.mark_published(
            session, outbox_id, now=NOW + dt.timedelta(minutes=5)
        )
    assert _stored(owner_engine, outbox_id) == published
    assert published["last_error"] is None


def test_a_late_failure_waits_for_the_in_flight_publish_then_changes_nothing(
    app_sessionmaker, owner_engine, two_tenants
):
    tenant, _ = two_tenants
    outbox_id = _enqueue(app_sessionmaker, tenant)
    started = threading.Event()

    def late_failure() -> bool:
        with app_sessionmaker() as session, session.begin(), tenant_scope(session, tenant):
            session.execute(text("SET LOCAL lock_timeout = '20s'"))
            started.set()
            return evidence_service.mark_publish_failed(
                session, outbox_id, error=SECRET_ERROR, max_attempts=1
            )

    with ThreadPoolExecutor(max_workers=1) as pool:
        with app_sessionmaker() as session, session.begin(), tenant_scope(session, tenant):
            assert outbox_id in _claimed_ids(session)
            assert evidence_service.mark_published(session, outbox_id, now=NOW)
            session.flush()
            late = pool.submit(late_failure)
            assert started.wait(10)
            time.sleep(0.5)
            # The late report is blocked on the publisher's row lock.
            assert not late.done()
        assert late.result(timeout=30) is False

    stored = _stored(owner_engine, outbox_id)
    assert (stored["status"], stored["publish_attempts"], stored["last_error"]) == (
        "published",
        1,
        None,
    )


def test_a_parked_row_is_refused_by_the_publisher_until_the_audited_requeue(
    app_sessionmaker, owner_engine, two_tenants, tmp_path
):
    tenant, _ = two_tenants
    jwt = jwt_fixture(tmp_path, str(tenant))
    _seed_user(
        owner_engine,
        tenant_id=tenant,
        external_subject=jwt.subject("settle-admin"),
        grant_resources_manage=True,
    )
    outbox_id, event_id = _seed_failed_outbox_row(app_sessionmaker, tenant)
    parked = _stored(owner_engine, outbox_id)
    assert (parked["status"], parked["publish_attempts"]) == ("failed", 10)

    with pytest.raises(InvError) as raised:
        with app_sessionmaker() as session, session.begin(), tenant_scope(session, tenant):
            evidence_service.mark_published(session, outbox_id, now=NOW)
    assert raised.value.code == GRAPH_INVALID_TRANSITION and raised.value.status == 409
    with app_sessionmaker() as session, session.begin(), tenant_scope(session, tenant):
        assert not evidence_service.mark_publish_failed(session, outbox_id, error="again")
    assert _stored(owner_engine, outbox_id) == parked
    assert _audit_rows_for_outbox(owner_engine, tenant, outbox_id) == []

    with app_sessionmaker() as session, session.begin():
        result = evidence_service.dispose_failed_outbox_event_with_token(
            session,
            token_verifier=jwt.auth,
            bearer_token=jwt.token("settle-admin"),
            outbox_id=outbox_id,
            disposition="requeue",
            idempotency_key="settle-requeue-1",
            root_cause="broker credentials rotated",
            now=NOW,
        )
    assert (result.status, result.publish_attempts, result.event_id) == ("pending", 0, event_id)
    (audit,) = _audit_rows_for_outbox(owner_engine, tenant, outbox_id)
    assert audit["detail"]["previousPublishAttempts"] == 10
    assert audit["detail"]["previousStatus"] == "failed"

    with app_sessionmaker() as session, session.begin(), tenant_scope(session, tenant):
        assert outbox_id in _claimed_ids(session)
        assert evidence_service.mark_published(session, outbox_id, now=NOW)
    stored = _stored(owner_engine, outbox_id)
    assert (stored["status"], stored["publish_attempts"]) == ("published", 1)
