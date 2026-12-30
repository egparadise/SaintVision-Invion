"""Project membership lifecycle against the installed database."""
from test_operator_grants import approval, api, business_login, studio_business, uid  # noqa: F401
import psycopg
import pytest
from inv.control import Control
from inv.errors import DomainError

pytestmark = pytest.mark.postgres


def test_project_authority_lifecycle(studio_business):
    a = studio_business
    user = uid(a, "requester")
    with psycopg.connect(a.e.owner) as db:
        db.execute("DELETE FROM public.project_members WHERE user_id=%s", (user,))
        assert db.execute("SELECT enabled,can_request,can_approve FROM inv.project_grants WHERE subject_id=%s AND tenant_id=%s",
                          (a.jwt.subject("requester"),a.e.tenant)).fetchone() == (False, False, False)
    with pytest.raises(DomainError) as exc, a.e.db.transaction(a.e.tenant) as c:
        Control(a.e.db).grant(c, a.people["requester"], a.e.project, "can_request")
    assert exc.value.status == 403

    assert a.client.post(a.url + "/runs", headers=a.headers(), json={}).status_code == 403
    assert a.client.get(a.url + "/approvals", headers=a.headers()).status_code == 403


def test_role_operator(studio_business):
    from provision_project_role import provision, Refused
    a = studio_business
    user = uid(a, "alice")
    with psycopg.connect(a.e.owner, autocommit=True) as db:
        def change(role, **kw):
            return provision(db, a.e.tenant, project=a.e.project, user=user, role=role, **kw)

        for role in ("operator", "viewer", "approver", "owner"):
            plan = change(role)
            assert plan["confirm"]
            with pytest.raises(Refused, match="CHECK_AGAIN"):
                change(role, apply=True, confirm="old", reason="review")
            args = dict(apply=True, confirm=plan["confirm"], reason="review")
            assert change(role, **args)["applied"]
            assert not change(role, **args)["applied"]
        with pytest.raises(Refused, match="LAST_ACTIVE_OWNER"):
            change("viewer")
        assert db.execute("SELECT count(*) FROM public.audit_events WHERE action='project.authority.change' AND tenant_id=%s",
                          (a.e.tenant,)).fetchone() == (4,)


@pytest.mark.parametrize("event", ["suspended", "retired", "unlinked", "viewer"])
def test_membership_transitions(studio_business, event):
    a = studio_business
    user = uid(a, "alice")
    with psycopg.connect(a.e.owner) as db:
        if event == "unlinked":
            for value in (False, True):
                db.execute("UPDATE inv.business_subjects SET enabled=%s WHERE user_id=%s", (value,user))
        elif event == "viewer":
            for role in ("viewer", "approver"):
                db.execute("UPDATE public.project_members SET role_code=%s WHERE user_id=%s", (role,user))
        else:
            db.execute("UPDATE public.users SET status=%s WHERE user_id=%s", (event,user))
            if event == "suspended":
                db.execute("UPDATE public.users SET status='active' WHERE user_id=%s", (user,))
        for actor, expected in (("alice",False),("bob",True)):
            assert db.execute("SELECT enabled,can_approve FROM inv.project_grants WHERE subject_id=%s AND tenant_id=%s",
                              (a.jwt.subject(actor),a.e.tenant)).fetchone() == (expected,expected)


def test_membership_serialization(studio_business):
    a = studio_business
    user = uid(a,"alice")
    with a.e.db.transaction(a.e.tenant) as reader:
        reader.execute("SELECT * FROM inv.project_grants WHERE subject_id=%s FOR SHARE",
                       (a.jwt.subject("alice"),))
        with pytest.raises(psycopg.errors.LockNotAvailable), psycopg.connect(a.e.owner) as db:
            db.execute("DELETE FROM public.project_members WHERE user_id=%s", (user,))
    with psycopg.connect(a.e.owner) as db:
        assert db.execute("DELETE FROM public.project_members WHERE user_id=%s", (user,)).rowcount == 1


def test_membership_upgrade(studio_business):
    from importlib import import_module
    from sqlalchemy import create_engine
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from provision_project_role import provision
    from check_definer_functions import audit
    a = studio_business
    m = import_module("migrations.versions.0089_project_authority")
    alice = uid(a, "alice")
    engine = create_engine("postgresql+psycopg://", creator=lambda: psycopg.connect(a.e.owner))
    try:
        with engine.begin() as c, Operations.context(MigrationContext.configure(c)):
            m.downgrade()
            c.exec_driver_sql("DELETE FROM public.project_members WHERE user_id=%s", (alice,))
            m.upgrade()
    finally:
        engine.dispose()
    with psycopg.connect(a.e.owner, autocommit=True) as db:
        plan = provision(db, a.e.tenant, cleanup=True)
        assert any(x["userId"] == uid(a,"alice") for x in plan["changes"])
        assert provision(db, a.e.tenant, cleanup=True, apply=True, confirm=plan["confirm"], reason="upgrade")["applied"]
        assert not provision(db, a.e.tenant, cleanup=True)["changes"]
    result = [r for r in audit(a.e.owner) if "reduce_project_authority" in r["function"]]
    assert len(result) == 1 and not result[0]["problems"]

@pytest.mark.parametrize("actor", ["requester", "alice"])
def test_approval_lifecycle(studio_business, actor):
    from test_approvals import approved, dispatch, count
    a = studio_business
    row = approved(a)
    with psycopg.connect(a.e.owner) as db:
        db.execute("DELETE FROM public.project_members WHERE user_id=%s", (uid(a,actor),))
    with pytest.raises(DomainError, match="AUTH-0030"):
        dispatch(a, row)
    assert count(a, "approval_votes") == 2 and count(a, "approval_dispatches") == 0
