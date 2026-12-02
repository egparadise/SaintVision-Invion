"""Real PostgreSQL evidence for S04-DB O6 bounded idempotent audited outbox disposition.

Covers:
1. Trusted OIDC human operator authority (verified RS256 JWT + active user +
   ``inv.business_admin_grants`` ``resources.manage`` via ``public.business_admin_allowed``)
   independent of RLS row filtering and CLI inputs.
2. Trusted PostgreSQL system role authority (``current_user`` + owner role
   membership + DBA-configured ``pg_catalog.pg_db_role_setting`` tenant binding,
   immune to session-level ``SET LOCAL`` spoofing and refusing ``inv_app`` /
   unpinned / cross-tenant roles).
3. Multi-cycle failure episodes for both ``requeue -> re-fail -> requeue`` and
   ``requeue -> re-fail -> discard`` with terminal discard enforcement, late
   prior-cycle replay safety, preserved ``event_id``, and one audit row per
   decision.
4. Unconditional finite ``SET LOCAL lock_timeout`` contention handling,
   two-connection concurrent races (same decision key and competing keys),
   atomic rollback on audit insert failure, and T9 raw-SQL break-glass control.
"""

from __future__ import annotations

import datetime as dt
import json
import secrets
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from jwt_support import jwt_fixture
from saintvision.db.session import tenant_scope
from saintvision.errors import (
    AUTH_INVALID_CREDENTIAL,
    AUTH_PROJECT_SCOPE,
    AUTH_TENANT_SCOPE,
    GRAPH_IDEMPOTENCY_CONFLICT,
    GRAPH_INVALID_TRANSITION,
    RES_LOCK_TIMEOUT,
    RES_OUTBOX_NOT_FOUND,
    InvError,
)
from saintvision.identity.oidc import OidcPrincipalVerifier
from saintvision.ids import new_id
from saintvision.services import evidence as evidence_service
from tools import dispose_outbox_events as cli


pytestmark = pytest.mark.postgres

NOW = dt.datetime(2026, 10, 1, 12, 0, 0, tzinfo=dt.timezone.utc)
TRACE_ID = "c" * 32


def _seed_user(
    owner_engine,
    *,
    tenant_id: uuid.UUID,
    external_subject: str,
    status: str = "active",
    grant_resources_manage: bool | None = None,
) -> str:
    user_id = new_id("user")
    with owner_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO public.users(user_id, tenant_id, external_subject, display_name, status, created_at, updated_at, version) "
                "VALUES (:user_id, :tenant, :subject, 'O6 Operator', :status, :now, :now, 1)"
            ),
            {
                "user_id": user_id,
                "tenant": tenant_id,
                "subject": external_subject,
                "status": status,
                "now": NOW,
            },
        )
        if grant_resources_manage is not None:
            conn.execute(
                text(
                    "INSERT INTO inv.business_admin_grants(tenant_id, user_id, permission, enabled) "
                    "VALUES (:tenant, :user_id, 'resources.manage', :enabled)"
                ),
                {
                    "tenant": tenant_id,
                    "user_id": user_id,
                    "enabled": grant_resources_manage,
                },
            )
    return user_id


def _exhaust_publish_retries(
    app_sessionmaker,
    tenant_id: uuid.UUID,
    outbox_id: str,
    *,
    error_secret: str = "broker-echoed-secret-01",
) -> None:
    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, tenant_id):
                claimed = evidence_service.claim_pending_events(session, limit=20)
                assert any(row.outbox_id == outbox_id for row in claimed)
                for attempt in range(10):
                    evidence_service.mark_publish_failed(
                        session,
                        outbox_id,
                        error=f"attempt {attempt + 1}: {error_secret}",
                        max_attempts=10,
                    )


def _seed_failed_outbox_row(
    app_sessionmaker,
    tenant_id: uuid.UUID,
    *,
    payload_secret: str = "sensitive-payload-marker-01",
    error_secret: str = "broker-echoed-secret-01",
) -> tuple[str, str]:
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
    _exhaust_publish_retries(app_sessionmaker, tenant_id, outbox_id, error_secret=error_secret)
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


def _oidc_authority_for(
    jwt_bundle, app_sessionmaker, *, subject: str
) -> evidence_service.OutboxDispositionAuthority:
    verifier = OidcPrincipalVerifier(jwt_bundle.auth, app_sessionmaker)
    principal = verifier.verify(jwt_bundle.token(subject))
    return evidence_service.authorize_user_outbox_disposition(principal)


def _configure_oidc_env(monkeypatch, jwt_bundle, *, token: str, app_dsn: str) -> None:
    monkeypatch.setenv("INV_OUTBOX_DISPOSITION_DSN", app_dsn)
    monkeypatch.setenv("INV_OUTBOX_DISPOSITION_TOKEN", token)
    monkeypatch.setenv("INV_OIDC_TENANT_ID", str(jwt_bundle.tenant))
    monkeypatch.setenv("INV_OIDC_ISSUER", jwt_bundle.issuer)
    monkeypatch.setenv("INV_OIDC_AUDIENCE", jwt_bundle.audience)
    monkeypatch.setenv("INV_OIDC_CLIENT_IDS", "synthetic-web")
    monkeypatch.setenv("INV_OIDC_JWKS_FILE", str(jwt_bundle.path))


def test_real_pg_oidc_operator_authorization_independent_of_rls_and_cli_inputs(
    app_engine, app_sessionmaker, owner_engine, two_tenants, tmp_path, monkeypatch, capsys
):
    tenant_a, tenant_b = two_tenants
    outbox_a, event_a = _seed_failed_outbox_row(app_sessionmaker, tenant_a)
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    jwt_a = jwt_fixture(tmp_path / "a", str(tenant_a))
    jwt_b = jwt_fixture(tmp_path / "b", str(tenant_b))
    app_dsn = app_engine.url.render_as_string(hide_password=False)

    # Four users in Tenant A: only active admin with enabled resources.manage is allowed.
    non_admin_id = _seed_user(
        owner_engine, tenant_id=tenant_a, external_subject=jwt_a.subject("non-admin"), grant_resources_manage=None
    )
    suspended_admin_id = _seed_user(
        owner_engine,
        tenant_id=tenant_a,
        external_subject=jwt_a.subject("suspended-admin"),
        status="suspended",
        grant_resources_manage=True,
    )
    disabled_grant_id = _seed_user(
        owner_engine,
        tenant_id=tenant_a,
        external_subject=jwt_a.subject("disabled-admin"),
        grant_resources_manage=False,
    )
    active_admin_id = _seed_user(
        owner_engine,
        tenant_id=tenant_a,
        external_subject=jwt_a.subject("active-admin"),
        grant_resources_manage=True,
    )
    # Active admin in Tenant B: cannot reach Tenant A's row or spoof Tenant A's scope.
    _seed_user(
        owner_engine,
        tenant_id=tenant_b,
        external_subject=jwt_b.subject("tenant-b-admin"),
        grant_resources_manage=True,
    )
    assert len({non_admin_id, suspended_admin_id, disabled_grant_id, active_admin_id}) == 4

    # 1. Authenticated non-admin in Tenant A (passes RLS!) is refused by business_admin_allowed.
    _configure_oidc_env(monkeypatch, jwt_a, token=jwt_a.token("non-admin"), app_dsn=app_dsn)
    rc_non_admin = cli.main(
        ["--outbox-id", outbox_a, "--disposition", "requeue", "--idempotency-key", "dec-non-admin", "--now", NOW.isoformat()]
    )
    out_non_admin = json.loads(capsys.readouterr().out)
    assert rc_non_admin == cli.EXIT_UNAUTHORIZED
    assert out_non_admin["results"][0]["errorCode"] == AUTH_PROJECT_SCOPE

    # 2. Suspended admin with enabled grant is refused at OIDC principal verification.
    _configure_oidc_env(monkeypatch, jwt_a, token=jwt_a.token("suspended-admin"), app_dsn=app_dsn)
    rc_suspended = cli.main(
        ["--outbox-id", outbox_a, "--disposition", "requeue", "--idempotency-key", "dec-susp", "--now", NOW.isoformat()]
    )
    out_suspended = json.loads(capsys.readouterr().out)
    assert rc_suspended == cli.EXIT_UNAUTHORIZED
    assert out_suspended["errorCode"] == AUTH_INVALID_CREDENTIAL

    # 3. Active user with disabled resources.manage grant is refused by business_admin_allowed.
    _configure_oidc_env(monkeypatch, jwt_a, token=jwt_a.token("disabled-admin"), app_dsn=app_dsn)
    rc_disabled = cli.main(
        ["--outbox-id", outbox_a, "--disposition", "requeue", "--idempotency-key", "dec-dis", "--now", NOW.isoformat()]
    )
    out_disabled = json.loads(capsys.readouterr().out)
    assert rc_disabled == cli.EXIT_UNAUTHORIZED
    assert out_disabled["results"][0]["errorCode"] == AUTH_PROJECT_SCOPE

    # 4. Tenant B admin cannot access Tenant A's outbox row (bound strictly to Tenant B token).
    _configure_oidc_env(monkeypatch, jwt_b, token=jwt_b.token("tenant-b-admin"), app_dsn=app_dsn)
    rc_other_tenant = cli.main(
        ["--outbox-id", outbox_a, "--disposition", "requeue", "--idempotency-key", "dec-b", "--now", NOW.isoformat()]
    )
    out_other = json.loads(capsys.readouterr().out)
    assert rc_other_tenant == cli.EXIT_FAILURE
    assert out_other["tenantId"] == str(tenant_b)
    assert out_other["results"][0]["errorCode"] == RES_OUTBOX_NOT_FOUND
    assert _audit_rows_for_outbox(owner_engine, tenant_a, outbox_a) == []

    # 5. Active Tenant A admin succeeds; tenant & actor come exclusively from verified OIDC + DB.
    bearer_token = jwt_a.token("active-admin")
    raw_decision_key = "operator-ticket-secret-key-01"
    _configure_oidc_env(monkeypatch, jwt_a, token=bearer_token, app_dsn=app_dsn)
    receipt_path = tmp_path / "oidc-ok.json"
    rc_ok = cli.main(
        [
            "--outbox-id",
            outbox_a,
            "--disposition",
            "requeue",
            "--idempotency-key",
            raw_decision_key,
            "--root-cause",
            "broker restored",
            "--now",
            NOW.isoformat(),
            "--output",
            str(receipt_path),
        ]
    )
    capsys.readouterr()
    assert rc_ok == cli.EXIT_OK
    receipt_text = receipt_path.read_text(encoding="utf-8")
    receipt = json.loads(receipt_text)
    assert receipt["tenantId"] == str(tenant_a)
    assert receipt["actorType"] == "user"
    assert receipt["actorId"] == active_admin_id
    assert receipt["authoritySource"] == "oidc_principal"
    assert receipt["results"][0]["eventId"] == event_a
    assert receipt["results"][0]["status"] == "pending"
    assert bearer_token not in receipt_text
    assert raw_decision_key not in receipt_text
    assert "sensitive-payload-marker-01" not in receipt_text
    assert "broker-echoed-secret-01" not in receipt_text
    assert "postgresql" not in receipt_text

    audits = _audit_rows_for_outbox(owner_engine, tenant_a, outbox_a)
    assert len(audits) == 1
    assert audits[0]["actor_type"] == "user"
    assert audits[0]["actor_id"] == active_admin_id
    assert audits[0]["action"] == "outbox.disposition.requeue"
    assert raw_decision_key not in json.dumps(audits[0]["detail"])


def test_real_pg_system_role_authority_is_db_bound_and_cannot_be_spoofed(
    app_engine, app_sessionmaker, owner_engine, database_url, two_tenants, monkeypatch, capsys
):
    tenant_a, tenant_b = two_tenants
    outbox_a, event_a = _seed_failed_outbox_row(app_sessionmaker, tenant_a)
    outbox_b, _ = _seed_failed_outbox_row(app_sessionmaker, tenant_b)

    # 1. inv_app MUST be refused on --auth-mode system.
    app_dsn = app_engine.url.render_as_string(hide_password=False)
    monkeypatch.setenv("INV_OUTBOX_DISPOSITION_DSN", app_dsn)
    rc_app_sys = cli.main(
        [
            "--auth-mode",
            "system",
            "--outbox-id",
            outbox_a,
            "--disposition",
            "requeue",
            "--idempotency-key",
            "sys-inv-app",
            "--now",
            NOW.isoformat(),
        ]
    )
    out_app_sys = json.loads(capsys.readouterr().out)
    assert rc_app_sys == cli.EXIT_UNAUTHORIZED
    assert out_app_sys["errorCode"] == AUTH_PROJECT_SCOPE

    # Create two real DB login roles: one DBA-pinned to tenant_a, one unpinned.
    sys_role_a = "inv_o6_sys_" + uuid.uuid4().hex[:10]
    sys_role_unpinned = "inv_o6_unp_" + uuid.uuid4().hex[:10]
    pw_a = secrets.token_hex(16)
    pw_unpinned = secrets.token_hex(16)
    base_url = make_url(database_url)
    owner_user = base_url.username
    dbname = base_url.database

    with owner_engine.begin() as conn:
        conn.execute(text(f"CREATE ROLE \"{sys_role_a}\" LOGIN PASSWORD '{pw_a}'"))
        conn.execute(text(f'GRANT inv_app, "{owner_user}" TO "{sys_role_a}"'))
        conn.execute(text(f'GRANT CONNECT ON DATABASE "{dbname}" TO "{sys_role_a}"'))
        conn.execute(
            text(
                f'ALTER ROLE "{sys_role_a}" SET '
                f"{evidence_service.OUTBOX_SYSTEM_TENANT_ROLE_SETTING} = '{tenant_a}'"
            )
        )
        conn.execute(text(f"CREATE ROLE \"{sys_role_unpinned}\" LOGIN PASSWORD '{pw_unpinned}'"))
        conn.execute(text(f'GRANT inv_app, "{owner_user}" TO "{sys_role_unpinned}"'))
        conn.execute(text(f'GRANT CONNECT ON DATABASE "{dbname}" TO "{sys_role_unpinned}"'))

    dsn_a = base_url.set(username=sys_role_a, password=pw_a).render_as_string(hide_password=False)
    dsn_unpinned = base_url.set(username=sys_role_unpinned, password=pw_unpinned).render_as_string(hide_password=False)
    sys_engine_a = create_engine(dsn_a, future=True)
    try:
        # 2. Unpinned owner-member role is refused fail-closed (no tenant binding).
        monkeypatch.setenv("INV_OUTBOX_DISPOSITION_DSN", dsn_unpinned)
        rc_unpinned = cli.main(
            [
                "--auth-mode",
                "system",
                "--outbox-id",
                outbox_a,
                "--disposition",
                "requeue",
                "--idempotency-key",
                "sys-unpinned",
                "--now",
                NOW.isoformat(),
            ]
        )
        out_unpinned = json.loads(capsys.readouterr().out)
        assert rc_unpinned == cli.EXIT_UNAUTHORIZED
        assert out_unpinned["errorCode"] == AUTH_TENANT_SCOPE

        # 3. Role pinned to tenant_a cannot spoof tenant_b even via SET LOCAL + forged authority.
        sys_factory_a = sessionmaker(bind=sys_engine_a, expire_on_commit=False, future=True)
        forged_b_authority = evidence_service.OutboxDispositionAuthority(
            tenant_id=tenant_b,
            actor_type="system",
            actor_id=f"db-role:{sys_role_a}",
            authority_source="pg_role_binding",
        )
        with pytest.raises(InvError) as spoof_exc:
            with sys_factory_a() as session:
                with session.begin():
                    with tenant_scope(session, tenant_b):
                        session.execute(
                            text(
                                f"SET LOCAL {evidence_service.OUTBOX_SYSTEM_TENANT_ROLE_SETTING} = '{tenant_b}'"
                            )
                        )
                        evidence_service.dispose_failed_outbox_event(
                            session,
                            authority=forged_b_authority,
                            outbox_id=outbox_b,
                            disposition="requeue",
                            idempotency_key="sys-spoof-b",
                            now=NOW,
                        )
        assert spoof_exc.value.code == AUTH_TENANT_SCOPE
        assert spoof_exc.value.status == 403
        assert _audit_rows_for_outbox(owner_engine, tenant_b, outbox_b) == []

        # 4. Role pinned to tenant_a succeeds on tenant_a via CLI --auth-mode system.
        monkeypatch.setenv("INV_OUTBOX_DISPOSITION_DSN", dsn_a)
        rc_sys_ok = cli.main(
            [
                "--auth-mode",
                "system",
                "--outbox-id",
                outbox_a,
                "--disposition",
                "requeue",
                "--idempotency-key",
                "sys-ok-a",
                "--root-cause",
                "automated broker recovery",
                "--now",
                NOW.isoformat(),
            ]
        )
        out_sys_ok = json.loads(capsys.readouterr().out)
        assert rc_sys_ok == cli.EXIT_OK, out_sys_ok
        assert out_sys_ok["tenantId"] == str(tenant_a)
        assert out_sys_ok["actorType"] == "system"
        assert out_sys_ok["actorId"] == f"db-role:{sys_role_a}"
        assert out_sys_ok["results"][0]["eventId"] == event_a

        audits = _audit_rows_for_outbox(owner_engine, tenant_a, outbox_a)
        assert len(audits) == 1
        assert audits[0]["actor_type"] == "system"
        assert audits[0]["actor_id"] == f"db-role:{sys_role_a}"
    finally:
        sys_engine_a.dispose()
        with owner_engine.begin() as conn:
            conn.execute(text(f'REVOKE ALL ON DATABASE "{dbname}" FROM "{sys_role_a}", "{sys_role_unpinned}"'))
            conn.execute(text(f'DROP ROLE IF EXISTS "{sys_role_a}"'))
            conn.execute(text(f'DROP ROLE IF EXISTS "{sys_role_unpinned}"'))


def test_real_pg_multi_cycle_requeue_then_requeue_and_requeue_then_discard(
    app_sessionmaker, owner_engine, two_tenants, tmp_path
):
    tenant_a, _ = two_tenants
    jwt_a = jwt_fixture(tmp_path, str(tenant_a))
    _seed_user(
        owner_engine,
        tenant_id=tenant_a,
        external_subject=jwt_a.subject("cycle-admin"),
        grant_resources_manage=True,
    )
    authority = _oidc_authority_for(jwt_a, app_sessionmaker, subject="cycle-admin")

    # --- Path A: Cycle 1 requeue -> publisher exhausts 10 retries again -> Cycle 2 requeue ---
    outbox_r, event_r = _seed_failed_outbox_row(app_sessionmaker, tenant_a)

    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, tenant_a):
                c1 = evidence_service.dispose_failed_outbox_event(
                    session,
                    authority=authority,
                    outbox_id=outbox_r,
                    disposition="requeue",
                    idempotency_key="cycle-r-1",
                    root_cause="outage 1 resolved",
                    now=NOW,
                )
    assert c1.disposition_cycle == 1 and c1.replayed is False and c1.event_id == event_r

    # Retry of Cycle 1 replays cleanly with 0 extra audit rows.
    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, tenant_a):
                c1_retry = evidence_service.dispose_failed_outbox_event(
                    session,
                    authority=authority,
                    outbox_id=outbox_r,
                    disposition="requeue",
                    idempotency_key="cycle-r-1",
                    root_cause="outage 1 resolved",
                    now=NOW + dt.timedelta(seconds=5),
                )
    assert c1_retry.replayed is True and c1_retry.audit_event_id == c1.audit_event_id
    assert len(_audit_rows_for_outbox(owner_engine, tenant_a, outbox_r)) == 1

    # Publisher claims the requeued row and exhausts all 10 retries AGAIN -> genuine Cycle 2 failure.
    _exhaust_publish_retries(app_sessionmaker, tenant_a, outbox_r, error_secret="cycle2-err")

    # Stale retry of Cycle 1 key replays Cycle 1 without touching Cycle 2's failed row!
    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, tenant_a):
                c1_stale = evidence_service.dispose_failed_outbox_event(
                    session,
                    authority=authority,
                    outbox_id=outbox_r,
                    disposition="requeue",
                    idempotency_key="cycle-r-1",
                    root_cause="outage 1 resolved",
                    now=NOW + dt.timedelta(minutes=5),
                )
    assert c1_stale.replayed is True and c1_stale.disposition_cycle == 1 and c1_stale.status == "failed"
    assert len(_audit_rows_for_outbox(owner_engine, tenant_a, outbox_r)) == 1

    # Cycle 2 requeue with a new decision key succeeds, preserving event_id and writing 2nd audit row.
    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, tenant_a):
                c2 = evidence_service.dispose_failed_outbox_event(
                    session,
                    authority=authority,
                    outbox_id=outbox_r,
                    disposition="requeue",
                    idempotency_key="cycle-r-2",
                    root_cause="outage 2 resolved",
                    now=NOW + dt.timedelta(minutes=6),
                )
    assert c2.disposition_cycle == 2 and c2.replayed is False
    assert c2.event_id == event_r and c2.status == "pending" and c2.publish_attempts == 0
    assert c2.audit_event_id != c1.audit_event_id

    # Repeat Cycle 2 requeue replays without creating a 3rd audit row.
    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, tenant_a):
                c2_retry = evidence_service.dispose_failed_outbox_event(
                    session,
                    authority=authority,
                    outbox_id=outbox_r,
                    disposition="requeue",
                    idempotency_key="cycle-r-2",
                    root_cause="outage 2 resolved",
                    now=NOW + dt.timedelta(minutes=7),
                )
    assert c2_retry.replayed is True and c2_retry.audit_event_id == c2.audit_event_id

    audits_r = _audit_rows_for_outbox(owner_engine, tenant_a, outbox_r)
    assert len(audits_r) == 2
    assert [a["detail"]["dispositionCycle"] for a in audits_r] == [1, 2]
    assert [a["action"] for a in audits_r] == ["outbox.disposition.requeue", "outbox.disposition.requeue"]

    # Publisher claims Cycle 2 requeued row with exact same event_id and publishes it.
    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, tenant_a):
                claimed = evidence_service.claim_pending_events(session, limit=10)
                assert [r.outbox_id for r in claimed] == [outbox_r]
                assert claimed[0].event_id == event_r
                evidence_service.mark_published(session, outbox_r, now=NOW + dt.timedelta(minutes=8))

    # --- Path B: Cycle 1 requeue -> publisher exhausts 10 retries again -> Cycle 2 discard (terminal) ---
    outbox_d, event_d = _seed_failed_outbox_row(app_sessionmaker, tenant_a)

    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, tenant_a):
                d1 = evidence_service.dispose_failed_outbox_event(
                    session,
                    authority=authority,
                    outbox_id=outbox_d,
                    disposition="requeue",
                    idempotency_key="cycle-d-1",
                    root_cause="first retry",
                    now=NOW,
                )
    assert d1.disposition_cycle == 1

    _exhaust_publish_retries(app_sessionmaker, tenant_a, outbox_d, error_secret="poison-permanent")

    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, tenant_a):
                d2 = evidence_service.dispose_failed_outbox_event(
                    session,
                    authority=authority,
                    outbox_id=outbox_d,
                    disposition="discard",
                    idempotency_key="cycle-d-2",
                    root_cause="permanent consumer schema removal",
                    now=NOW + dt.timedelta(minutes=10),
                )
    assert d2.disposition_cycle == 2 and d2.replayed is False
    assert d2.status == "failed" and d2.event_id == event_d
    assert d2.audit_action == "outbox.disposition.discard"

    # Repeat Cycle 2 discard replays cleanly; no 3rd audit row.
    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, tenant_a):
                d2_retry = evidence_service.dispose_failed_outbox_event(
                    session,
                    authority=authority,
                    outbox_id=outbox_d,
                    disposition="discard",
                    idempotency_key="cycle-d-2",
                    root_cause="permanent consumer schema removal",
                    now=NOW + dt.timedelta(minutes=11),
                )
    assert d2_retry.replayed is True and d2_retry.audit_event_id == d2.audit_event_id

    # Terminal discard refuses any new decision key (requeue OR discard) with 409.
    for disposition, key, cause in (
        ("requeue", "cycle-d-3-req", "try revive"),
        ("discard", "cycle-d-3-dis", "second discard"),
    ):
        with pytest.raises(InvError) as term_exc:
            with app_sessionmaker() as session:
                with session.begin():
                    with tenant_scope(session, tenant_a):
                        evidence_service.dispose_failed_outbox_event(
                            session,
                            authority=authority,
                            outbox_id=outbox_d,
                            disposition=disposition,
                            idempotency_key=key,
                            root_cause=cause,
                            now=NOW + dt.timedelta(minutes=12),
                        )
        assert term_exc.value.code == GRAPH_IDEMPOTENCY_CONFLICT
        assert term_exc.value.status == 409

    audits_d = _audit_rows_for_outbox(owner_engine, tenant_a, outbox_d)
    assert len(audits_d) == 2
    assert [a["action"] for a in audits_d] == ["outbox.disposition.requeue", "outbox.disposition.discard"]
    assert [a["detail"]["dispositionCycle"] for a in audits_d] == [1, 2]
    assert audits_d[1]["detail"]["rootCause"] == "permanent consumer schema removal"


def test_real_pg_lock_timeout_and_concurrent_same_and_competing_keys_write_one_audit(
    app_sessionmaker, owner_engine, two_tenants, tmp_path
):
    tenant_a, _ = two_tenants
    jwt_a = jwt_fixture(tmp_path, str(tenant_a))
    _seed_user(
        owner_engine,
        tenant_id=tenant_a,
        external_subject=jwt_a.subject("lock-admin"),
        grant_resources_manage=True,
    )
    authority = _oidc_authority_for(jwt_a, app_sessionmaker, subject="lock-admin")

    # Part 1: Held row lock triggers bounded SET LOCAL lock_timeout -> RES-LOCK-TIMEOUT/503, 0 audits.
    outbox_1, event_1 = _seed_failed_outbox_row(app_sessionmaker, tenant_a)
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
                            {"tenant": tenant_a, "outbox": outbox_1},
                        ).scalar_one()
                        locked.set()
                        assert release.wait(timeout=10)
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
                            authority=authority,
                            outbox_id=outbox_1,
                            disposition="requeue",
                            idempotency_key="lock-bound-key",
                            now=NOW,
                            lock_timeout_ms=100,
                        )
        assert lock_exc.value.code == RES_LOCK_TIMEOUT
        assert lock_exc.value.status == 503
        assert lock_exc.value.retryable is True
    finally:
        release.set()
        holder.join(timeout=10)
    assert _audit_rows_for_outbox(owner_engine, tenant_a, outbox_1) == []

    # Part 2: Concurrent race with SAME idempotency_key -> 1 applied, 1 replayed, 1 audit row.
    barrier_same = threading.Barrier(2)

    def run_same_key():
        barrier_same.wait(timeout=10)
        with app_sessionmaker() as session:
            with session.begin():
                with tenant_scope(session, tenant_a):
                    return evidence_service.dispose_failed_outbox_event(
                        session,
                        authority=authority,
                        outbox_id=outbox_1,
                        disposition="requeue",
                        idempotency_key="concurrent-same-key",
                        now=NOW,
                        lock_timeout_ms=5000,
                    )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(run_same_key)
        f2 = pool.submit(run_same_key)
        r1, r2 = f1.result(timeout=15), f2.result(timeout=15)

    assert sorted([r1.replayed, r2.replayed]) == [False, True]
    assert r1.audit_event_id == r2.audit_event_id
    assert r1.event_id == r2.event_id == event_1
    assert len(_audit_rows_for_outbox(owner_engine, tenant_a, outbox_1)) == 1

    # Part 3: Concurrent race with COMPETING keys on same failed row -> 1 succeeds, 1 gets 409, 1 audit row.
    outbox_2, _ = _seed_failed_outbox_row(app_sessionmaker, tenant_a)
    barrier_diff = threading.Barrier(2)

    def run_competing(key: str):
        barrier_diff.wait(timeout=10)
        try:
            with app_sessionmaker() as session:
                with session.begin():
                    with tenant_scope(session, tenant_a):
                        return (
                            "ok",
                            evidence_service.dispose_failed_outbox_event(
                                session,
                                authority=authority,
                                outbox_id=outbox_2,
                                disposition="requeue",
                                idempotency_key=key,
                                now=NOW,
                                lock_timeout_ms=5000,
                            ),
                        )
        except InvError as exc:
            return ("err", exc.code)

    with ThreadPoolExecutor(max_workers=2) as pool:
        fa = pool.submit(run_competing, "competing-key-a")
        fb = pool.submit(run_competing, "competing-key-b")
        outcomes = [fa.result(timeout=15), fb.result(timeout=15)]

    ok_outcomes = [o for o in outcomes if o[0] == "ok"]
    err_outcomes = [o for o in outcomes if o[0] == "err"]
    assert len(ok_outcomes) == 1
    assert err_outcomes == [("err", GRAPH_INVALID_TRANSITION)]
    assert len(_audit_rows_for_outbox(owner_engine, tenant_a, outbox_2)) == 1


def test_real_pg_audit_failure_rolls_back_and_t9_raw_sql_break_glass_rejected(
    app_engine, app_sessionmaker, owner_engine, two_tenants, tmp_path, monkeypatch, capsys
):
    tenant_a, _ = two_tenants
    jwt_a = jwt_fixture(tmp_path, str(tenant_a))
    _seed_user(
        owner_engine,
        tenant_id=tenant_a,
        external_subject=jwt_a.subject("rollback-admin"),
        grant_resources_manage=True,
    )
    authority = _oidc_authority_for(jwt_a, app_sessionmaker, subject="rollback-admin")

    # 1. Audit insert failure rolls back outbox state and ledger atomically.
    outbox_rb, _ = _seed_failed_outbox_row(app_sessionmaker, tenant_a)
    with monkeypatch.context() as mp:
        mp.setattr(
            evidence_service,
            "record_event",
            lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("simulated audit failure")),
        )
        with pytest.raises(RuntimeError, match="simulated audit failure"):
            with app_sessionmaker() as session:
                with session.begin():
                    with tenant_scope(session, tenant_a):
                        evidence_service.dispose_failed_outbox_event(
                            session,
                            authority=authority,
                            outbox_id=outbox_rb,
                            disposition="requeue",
                            idempotency_key="rollback-key",
                            now=NOW,
                        )

    with owner_engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT status, publish_attempts FROM outbox_events "
                "WHERE tenant_id = :tenant AND outbox_id = :outbox"
            ),
            {"tenant": tenant_a, "outbox": outbox_rb},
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
    assert _audit_rows_for_outbox(owner_engine, tenant_a, outbox_rb) == []

    # 2. T9 raw-SQL break-glass UPDATE has 0 audit rows and CLI refuses it (exit 1).
    outbox_raw, _ = _seed_failed_outbox_row(app_sessionmaker, tenant_a)
    with owner_engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE outbox_events SET status = 'pending', publish_attempts = 0 "
                "WHERE tenant_id = :tenant AND outbox_id = :outbox"
            ),
            {"tenant": tenant_a, "outbox": outbox_raw},
        )
    assert _audit_rows_for_outbox(owner_engine, tenant_a, outbox_raw) == []

    app_dsn = app_engine.url.render_as_string(hide_password=False)
    _configure_oidc_env(monkeypatch, jwt_a, token=jwt_a.token("rollback-admin"), app_dsn=app_dsn)
    rc_raw = cli.main(
        [
            "--outbox-id",
            outbox_raw,
            "--disposition",
            "requeue",
            "--idempotency-key",
            "t9-break-glass-check",
            "--now",
            NOW.isoformat(),
        ]
    )
    out_raw = json.loads(capsys.readouterr().out)
    assert rc_raw == cli.EXIT_FAILURE
    assert out_raw["results"][0]["errorCode"] == GRAPH_INVALID_TRANSITION
    assert _audit_rows_for_outbox(owner_engine, tenant_a, outbox_raw) == []

    # 3. CLI lock timeout returns EXIT_LOCK_TIMEOUT (3).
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
                        {"tenant": tenant_a, "outbox": outbox_rb},
                    ).scalar_one()
                    locked.set()
                    release.wait(timeout=10)

    t = threading.Thread(target=hold, daemon=True)
    t.start()
    try:
        assert locked.wait(timeout=10)
        rc_lock = cli.main(
            [
                "--outbox-id",
                outbox_rb,
                "--disposition",
                "discard",
                "--idempotency-key",
                "cli-lock-key",
                "--root-cause",
                "lock contention test",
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
    assert _audit_rows_for_outbox(owner_engine, tenant_a, outbox_rb) == []
