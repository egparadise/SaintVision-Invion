"""Real PostgreSQL evidence for S04-DB O6 bounded idempotent audited outbox disposition.

Covers:
1. Trusted OIDC human operator authority resolved inside the public service
   boundary (``dispose_failed_outbox_event_with_token``: verified RS256 JWT +
   active ``public.users`` + ``public.business_admin_allowed(..., 'resources.manage')``)
   independent of RLS row filtering and CLI inputs.
2. Trusted PostgreSQL system role authority resolved inside the public service
   boundary (``dispose_failed_outbox_event_as_system``: ``current_user`` + owner
   role membership + DBA-configured ``pg_catalog.pg_db_role_setting`` tenant
   binding, immune to session-level ``SET LOCAL`` spoofing and refusing
   ``inv_app`` / unpinned / cross-tenant roles).
3. Finite ``SET LOCAL lock_timeout`` applied BEFORE the first database identity
   or catalog lookup on every direct service and CLI entry path, verified via an
   independent SQLAlchemy cursor observer and real PostgreSQL lock contention on
   ``public.users`` as well as ``outbox_events``.
4. Multi-cycle failure episodes for both ``requeue -> re-fail -> requeue`` and
   ``requeue -> re-fail -> discard`` with immutable decision-time state
   (``status``, ``publish_attempts``) preserved on replay and live row state
   explicitly separated (``current_status``, ``current_publish_attempts``).
5. Two-connection concurrent races (same decision key and competing keys),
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
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine, make_url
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
                for attempt in range(10):
                    # Each attempt is its own claim; a failure consumes the token.
                    claimed = {
                        row.outbox_id: row
                        for row in evidence_service.claim_pending_events(session, limit=20)
                    }
                    assert evidence_service.mark_publish_failed(
                        session,
                        outbox_id,
                        claim_id=claimed[outbox_id].claim_id,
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


def _configure_oidc_env(monkeypatch, jwt_bundle, *, token: str, app_dsn: str) -> None:
    monkeypatch.setenv("INV_OUTBOX_DISPOSITION_DSN", app_dsn)
    monkeypatch.setenv("INV_OUTBOX_DISPOSITION_TOKEN", token)
    monkeypatch.setenv("INV_OIDC_TENANT_ID", str(jwt_bundle.tenant))
    monkeypatch.setenv("INV_OIDC_ISSUER", jwt_bundle.issuer)
    monkeypatch.setenv("INV_OIDC_AUDIENCE", jwt_bundle.audience)
    monkeypatch.setenv("INV_OIDC_CLIENT_IDS", "synthetic-web")
    monkeypatch.setenv("INV_OIDC_JWKS_FILE", str(jwt_bundle.path))


def _create_system_role(
    owner_engine,
    database_url: str,
    *,
    role_prefix: str,
    bound_tenant: uuid.UUID | None,
) -> tuple[str, str]:
    role_name = f"{role_prefix}_{uuid.uuid4().hex[:10]}"
    password = secrets.token_hex(16)
    base_url = make_url(database_url)
    owner_user = base_url.username
    dbname = base_url.database
    with owner_engine.begin() as conn:
        conn.execute(text(f"CREATE ROLE \"{role_name}\" LOGIN PASSWORD '{password}'"))
        conn.execute(text(f'GRANT inv_app, "{owner_user}" TO "{role_name}"'))
        conn.execute(text(f'GRANT CONNECT ON DATABASE "{dbname}" TO "{role_name}"'))
        if bound_tenant is not None:
            conn.execute(
                text(
                    f'ALTER ROLE "{role_name}" SET '
                    f"{evidence_service.OUTBOX_SYSTEM_TENANT_ROLE_SETTING} = '{bound_tenant}'"
                )
            )
    dsn = base_url.set(username=role_name, password=password).render_as_string(hide_password=False)
    return role_name, dsn


def _drop_system_roles(owner_engine, database_url: str, *role_names: str) -> None:
    dbname = make_url(database_url).database
    quoted = ", ".join(f'"{name}"' for name in role_names)
    with owner_engine.begin() as conn:
        conn.execute(text(f'REVOKE ALL ON DATABASE "{dbname}" FROM {quoted}'))
        for name in role_names:
            conn.execute(text(f'DROP ROLE IF EXISTS "{name}"'))


def test_system_tenant_lookup_is_invoker_only_and_refuses_orphan_outbox(
    app_engine, app_sessionmaker, owner_engine, database_url, two_tenants, monkeypatch, capsys
):
    from sqlalchemy.exc import ProgrammingError

    missing = uuid.uuid4()
    outbox, _ = _seed_failed_outbox_row(app_sessionmaker, missing)
    lookup = text("SELECT public.outbox_operator_tenant_exists(:pin)")
    signature = "public.outbox_operator_tenant_exists(uuid)"
    with owner_engine.connect() as conn:
        assert conn.execute(
            text("""
                SELECT NOT p.prosecdef
                   AND p.proowner = (SELECT relowner FROM pg_class
                                      WHERE oid = 'public.outbox_events'::regclass)
                   AND NOT EXISTS (SELECT FROM aclexplode(p.proacl) a
                                    WHERE a.privilege_type = 'EXECUTE' AND a.grantee = 0)
                   AND NOT has_function_privilege('inv_app', p.oid, 'EXECUTE')
                  FROM pg_proc p WHERE p.oid = CAST(:signature AS regprocedure)
            """), {"signature": signature},
        ).scalar_one()
    with app_engine.connect() as conn:
        assert not conn.scalar(text(
            "SELECT has_column_privilege(current_user, 'public.tenants', 'tenant_id', 'SELECT')"
        ))
        with pytest.raises(ProgrammingError) as denied:
            conn.execute(lookup, {"pin": missing})
        assert denied.value.orig.sqlstate == "42501"

    role, dsn = _create_system_role(
        owner_engine, database_url, role_prefix="inv_o6_orphan", bound_tenant=missing
    )
    engine = create_engine(dsn)
    try:
        with engine.connect() as conn:
            assert conn.scalar(text(
                "SELECT has_column_privilege(current_user, 'public.tenants', 'tenant_id', 'SELECT')"
            ))
            assert conn.scalar(lookup, {"pin": two_tenants[0]}) is True
            assert conn.scalar(lookup, {"pin": missing}) is False
        factory = sessionmaker(engine)
        with pytest.raises(InvError) as refused, factory.begin() as session:
            evidence_service.dispose_failed_outbox_event_as_system(
                session, outbox_id=outbox, disposition="requeue",
                idempotency_key="orphan-direct", now=NOW,
            )
        assert refused.value.code == AUTH_TENANT_SCOPE
        monkeypatch.setenv("INV_OUTBOX_DISPOSITION_DSN", dsn)
        assert cli.main([
            "--auth-mode", "system", "--outbox-id", outbox, "--disposition", "requeue",
            "--idempotency-key", "orphan-cli", "--now", NOW.isoformat(),
        ]) == cli.EXIT_UNAUTHORIZED
        assert json.loads(capsys.readouterr().out)["results"][0]["errorCode"] == AUTH_TENANT_SCOPE
        assert _audit_rows_for_outbox(owner_engine, missing, outbox) == []
        with owner_engine.connect() as conn:
            assert conn.scalar(text("SELECT status FROM public.outbox_events WHERE outbox_id = :id"),
                               {"id": outbox}) == "failed"
    finally:
        engine.dispose()
        _drop_system_roles(owner_engine, database_url, role)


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

    # 2. Suspended admin with enabled grant is refused in-tx by principal_for_subject.
    _configure_oidc_env(monkeypatch, jwt_a, token=jwt_a.token("suspended-admin"), app_dsn=app_dsn)
    rc_suspended = cli.main(
        ["--outbox-id", outbox_a, "--disposition", "requeue", "--idempotency-key", "dec-susp", "--now", NOW.isoformat()]
    )
    out_suspended = json.loads(capsys.readouterr().out)
    assert rc_suspended == cli.EXIT_UNAUTHORIZED
    assert out_suspended["results"][0]["errorCode"] == AUTH_INVALID_CREDENTIAL

    # 3. Active user with disabled resources.manage grant is refused by business_admin_allowed.
    _configure_oidc_env(monkeypatch, jwt_a, token=jwt_a.token("disabled-admin"), app_dsn=app_dsn)
    rc_disabled = cli.main(
        ["--outbox-id", outbox_a, "--disposition", "requeue", "--idempotency-key", "dec-dis", "--now", NOW.isoformat()]
    )
    out_disabled = json.loads(capsys.readouterr().out)
    assert rc_disabled == cli.EXIT_UNAUTHORIZED
    assert out_disabled["results"][0]["errorCode"] == AUTH_PROJECT_SCOPE

    # 4. Wrong-key forged JWT is refused at the public service boundary before DB access.
    wrong_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged_jwt = jwt_a.token("active-admin", key=wrong_key)
    _configure_oidc_env(monkeypatch, jwt_a, token=forged_jwt, app_dsn=app_dsn)
    rc_forged = cli.main(
        ["--outbox-id", outbox_a, "--disposition", "requeue", "--idempotency-key", "dec-forged", "--now", NOW.isoformat()]
    )
    out_forged = json.loads(capsys.readouterr().out)
    assert rc_forged == cli.EXIT_UNAUTHORIZED
    assert out_forged["results"][0]["errorCode"] == AUTH_INVALID_CREDENTIAL

    # 5. Direct public service call with mismatched pre-bound tenant_scope fails closed (403).
    with pytest.raises(InvError) as scope_exc:
        with app_sessionmaker() as session:
            with session.begin():
                with tenant_scope(session, tenant_b):
                    evidence_service.dispose_failed_outbox_event_with_token(
                        session,
                        token_verifier=jwt_a.auth,
                        bearer_token=jwt_a.token("active-admin"),
                        outbox_id=outbox_a,
                        disposition="requeue",
                        idempotency_key="dec-scope-mismatch",
                        now=NOW,
                    )
    assert scope_exc.value.code == AUTH_TENANT_SCOPE
    assert scope_exc.value.status == 403

    # 6. Tenant B admin cannot access Tenant A's outbox row (bound strictly to Tenant B token).
    _configure_oidc_env(monkeypatch, jwt_b, token=jwt_b.token("tenant-b-admin"), app_dsn=app_dsn)
    rc_other_tenant = cli.main(
        ["--outbox-id", outbox_a, "--disposition", "requeue", "--idempotency-key", "dec-b", "--now", NOW.isoformat()]
    )
    out_other = json.loads(capsys.readouterr().out)
    assert rc_other_tenant == cli.EXIT_FAILURE
    assert out_other["results"][0]["errorCode"] == RES_OUTBOX_NOT_FOUND
    assert _audit_rows_for_outbox(owner_engine, tenant_a, outbox_a) == []

    # 7. Active Tenant A admin succeeds; tenant & actor come exclusively from verified OIDC + DB.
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
    assert receipt["authoritySource"] == "oidc_token"
    assert receipt["results"][0]["eventId"] == event_a
    assert receipt["results"][0]["status"] == "pending"
    assert receipt["results"][0]["currentStatus"] == "pending"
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

    # 1. inv_app MUST be refused on both CLI --auth-mode system and direct public service call.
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
    assert out_app_sys["results"][0]["errorCode"] == AUTH_PROJECT_SCOPE

    with pytest.raises(InvError) as direct_app_exc:
        with app_sessionmaker() as session:
            with session.begin():
                evidence_service.dispose_failed_outbox_event_as_system(
                    session,
                    outbox_id=outbox_a,
                    disposition="requeue",
                    idempotency_key="sys-direct-inv-app",
                    now=NOW,
                )
    assert direct_app_exc.value.code == AUTH_PROJECT_SCOPE
    assert direct_app_exc.value.status == 403

    sys_role_a, dsn_a = _create_system_role(
        owner_engine, database_url, role_prefix="inv_o6_sys", bound_tenant=tenant_a
    )
    sys_role_unpinned, dsn_unpinned = _create_system_role(
        owner_engine, database_url, role_prefix="inv_o6_unp", bound_tenant=None
    )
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
        assert out_unpinned["results"][0]["errorCode"] == AUTH_TENANT_SCOPE

        # 3. Role pinned to tenant_a cannot spoof tenant_b via SET LOCAL + tenant_scope.
        sys_factory_a = sessionmaker(bind=sys_engine_a, expire_on_commit=False, future=True)
        with pytest.raises(InvError) as spoof_exc:
            with sys_factory_a() as session:
                with session.begin():
                    with tenant_scope(session, tenant_b):
                        session.execute(
                            text(
                                f"SET LOCAL {evidence_service.OUTBOX_SYSTEM_TENANT_ROLE_SETTING} = '{tenant_b}'"
                            )
                        )
                        evidence_service.dispose_failed_outbox_event_as_system(
                            session,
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
        assert out_sys_ok["authoritySource"] == "pg_role_binding"
        assert out_sys_ok["results"][0]["eventId"] == event_a

        audits = _audit_rows_for_outbox(owner_engine, tenant_a, outbox_a)
        assert len(audits) == 1
        assert audits[0]["actor_type"] == "system"
        assert audits[0]["actor_id"] == f"db-role:{sys_role_a}"
    finally:
        sys_engine_a.dispose()
        _drop_system_roles(owner_engine, database_url, sys_role_a, sys_role_unpinned)


def test_real_pg_lock_timeout_applied_before_every_db_identity_lookup(
    app_engine, app_sessionmaker, owner_engine, database_url, two_tenants, tmp_path, monkeypatch, capsys
):
    """Prove lock_timeout is active BEFORE the first identity/catalog DB query on every entry path."""
    tenant_a, _ = two_tenants
    jwt_a = jwt_fixture(tmp_path, str(tenant_a))
    _seed_user(
        owner_engine,
        tenant_id=tenant_a,
        external_subject=jwt_a.subject("timeout-admin"),
        grant_resources_manage=True,
    )
    app_dsn = app_engine.url.render_as_string(hide_password=False)
    sys_role, sys_dsn = _create_system_role(
        owner_engine, database_url, role_prefix="inv_o6_lt", bound_tenant=tenant_a
    )
    sys_engine = create_engine(sys_dsn, future=True)
    sys_factory = sessionmaker(bind=sys_engine, expire_on_commit=False, future=True)

    outbox_direct_user, _ = _seed_failed_outbox_row(app_sessionmaker, tenant_a)
    outbox_direct_sys, _ = _seed_failed_outbox_row(app_sessionmaker, tenant_a)
    outbox_cli_oidc, _ = _seed_failed_outbox_row(app_sessionmaker, tenant_a)
    outbox_cli_sys, _ = _seed_failed_outbox_row(app_sessionmaker, tenant_a)
    outbox_users_lock, _ = _seed_failed_outbox_row(app_sessionmaker, tenant_a)

    observed: list[tuple[str, str]] = []

    def _before_cursor_execute(conn, _cursor, statement, _parameters, _context, _executemany):
        sql = " ".join(statement.strip().split())
        if sql.upper().startswith("SET LOCAL LOCK_TIMEOUT"):
            observed.append(("SET_LOCK_TIMEOUT", sql))
            return
        with conn.connection.dbapi_connection.cursor() as probe:
            probe.execute("SHOW lock_timeout")
            active_timeout = str(probe.fetchone()[0])
        observed.append((active_timeout, sql))

    try:
        # 1. Direct dispose_failed_outbox_event_with_token (unconfigured connection starts at lock_timeout=0).
        observed.clear()
        event.listen(app_engine, "before_cursor_execute", _before_cursor_execute)
        try:
            with app_sessionmaker() as session:
                with session.begin():
                    res = evidence_service.dispose_failed_outbox_event_with_token(
                        session,
                        token_verifier=jwt_a.auth,
                        bearer_token=jwt_a.token("timeout-admin"),
                        outbox_id=outbox_direct_user,
                        disposition="requeue",
                        idempotency_key="lt-direct-user",
                        now=NOW,
                        lock_timeout_ms=250,
                    )
            assert res.status == "pending"
        finally:
            event.remove(app_engine, "before_cursor_execute", _before_cursor_execute)

        assert observed[0][0] == "SET_LOCK_TIMEOUT", f"first statement was not lock_timeout: {observed[:3]}"
        non_set = [entry for entry in observed if entry[0] != "SET_LOCK_TIMEOUT"]
        assert any("users" in sql.lower() for _, sql in non_set)
        assert any("business_admin_allowed" in sql.lower() for _, sql in non_set)
        assert all(val == "250ms" for val, _ in non_set), f"unbounded query observed: {non_set}"

        # 2. Direct dispose_failed_outbox_event_as_system (unconfigured connection starts at lock_timeout=0).
        observed.clear()
        event.listen(sys_engine, "before_cursor_execute", _before_cursor_execute)
        try:
            with sys_factory() as session:
                with session.begin():
                    res_sys = evidence_service.dispose_failed_outbox_event_as_system(
                        session,
                        outbox_id=outbox_direct_sys,
                        disposition="requeue",
                        idempotency_key="lt-direct-sys",
                        now=NOW,
                        lock_timeout_ms=250,
                    )
            assert res_sys.status == "pending"
        finally:
            event.remove(sys_engine, "before_cursor_execute", _before_cursor_execute)

        assert observed[0][0] == "SET_LOCK_TIMEOUT", f"first statement was not lock_timeout: {observed[:3]}"
        non_set_sys = [entry for entry in observed if entry[0] != "SET_LOCK_TIMEOUT"]
        assert any("pg_db_role_setting" in sql.lower() for _, sql in non_set_sys)
        assert all(val == "250ms" for val, _ in non_set_sys), f"unbounded query observed: {non_set_sys}"

        # 3 & 4. Full CLI paths (--auth-mode oidc and --auth-mode system) via global Engine listener.
        for mode, env_setup, target_id, key in (
            (
                "oidc",
                lambda: _configure_oidc_env(
                    monkeypatch, jwt_a, token=jwt_a.token("timeout-admin"), app_dsn=app_dsn
                ),
                outbox_cli_oidc,
                "lt-cli-oidc",
            ),
            (
                "system",
                lambda: monkeypatch.setenv("INV_OUTBOX_DISPOSITION_DSN", sys_dsn),
                outbox_cli_sys,
                "lt-cli-sys",
            ),
        ):
            env_setup()
            observed.clear()
            event.listen(Engine, "before_cursor_execute", _before_cursor_execute)
            try:
                rc = cli.main(
                    [
                        "--auth-mode",
                        mode,
                        "--outbox-id",
                        target_id,
                        "--disposition",
                        "requeue",
                        "--idempotency-key",
                        key,
                        "--lock-timeout-ms",
                        "250",
                        "--now",
                        NOW.isoformat(),
                    ]
                )
                payload = json.loads(capsys.readouterr().out)
                assert rc == cli.EXIT_OK, payload
            finally:
                event.remove(Engine, "before_cursor_execute", _before_cursor_execute)

            cli_non_set = [entry for entry in observed if entry[0] != "SET_LOCK_TIMEOUT"]
            assert cli_non_set, f"expected DB queries for CLI mode={mode}"
            assert all(val == "250ms" for val, _ in cli_non_set), (
                f"unbounded query observed during CLI mode={mode}: {cli_non_set}"
            )

        # 5. Real PostgreSQL lock contention on public.users (identity lookup phase!) times out
        #    cleanly with RES-LOCK-TIMEOUT (exit 3 on CLI, 503 retryable on direct service).
        locked = threading.Event()
        release = threading.Event()
        holder_errors: list[BaseException] = []

        def hold_users_table_lock():
            try:
                with owner_engine.connect() as conn:
                    trans = conn.begin()
                    try:
                        conn.execute(text("LOCK TABLE public.users IN ACCESS EXCLUSIVE MODE"))
                        locked.set()
                        assert release.wait(timeout=10)
                    finally:
                        trans.rollback()
            except BaseException as exc:  # noqa: BLE001
                holder_errors.append(exc)
                locked.set()

        holder = threading.Thread(target=hold_users_table_lock, daemon=True)
        holder.start()
        try:
            assert locked.wait(timeout=10)
            assert not holder_errors
            _configure_oidc_env(
                monkeypatch, jwt_a, token=jwt_a.token("timeout-admin"), app_dsn=app_dsn
            )
            rc_users_lock = cli.main(
                [
                    "--outbox-id",
                    outbox_users_lock,
                    "--disposition",
                    "requeue",
                    "--idempotency-key",
                    "lt-users-lock",
                    "--lock-timeout-ms",
                    "100",
                    "--now",
                    NOW.isoformat(),
                ]
            )
            users_lock_out = json.loads(capsys.readouterr().out)
            assert rc_users_lock == cli.EXIT_LOCK_TIMEOUT, users_lock_out
            assert users_lock_out["results"][0]["errorCode"] == RES_LOCK_TIMEOUT
            assert users_lock_out["results"][0]["retryable"] is True

            with pytest.raises(InvError) as direct_lock_exc:
                with app_sessionmaker() as session:
                    with session.begin():
                        evidence_service.dispose_failed_outbox_event_with_token(
                            session,
                            token_verifier=jwt_a.auth,
                            bearer_token=jwt_a.token("timeout-admin"),
                            outbox_id=outbox_users_lock,
                            disposition="requeue",
                            idempotency_key="lt-users-lock-direct",
                            now=NOW,
                            lock_timeout_ms=100,
                        )
            assert direct_lock_exc.value.code == RES_LOCK_TIMEOUT
            assert direct_lock_exc.value.status == 503
            assert direct_lock_exc.value.retryable is True
        finally:
            release.set()
            holder.join(timeout=10)

        assert _audit_rows_for_outbox(owner_engine, tenant_a, outbox_users_lock) == []
    finally:
        sys_engine.dispose()
        _drop_system_roles(owner_engine, database_url, sys_role)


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
    admin_token = jwt_a.token("cycle-admin")

    # --- Path A: Cycle 1 requeue -> publisher exhausts 10 retries again -> Cycle 2 requeue ---
    outbox_r, event_r = _seed_failed_outbox_row(app_sessionmaker, tenant_a)

    with app_sessionmaker() as session:
        with session.begin():
            c1 = evidence_service.dispose_failed_outbox_event_with_token(
                session,
                token_verifier=jwt_a.auth,
                bearer_token=admin_token,
                outbox_id=outbox_r,
                disposition="requeue",
                idempotency_key="cycle-r-1",
                root_cause="outage 1 resolved",
                now=NOW,
            )
    assert c1.disposition_cycle == 1 and c1.replayed is False and c1.event_id == event_r
    assert c1.status == "pending" and c1.publish_attempts == 0
    assert c1.current_status == "pending" and c1.current_publish_attempts == 0

    # Immediate retry of Cycle 1 replays cleanly with 0 extra audit rows.
    with app_sessionmaker() as session:
        with session.begin():
            c1_retry = evidence_service.dispose_failed_outbox_event_with_token(
                session,
                token_verifier=jwt_a.auth,
                bearer_token=admin_token,
                outbox_id=outbox_r,
                disposition="requeue",
                idempotency_key="cycle-r-1",
                root_cause="outage 1 resolved",
                now=NOW + dt.timedelta(seconds=5),
            )
    assert c1_retry.replayed is True and c1_retry.audit_event_id == c1.audit_event_id
    assert c1_retry.status == "pending" and c1_retry.publish_attempts == 0
    assert c1_retry.current_status == "pending" and c1_retry.current_publish_attempts == 0
    assert len(_audit_rows_for_outbox(owner_engine, tenant_a, outbox_r)) == 1

    # Publisher claims the requeued row and exhausts all 10 retries AGAIN -> genuine Cycle 2 failure.
    _exhaust_publish_retries(app_sessionmaker, tenant_a, outbox_r, error_secret="cycle2-err")

    # Stale retry of Cycle 1 preserves immutable Cycle 1 decision state AND separates current row state!
    with app_sessionmaker() as session:
        with session.begin():
            c1_stale = evidence_service.dispose_failed_outbox_event_with_token(
                session,
                token_verifier=jwt_a.auth,
                bearer_token=admin_token,
                outbox_id=outbox_r,
                disposition="requeue",
                idempotency_key="cycle-r-1",
                root_cause="outage 1 resolved",
                now=NOW + dt.timedelta(minutes=5),
            )
    assert c1_stale.replayed is True
    assert c1_stale.disposition_cycle == 1
    assert c1_stale.audit_event_id == c1.audit_event_id
    assert c1_stale.status == "pending"
    assert c1_stale.publish_attempts == 0
    assert c1_stale.current_status == "failed"
    assert c1_stale.current_publish_attempts == 10
    assert len(_audit_rows_for_outbox(owner_engine, tenant_a, outbox_r)) == 1

    # Cycle 2 requeue with a new decision key succeeds, preserving event_id and writing 2nd audit row.
    with app_sessionmaker() as session:
        with session.begin():
            c2 = evidence_service.dispose_failed_outbox_event_with_token(
                session,
                token_verifier=jwt_a.auth,
                bearer_token=admin_token,
                outbox_id=outbox_r,
                disposition="requeue",
                idempotency_key="cycle-r-2",
                root_cause="outage 2 resolved",
                now=NOW + dt.timedelta(minutes=6),
            )
    assert c2.disposition_cycle == 2 and c2.replayed is False
    assert c2.event_id == event_r and c2.status == "pending" and c2.publish_attempts == 0
    assert c2.current_status == "pending" and c2.current_publish_attempts == 0
    assert c2.audit_event_id != c1.audit_event_id

    # Publisher claims Cycle 2 requeued row with exact same event_id and publishes it.
    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, tenant_a):
                claimed = evidence_service.claim_pending_events(session, limit=10)
                assert [r.outbox_id for r in claimed] == [outbox_r]
                assert claimed[0].event_id == event_r
                assert evidence_service.mark_published(
                    session,
                    outbox_r,
                    claim_id=claimed[0].claim_id,
                    now=NOW + dt.timedelta(minutes=8),
                )

    # Late replay of Cycle 2 after publication returns Cycle 2's recorded 'pending'/0 AND live 'published'!
    with app_sessionmaker() as session:
        with session.begin():
            c2_late = evidence_service.dispose_failed_outbox_event_with_token(
                session,
                token_verifier=jwt_a.auth,
                bearer_token=admin_token,
                outbox_id=outbox_r,
                disposition="requeue",
                idempotency_key="cycle-r-2",
                root_cause="outage 2 resolved",
                now=NOW + dt.timedelta(minutes=9),
            )
    assert c2_late.replayed is True
    assert c2_late.disposition_cycle == 2
    assert c2_late.audit_event_id == c2.audit_event_id
    assert c2_late.status == "pending"
    assert c2_late.publish_attempts == 0
    assert c2_late.current_status == "published"

    audits_r = _audit_rows_for_outbox(owner_engine, tenant_a, outbox_r)
    assert len(audits_r) == 2
    assert [a["detail"]["dispositionCycle"] for a in audits_r] == [1, 2]
    assert [a["action"] for a in audits_r] == ["outbox.disposition.requeue", "outbox.disposition.requeue"]

    # --- Path B: Cycle 1 requeue -> publisher exhausts 10 retries again -> Cycle 2 discard (terminal) ---
    outbox_d, event_d = _seed_failed_outbox_row(app_sessionmaker, tenant_a)

    with app_sessionmaker() as session:
        with session.begin():
            d1 = evidence_service.dispose_failed_outbox_event_with_token(
                session,
                token_verifier=jwt_a.auth,
                bearer_token=admin_token,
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
            d2 = evidence_service.dispose_failed_outbox_event_with_token(
                session,
                token_verifier=jwt_a.auth,
                bearer_token=admin_token,
                outbox_id=outbox_d,
                disposition="discard",
                idempotency_key="cycle-d-2",
                root_cause="permanent consumer schema removal",
                now=NOW + dt.timedelta(minutes=10),
            )
    assert d2.disposition_cycle == 2 and d2.replayed is False
    assert d2.status == "failed" and d2.publish_attempts == 10
    assert d2.current_status == "failed" and d2.current_publish_attempts == 10
    assert d2.event_id == event_d
    assert d2.audit_action == "outbox.disposition.discard"

    # Repeat Cycle 2 discard replays cleanly; no 3rd audit row.
    with app_sessionmaker() as session:
        with session.begin():
            d2_retry = evidence_service.dispose_failed_outbox_event_with_token(
                session,
                token_verifier=jwt_a.auth,
                bearer_token=admin_token,
                outbox_id=outbox_d,
                disposition="discard",
                idempotency_key="cycle-d-2",
                root_cause="permanent consumer schema removal",
                now=NOW + dt.timedelta(minutes=11),
            )
    assert d2_retry.replayed is True and d2_retry.audit_event_id == d2.audit_event_id
    assert d2_retry.status == "failed" and d2_retry.current_status == "failed"

    # Terminal discard refuses any new decision key (requeue OR discard) with 409.
    for disposition, key, cause in (
        ("requeue", "cycle-d-3-req", "try revive"),
        ("discard", "cycle-d-3-dis", "second discard"),
    ):
        with pytest.raises(InvError) as term_exc:
            with app_sessionmaker() as session:
                with session.begin():
                    evidence_service.dispose_failed_outbox_event_with_token(
                        session,
                        token_verifier=jwt_a.auth,
                        bearer_token=admin_token,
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
    admin_token = jwt_a.token("lock-admin")

    # Part 1: Held outbox row lock triggers bounded SET LOCAL lock_timeout -> RES-LOCK-TIMEOUT/503, 0 audits.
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
                    evidence_service.dispose_failed_outbox_event_with_token(
                        session,
                        token_verifier=jwt_a.auth,
                        bearer_token=admin_token,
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
                return evidence_service.dispose_failed_outbox_event_with_token(
                    session,
                    token_verifier=jwt_a.auth,
                    bearer_token=admin_token,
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
                    return (
                        "ok",
                        evidence_service.dispose_failed_outbox_event_with_token(
                            session,
                            token_verifier=jwt_a.auth,
                            bearer_token=admin_token,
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
    admin_token = jwt_a.token("rollback-admin")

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
                    evidence_service.dispose_failed_outbox_event_with_token(
                        session,
                        token_verifier=jwt_a.auth,
                        bearer_token=admin_token,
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
    _configure_oidc_env(monkeypatch, jwt_a, token=admin_token, app_dsn=app_dsn)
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

    # 3. CLI outbox row lock timeout returns EXIT_LOCK_TIMEOUT (3).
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
