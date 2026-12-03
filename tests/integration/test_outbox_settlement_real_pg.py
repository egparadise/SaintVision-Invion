"""Claim-fenced publisher settlements of core outbox rows on a real PostgreSQL.

``claim_pending_events`` gives every claimed row a fresh random token and stores
the lease it grants (0069), and returns an immutable ``PublishClaim`` handle per
attempt.  Takeover follows the lease stored with the current claim, never the
contender's own lease setting.  A settlement (``mark_published`` / ``mark_publish_failed``) must present the
row's current token and consumes it in the same UPDATE.  These tests show, on a
real database, that:

* a stale report -- success or failure, before or after a fresh claim, a
  duplicate callback, or one issued before an audited O6 requeue -- changes
  nothing;
* of concurrent reports carrying one token exactly one settles, and concurrent
  claims take disjoint rows with distinct tokens;
* genuine retries (each its own claim) still park after the budget with
  redacted error text;
* a rolled-back claim or settlement leaves the row exactly as it was;
* takeover eligibility follows the claimant's stored lease in both directions
  (a zero-lease contender cannot steal a long claim; a long-lease contender takes
  an expired short claim);
* a handle retained across a reused session keeps its own token, so its delayed
  report stays stale while a fresh claim settles;
* the 0069 checks and the downgrade guard hold.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import threading
import time
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from jwt_support import jwt_fixture
from saintvision.db.session import tenant_scope
from saintvision.errors import GRAPH_INVALID_TRANSITION, InvError
from saintvision.ids import new_id
from saintvision.services import evidence as evidence_service
from test_outbox_disposition_real_pg import _audit_rows_for_outbox, _seed_user

pytestmark = pytest.mark.postgres

NOW = dt.datetime(2026, 12, 3, 9, 0, 0, tzinfo=dt.timezone.utc)
SECRET_ERROR = (
    "broker refused: Authorization: Bearer eyJhbGciOi.settle-secret "
    "password=pg-broker-secret key=sk-SETTLEMENTSECRET0123456789"
)
SECRET_FRAGMENTS = ("eyJhbGciOi", "pg-broker-secret", "sk-SETTLEMENTSECRET")
UNCHANGED = ("status", "publish_attempts", "last_error", "published_at")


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
                    "SELECT status, publish_attempts, last_error, published_at, "
                    "publish_claim_id, publish_claimed_at, publish_claim_expires_at "
                    "FROM outbox_events WHERE outbox_id = :o"
                ),
                {"o": outbox_id},
            )
            .mappings()
            .one()
        )


def _claim(app_sessionmaker, tenant, *, lease_seconds: int | None = None) -> dict[str, str]:
    """Claim in its own committed transaction; return ``{outbox_id: token}``."""
    options = {} if lease_seconds is None else {"lease_seconds": lease_seconds}
    with app_sessionmaker() as session, session.begin(), tenant_scope(session, tenant):
        return {
            claim.outbox_id: claim.claim_id
            for claim in evidence_service.claim_pending_events(session, limit=50, **options)
        }


def _published(app_sessionmaker, tenant, outbox_id, claim_id, *, now=NOW) -> bool:
    with app_sessionmaker() as session, session.begin(), tenant_scope(session, tenant):
        return evidence_service.mark_published(session, outbox_id, claim_id=claim_id, now=now)


def _failed(app_sessionmaker, tenant, outbox_id, claim_id, *, error="down", max_attempts=10):
    with app_sessionmaker() as session, session.begin(), tenant_scope(session, tenant):
        return evidence_service.mark_publish_failed(
            session, outbox_id, claim_id=claim_id, error=error, max_attempts=max_attempts
        )


class _Rollback(Exception):
    """Raised inside a transaction block so that the block rolls back."""


def _settled_fields(row: dict) -> tuple:
    return tuple(row[key] for key in UNCHANGED)


# --- genuine retries --------------------------------------------------------


def test_genuine_retries_across_transactions_park_after_the_budget_with_redacted_errors(
    app_sessionmaker, owner_engine, two_tenants
):
    tenant, _ = two_tenants
    outbox_id = _enqueue(app_sessionmaker, tenant)
    tokens = []
    for attempt in (1, 2, 3):
        token = _claim(app_sessionmaker, tenant)[outbox_id]
        assert token not in tokens
        tokens.append(token)
        claimed = _stored(owner_engine, outbox_id)
        assert claimed["publish_claim_id"] == token and claimed["publish_claimed_at"] is not None
        assert _failed(
            app_sessionmaker,
            tenant,
            outbox_id,
            token,
            error=f"attempt {attempt}: {SECRET_ERROR}",
            max_attempts=3,
        )
        stored = _stored(owner_engine, outbox_id)
        expected = "pending" if attempt < 3 else "failed"
        assert (stored["status"], stored["publish_attempts"]) == (expected, attempt)
        assert (stored["publish_claim_id"], stored["publish_claimed_at"]) == (None, None)
        assert stored["publish_claim_expires_at"] is None
        assert stored["last_error"].startswith(f"attempt {attempt}: broker refused: [redacted]")
        assert not any(fragment in stored["last_error"] for fragment in SECRET_FRAGMENTS)
    assert outbox_id not in _claim(app_sessionmaker, tenant, lease_seconds=0)


# --- stale reports ------------------------------------------------------------


def test_stale_reports_before_a_fresh_claim_change_nothing(
    app_sessionmaker, owner_engine, two_tenants
):
    tenant, _ = two_tenants
    outbox_id = _enqueue(app_sessionmaker, tenant)
    first = _claim(app_sessionmaker, tenant)[outbox_id]
    assert _failed(app_sessionmaker, tenant, outbox_id, first, error="timeout")
    after_failure = _stored(owner_engine, outbox_id)
    assert _settled_fields(after_failure) == ("pending", 1, "timeout", None)

    # The token is consumed; nobody has claimed the row again yet.  A duplicate
    # failure callback and a late success for that attempt both change nothing.
    # max_attempts=1 would park the row at once if the failure were applied.
    assert not _failed(app_sessionmaker, tenant, outbox_id, first, max_attempts=1)
    assert not _published(app_sessionmaker, tenant, outbox_id, first)
    assert _stored(owner_engine, outbox_id) == after_failure

    second = _claim(app_sessionmaker, tenant)[outbox_id]
    assert second != first
    assert _published(app_sessionmaker, tenant, outbox_id, second)
    published = _stored(owner_engine, outbox_id)
    assert _settled_fields(published) == ("published", 2, "timeout", NOW)
    assert published["publish_claim_id"] is None

    # A duplicate success callback neither moves the time nor counts an attempt,
    # and a late failure for either attempt cannot unpublish the event.
    assert not _published(app_sessionmaker, tenant, outbox_id, second, now=NOW + dt.timedelta(1))
    assert not _failed(app_sessionmaker, tenant, outbox_id, second, max_attempts=1)
    assert not _failed(app_sessionmaker, tenant, outbox_id, first, max_attempts=1)
    assert _stored(owner_engine, outbox_id) == published


def test_stale_reports_after_a_fresh_claim_change_nothing_and_the_fresh_claim_settles(
    app_sessionmaker, owner_engine, two_tenants
):
    tenant, _ = two_tenants
    outbox_id = _enqueue(app_sessionmaker, tenant)
    first = _claim(app_sessionmaker, tenant, lease_seconds=1)[outbox_id]
    # Within the lease issued to the first claimant nobody else may take the row,
    # whatever lease the contender asks for.
    assert outbox_id not in _claim(app_sessionmaker, tenant)
    assert outbox_id not in _claim(app_sessionmaker, tenant, lease_seconds=0)
    # Once that lease has expired another publisher takes the row over, and the
    # new token makes the first one stale.
    time.sleep(1.2)
    second = _claim(app_sessionmaker, tenant)[outbox_id]
    assert second != first
    taken_over = _stored(owner_engine, outbox_id)
    assert taken_over["publish_claim_id"] == second

    assert not _published(app_sessionmaker, tenant, outbox_id, first)
    assert not _failed(app_sessionmaker, tenant, outbox_id, first, max_attempts=1)
    assert _stored(owner_engine, outbox_id) == taken_over

    assert _failed(app_sessionmaker, tenant, outbox_id, second, error="broker busy")
    assert _settled_fields(_stored(owner_engine, outbox_id)) == ("pending", 1, "broker busy", None)

    third = _claim(app_sessionmaker, tenant)[outbox_id]
    # A stale success from the first claim after the third claim still settles nothing.
    assert not _published(app_sessionmaker, tenant, outbox_id, first)
    assert not _published(app_sessionmaker, tenant, outbox_id, second)
    assert _published(app_sessionmaker, tenant, outbox_id, third)
    assert _settled_fields(_stored(owner_engine, outbox_id)) == (
        "published",
        2,
        "broker busy",
        NOW,
    )


def test_a_parked_row_refuses_stale_reports_and_requeue_invalidates_every_prior_claim(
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
    outbox_id = _enqueue(app_sessionmaker, tenant)
    tokens = []
    for attempt in range(10):
        token = _claim(app_sessionmaker, tenant)[outbox_id]
        tokens.append(token)
        assert _failed(app_sessionmaker, tenant, outbox_id, token, error=SECRET_ERROR)
    parked = _stored(owner_engine, outbox_id)
    assert (parked["status"], parked["publish_attempts"], parked["publish_claim_id"]) == (
        "failed",
        10,
        None,
    )

    with pytest.raises(InvError) as raised:
        _published(app_sessionmaker, tenant, outbox_id, tokens[-1])
    assert raised.value.code == GRAPH_INVALID_TRANSITION and raised.value.status == 409
    assert not _failed(app_sessionmaker, tenant, outbox_id, tokens[-1], error="again")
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
    assert (result.status, result.publish_attempts) == ("pending", 0)
    (audit,) = _audit_rows_for_outbox(owner_engine, tenant, outbox_id)
    assert audit["detail"]["previousPublishAttempts"] == 10
    assert audit["detail"]["previousStatus"] == "failed"
    requeued = _stored(owner_engine, outbox_id)
    assert _settled_fields(requeued) == ("pending", 0, None, None)
    assert (requeued["publish_claim_id"], requeued["publish_claimed_at"]) == (None, None)

    # Reports issued before the requeue -- success or failure, any earlier
    # attempt -- cannot settle the new episode or spend its budget.
    for token in (tokens[0], tokens[-1]):
        assert not _published(app_sessionmaker, tenant, outbox_id, token)
        assert not _failed(app_sessionmaker, tenant, outbox_id, token, max_attempts=1)
    assert _stored(owner_engine, outbox_id) == requeued

    fresh = _claim(app_sessionmaker, tenant)[outbox_id]
    assert fresh not in tokens
    assert not _published(app_sessionmaker, tenant, outbox_id, tokens[-1])
    assert _published(app_sessionmaker, tenant, outbox_id, fresh)
    assert _settled_fields(_stored(owner_engine, outbox_id))[:2] == ("published", 1)
    (audit_after,) = _audit_rows_for_outbox(owner_engine, tenant, outbox_id)
    assert audit_after == audit


# --- mixed leases -------------------------------------------------------------


def test_a_zero_lease_contender_cannot_take_over_a_long_claim(
    app_sessionmaker, owner_engine, two_tenants
):
    tenant, _ = two_tenants
    outbox_id = _enqueue(app_sessionmaker, tenant)
    long_claim = _claim(app_sessionmaker, tenant, lease_seconds=300)[outbox_id]
    held = _stored(owner_engine, outbox_id)
    assert held["publish_claim_expires_at"] - held["publish_claimed_at"] == dt.timedelta(
        seconds=300
    )
    # The contender's own (zero) lease does not shorten the claimant's.
    assert outbox_id not in _claim(app_sessionmaker, tenant, lease_seconds=0)
    assert outbox_id not in _claim(app_sessionmaker, tenant, lease_seconds=1)
    assert _stored(owner_engine, outbox_id) == held
    assert _published(app_sessionmaker, tenant, outbox_id, long_claim)
    assert _settled_fields(_stored(owner_engine, outbox_id)) == ("published", 1, None, NOW)


def test_a_long_lease_contender_takes_over_an_expired_short_claim(
    app_sessionmaker, owner_engine, two_tenants
):
    tenant, _ = two_tenants
    outbox_id = _enqueue(app_sessionmaker, tenant)
    short_claim = _claim(app_sessionmaker, tenant, lease_seconds=1)[outbox_id]
    # Before the short lease expires, a long-lease contender is refused too.
    assert outbox_id not in _claim(app_sessionmaker, tenant, lease_seconds=300)
    time.sleep(1.2)
    # After it, the contender takes the row although its own lease is 300 s: the
    # decision follows the claimant's stored expiry, not the contender's lease.
    long_claim = _claim(app_sessionmaker, tenant, lease_seconds=300)[outbox_id]
    assert long_claim != short_claim
    taken = _stored(owner_engine, outbox_id)
    assert taken["publish_claim_id"] == long_claim
    assert taken["publish_claim_expires_at"] - taken["publish_claimed_at"] == dt.timedelta(
        seconds=300
    )
    # The displaced claimant's delayed reports settle nothing.
    assert not _published(app_sessionmaker, tenant, outbox_id, short_claim)
    assert not _failed(app_sessionmaker, tenant, outbox_id, short_claim, max_attempts=1)
    assert _stored(owner_engine, outbox_id) == taken
    # And the new claim now holds the row against short-lease contenders.
    assert outbox_id not in _claim(app_sessionmaker, tenant, lease_seconds=0)
    assert _published(app_sessionmaker, tenant, outbox_id, long_claim)
    assert _settled_fields(_stored(owner_engine, outbox_id)) == ("published", 1, None, NOW)


# --- retained handles ---------------------------------------------------------


def test_a_handle_retained_across_a_reused_session_settles_only_its_own_attempt(
    app_sessionmaker, owner_engine, two_tenants
):
    from saintvision.db.models import OutboxEvent

    tenant, _ = two_tenants
    outbox_id = _enqueue(app_sessionmaker, tenant)
    with app_sessionmaker() as session:
        with session.begin(), tenant_scope(session, tenant):
            (first,) = evidence_service.claim_pending_events(session, lease_seconds=0)
        issued = (first.claim_id, first.claimed_at, first.claim_expires_at, first.delivery_no)
        assert first.delivery_no == 1 and first.event_type == "inv.run.succeeded"

        # The same session claims the row again once the first lease has expired.
        with session.begin(), tenant_scope(session, tenant):
            (second,) = evidence_service.claim_pending_events(session)
            # The session's own row object now carries the new token; the handle
            # retained from the first claim does not follow it.
            row = session.get(OutboxEvent, outbox_id)
            assert row.publish_claim_id == second.claim_id != first.claim_id
        assert (first.claim_id, first.claimed_at, first.claim_expires_at, first.delivery_no) == (
            issued
        )
        assert second.delivery_no == 1

        # A delayed report made with the retained first handle settles nothing.
        with session.begin(), tenant_scope(session, tenant):
            assert not evidence_service.mark_published(
                session, first.outbox_id, claim_id=first.claim_id, now=NOW
            )
            assert not evidence_service.mark_publish_failed(
                session, first.outbox_id, claim_id=first.claim_id, error="late", max_attempts=1
            )
        assert _settled_fields(_stored(owner_engine, outbox_id)) == ("pending", 0, None, None)

        # The fresh claim's failure settles, and a later claim gets attempt 2.
        with session.begin(), tenant_scope(session, tenant):
            assert evidence_service.mark_publish_failed(
                session, second.outbox_id, claim_id=second.claim_id, error="broker busy"
            )
        with session.begin(), tenant_scope(session, tenant):
            (third,) = evidence_service.claim_pending_events(session)
        assert third.delivery_no == 2 and second.delivery_no == 1
        assert first.claim_id == issued[0]

        # Delayed reports with either retained handle stay stale; the fresh one
        # publishes.
        with session.begin(), tenant_scope(session, tenant):
            assert not evidence_service.mark_published(
                session, second.outbox_id, claim_id=second.claim_id, now=NOW
            )
            assert not evidence_service.mark_published(
                session, first.outbox_id, claim_id=first.claim_id, now=NOW
            )
            assert evidence_service.mark_published(
                session, third.outbox_id, claim_id=third.claim_id, now=NOW
            )
    assert _settled_fields(_stored(owner_engine, outbox_id)) == (
        "published",
        2,
        "broker busy",
        NOW,
    )


# --- concurrency --------------------------------------------------------------


@pytest.mark.parametrize("late", ["published", "failed"])
def test_a_duplicate_report_waits_for_the_in_flight_settlement_then_changes_nothing(
    app_sessionmaker, owner_engine, two_tenants, late
):
    tenant, _ = two_tenants
    outbox_id = _enqueue(app_sessionmaker, tenant)
    token = _claim(app_sessionmaker, tenant)[outbox_id]
    started = threading.Event()

    def duplicate() -> bool:
        with app_sessionmaker() as session, session.begin(), tenant_scope(session, tenant):
            session.execute(text("SET LOCAL lock_timeout = '20s'"))
            started.set()
            if late == "published":
                return evidence_service.mark_published(
                    session, outbox_id, claim_id=token, now=NOW + dt.timedelta(minutes=1)
                )
            return evidence_service.mark_publish_failed(
                session, outbox_id, claim_id=token, error=SECRET_ERROR, max_attempts=1
            )

    with ThreadPoolExecutor(max_workers=1) as pool:
        with app_sessionmaker() as session, session.begin(), tenant_scope(session, tenant):
            assert evidence_service.mark_published(session, outbox_id, claim_id=token, now=NOW)
            pending = pool.submit(duplicate)
            assert started.wait(10)
            time.sleep(0.5)
            # The duplicate is blocked on the first settlement's row lock.
            assert not pending.done()
        assert pending.result(timeout=30) is False

    stored = _stored(owner_engine, outbox_id)
    assert _settled_fields(stored) == ("published", 1, None, NOW)
    assert stored["publish_claim_id"] is None


def test_concurrent_reports_with_one_token_settle_exactly_once(
    app_sessionmaker, owner_engine, two_tenants
):
    tenant, _ = two_tenants
    outbox_id = _enqueue(app_sessionmaker, tenant)
    token = _claim(app_sessionmaker, tenant)[outbox_id]
    barrier = threading.Barrier(4)

    def report(kind: str) -> tuple[str, bool]:
        with app_sessionmaker() as session, session.begin(), tenant_scope(session, tenant):
            session.execute(text("SET LOCAL lock_timeout = '20s'"))
            barrier.wait(10)
            if kind == "published":
                return kind, evidence_service.mark_published(
                    session, outbox_id, claim_id=token, now=NOW
                )
            return kind, evidence_service.mark_publish_failed(
                session, outbox_id, claim_id=token, error="down", max_attempts=10
            )

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(report, ["published", "failed", "published", "failed"], timeout=60))
    winners = [kind for kind, settled in results if settled]
    assert len(winners) == 1
    stored = _stored(owner_engine, outbox_id)
    assert stored["publish_attempts"] == 1 and stored["publish_claim_id"] is None
    assert stored["status"] == ("published" if winners == ["published"] else "pending")


def test_concurrent_claims_take_disjoint_rows_with_distinct_tokens(
    app_sessionmaker, owner_engine, two_tenants
):
    tenant, _ = two_tenants
    ours = {_enqueue(app_sessionmaker, tenant) for _ in range(6)}
    with app_sessionmaker() as first, first.begin(), tenant_scope(first, tenant):
        a = {
            r.outbox_id: r.claim_id
            for r in evidence_service.claim_pending_events(first, limit=3, lease_seconds=2)
        }
        # The first transaction still holds its rows: a second publisher skips
        # them instead of waiting or claiming them too.
        with app_sessionmaker() as second, second.begin(), tenant_scope(second, tenant):
            # Waiting here would wait on this very thread: fail instead of hanging.
            second.execute(text("SET LOCAL lock_timeout = '5s'"))
            b = {
                r.outbox_id: r.claim_id
                for r in evidence_service.claim_pending_events(second, limit=50, lease_seconds=2)
            }
    assert len(a) == 3 and len(b) == 3
    assert set(a) | set(b) == ours and not set(a) & set(b)
    assert len(set(a.values()) | set(b.values())) == 6
    for outbox_id, token in {**a, **b}.items():
        assert _stored(owner_engine, outbox_id)["publish_claim_id"] == token
    # Both committed: within the lease nobody else claims them.
    assert _claim(app_sessionmaker, tenant, lease_seconds=0).keys().isdisjoint(ours)

    # Threads racing for the same expired rows still split them.
    time.sleep(2.2)
    barrier = threading.Barrier(2)

    def racing_claim() -> dict[str, str]:
        with app_sessionmaker() as session, session.begin(), tenant_scope(session, tenant):
            session.execute(text("SET LOCAL lock_timeout = '20s'"))
            barrier.wait(10)
            claimed = {
                r.outbox_id: r.claim_id
                for r in evidence_service.claim_pending_events(session, limit=50, lease_seconds=0)
            }
            # Hold the locks so the racing claim runs while they are held.
            time.sleep(1.0)
            return claimed

    with ThreadPoolExecutor(max_workers=2) as pool:
        left, right = pool.map(lambda _: racing_claim(), range(2), timeout=60)
    assert not set(left) & set(right)
    assert set(left) | set(right) <= ours
    assert not (set(left.values()) | set(right.values())) & (set(a.values()) | set(b.values()))


# --- rollback -----------------------------------------------------------------


def test_a_rolled_back_claim_or_settlement_leaves_the_row_as_it_was(
    app_sessionmaker, owner_engine, two_tenants
):
    tenant, _ = two_tenants
    outbox_id = _enqueue(app_sessionmaker, tenant)
    before = _stored(owner_engine, outbox_id)

    # A claim whose transaction rolls back stores no token.
    seen = []
    with pytest.raises(_Rollback):
        with app_sessionmaker() as session, session.begin(), tenant_scope(session, tenant):
            (event,) = evidence_service.claim_pending_events(session)
            seen.append(event.claim_id)
            raise _Rollback
    (ghost,) = seen
    assert _stored(owner_engine, outbox_id) == before
    assert not _published(app_sessionmaker, tenant, outbox_id, ghost)
    assert _stored(owner_engine, outbox_id) == before

    # An expired claim (zero lease) may be taken over, yet its token still settles
    # until someone actually does.
    token = _claim(app_sessionmaker, tenant, lease_seconds=0)[outbox_id]
    claimed = _stored(owner_engine, outbox_id)

    # A settlement whose transaction rolls back neither records the outcome nor
    # consumes the token.
    for settle in (
        lambda s: evidence_service.mark_published(s, outbox_id, claim_id=token, now=NOW),
        lambda s: evidence_service.mark_publish_failed(
            s, outbox_id, claim_id=token, error=SECRET_ERROR, max_attempts=1
        ),
    ):
        with pytest.raises(_Rollback):
            with app_sessionmaker() as session, session.begin(), tenant_scope(session, tenant):
                assert settle(session)
                raise _Rollback
        assert _stored(owner_engine, outbox_id) == claimed

    # A takeover claim that rolls back leaves the current claim valid.
    with pytest.raises(_Rollback):
        with app_sessionmaker() as session, session.begin(), tenant_scope(session, tenant):
            (event,) = evidence_service.claim_pending_events(session)
            assert event.claim_id != token
            raise _Rollback
    assert _stored(owner_engine, outbox_id) == claimed

    # The retried callback with the surviving token settles normally.
    assert _published(app_sessionmaker, tenant, outbox_id, token)
    assert _settled_fields(_stored(owner_engine, outbox_id)) == ("published", 1, None, NOW)


# --- schema -------------------------------------------------------------------


@pytest.mark.parametrize(
    "assignment",
    [
        "status = 'failed', publish_claim_id = 'tok', publish_claimed_at = now(), "
        "publish_claim_expires_at = now()",
        "status = 'published', publish_claim_id = 'tok', publish_claimed_at = now(), "
        "publish_claim_expires_at = now()",
        "publish_claim_id = 'tok', publish_claimed_at = now()",
        "publish_claim_id = 'tok', publish_claim_expires_at = now()",
        "publish_claim_id = 'tok', publish_claimed_at = now(), "
        "publish_claim_expires_at = now() - interval '1 second'",
        "publish_claim_id = 'tok'",
        "publish_claimed_at = now()",
    ],
)
def test_the_0069_checks_refuse_an_incoherent_claim(
    app_sessionmaker, owner_engine, two_tenants, assignment
):
    tenant, _ = two_tenants
    outbox_id = _enqueue(app_sessionmaker, tenant)
    with pytest.raises(IntegrityError):
        with owner_engine.begin() as conn:
            conn.execute(
                text(f"UPDATE outbox_events SET {assignment} WHERE outbox_id = :o"),
                {"o": outbox_id},
            )
    assert _stored(owner_engine, outbox_id)["publish_claim_id"] is None


def test_the_0069_downgrade_refuses_while_a_claim_exists_and_otherwise_round_trips(
    app_sessionmaker, owner_engine, two_tenants, database_url, monkeypatch
):
    from alembic import command
    from alembic.config import Config

    tenant, _ = two_tenants
    held = _enqueue(app_sessionmaker, tenant)
    done = _enqueue(app_sessionmaker, tenant)
    tokens = _claim(app_sessionmaker, tenant)
    assert _published(app_sessionmaker, tenant, done, tokens[done])

    config = Config("alembic.ini")
    config.set_main_option("script_location", "migrations")
    monkeypatch.setenv("INV_DATABASE_URL", database_url)
    monkeypatch.setenv("INV_MIGRATION_DSN", database_url)

    def columns() -> set[str]:
        with owner_engine.connect() as conn:
            return set(
                conn.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_name = 'outbox_events' AND column_name LIKE 'publish_claim%'"
                    )
                ).scalars()
            )

    try:
        with pytest.raises(DBAPIError) as refused:
            command.downgrade(config, "0068_first_workspace_intent")
        assert refused.value.orig.sqlstate == "55006"  # object_in_use
        assert held in str(refused.value) and done not in str(refused.value)
        assert columns() == {"publish_claim_id", "publish_claimed_at", "publish_claim_expires_at"}
        assert _stored(owner_engine, held)["publish_claim_id"] == tokens[held]

        assert _failed(app_sessionmaker, tenant, held, tokens[held], error="released")
        with owner_engine.connect() as conn:
            before = conn.execute(
                text(
                    "SELECT outbox_id, status, publish_attempts, last_error, published_at "
                    "FROM outbox_events ORDER BY outbox_id"
                )
            ).all()
        command.downgrade(config, "0068_first_workspace_intent")
        assert columns() == set()
    finally:
        command.upgrade(config, "head")
    assert columns() == {"publish_claim_id", "publish_claimed_at", "publish_claim_expires_at"}
    with owner_engine.connect() as conn:
        after = conn.execute(
            text(
                "SELECT outbox_id, status, publish_attempts, last_error, published_at "
                "FROM outbox_events ORDER BY outbox_id"
            )
        ).all()
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            "0071_outbox_failure_journal"
        )
    assert after == before


def _downgrade_guard() -> str:
    import importlib.util
    from pathlib import Path

    path = Path(__file__).parents[2] / "migrations/versions/0069_outbox_publish_claims.py"
    spec = importlib.util.spec_from_file_location("outbox_claims_0069", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.DOWNGRADE_GUARD


def test_the_0069_downgrade_guard_fails_closed_for_a_role_under_row_security(
    app_sessionmaker, owner_engine, two_tenants
):
    """A role the table's forced RLS filters must not see "no claims" and pass."""
    tenant, _ = two_tenants
    held = _enqueue(app_sessionmaker, tenant)
    _claim(app_sessionmaker, tenant)
    guard = _downgrade_guard()

    # Without a tenant scope the application role sees no outbox row at all, so a
    # plain count would report zero claims.  The guard turns row_security off,
    # which makes PostgreSQL refuse the query instead.
    with app_sessionmaker() as session:
        with pytest.raises(DBAPIError) as refused:
            with session.begin():
                assert session.execute(
                    text("SELECT count(*) FROM outbox_events WHERE publish_claim_id IS NOT NULL")
                ).scalar_one() == 0
                session.execute(text(guard))
        assert refused.value.orig.sqlstate == "42501"
        assert "row-level security" in str(refused.value)

    # The owner sees the claim and is refused with its identity.
    with pytest.raises(DBAPIError) as owner_refused:
        with owner_engine.begin() as conn:
            conn.execute(text(guard))
    assert owner_refused.value.orig.sqlstate == "55006"
    assert held in str(owner_refused.value)
    assert _stored(owner_engine, held)["publish_claim_id"] is not None
