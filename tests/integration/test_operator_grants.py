"""Installation-only authority changes against real PostgreSQL."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import psycopg
import pytest

from test_approvals import approval  # noqa: F401
from test_control_api import api  # noqa: F401
from test_server_container import business_login  # noqa: F401
from test_studio_browser import studio_business  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import provision_operator_grants as grants  # noqa: E402

pytestmark = pytest.mark.postgres


def uid(a, actor):
    with psycopg.connect(a.e.owner) as c:
        return c.execute("SELECT user_id FROM public.users WHERE tenant_id=%s AND external_subject=%s",
                         (a.e.tenant, a.jwt.subject(actor))).fetchone()[0]


def cli(a, actor, permission, *, revoke=False, person=None):
    cmd = [sys.executable, str(ROOT / "tools/provision_operator_grants.py"),
           "--tenant", str(a.e.tenant), "--user-id", uid(a, actor),
           "--revoke" if revoke else "--grant", permission]
    if person:
        cmd.extend(["--person-id", str(person)])

    def run(*args):
        result = subprocess.run([*cmd, *args], env=dict(os.environ, INV_PROVISION_DSN=a.e.owner),
                                capture_output=True, text=True, timeout=30)
        assert a.jwt.subject(actor) not in result.stdout + result.stderr
        assert result.returncode == 0, result.stdout
        return json.loads(result.stdout)

    plan = run("--check")
    assert plan["confirm"] and not plan["applied"]
    result = run("--apply", "--confirm", plan["confirm"], "--reason", "acceptance")
    assert result["applied"]
    return plan


def test_operator_cli(studio_business):
    a = studio_business
    first = cli(a, "requester", "can_contain", person=uuid4())
    assert "CONTAINMENT_NEEDS_TWO_OTHER_APPROVERS" in first["warnings"]
    cli(a, "requester", "can_approve")
    second = cli(a, "alice", "can_approve", person=uuid4())
    assert "CONTAINMENT_NEEDS_TWO_OTHER_APPROVERS" in second["warnings"]
    third = cli(a, "bob", "can_approve", person=uuid4())
    assert "CONTAINMENT_NEEDS_TWO_OTHER_APPROVERS" not in third["warnings"]
    from types import SimpleNamespace
    from inv.workspace_git import WorkspaceGit
    from inv.errors import DomainError

    git = WorkspaceGit(SimpleNamespace(db=a.e.db))
    issued = cli(a, "requester", "can_git")
    assert not issued["warnings"]
    with a.e.db.transaction(a.e.tenant) as c:
        git._actor(c, a.people["requester"], a.e.project)
        git._actor(c, a.people["alice"], a.e.project, voting=True)
    with psycopg.connect(a.e.owner) as c:
        c.execute("UPDATE public.project_members SET role_code='viewer' WHERE user_id=%s",
                  (uid(a, "alice"),))
    with psycopg.connect(a.e.owner) as c:
        plan = grants.provision(c, a.e.tenant, uid(a, "requester"))
        assert "GIT_NEEDS_TWO_OTHER_PROJECT_APPROVERS" in plan["warnings"]
    plan = cli(a, "bob", "can_approve", revoke=True)
    assert "GIT_NEEDS_TWO_OTHER_PROJECT_APPROVERS" in plan["warnings"]
    assert "CONTAINMENT_NEEDS_TWO_OTHER_APPROVERS" in plan["warnings"]
    cli(a, "requester", "can_git", revoke=True)
    with pytest.raises(DomainError, match="AUTH-0071"), a.e.db.transaction(a.e.tenant) as c:
        git._actor(c, a.people["requester"], a.e.project)


def test_grant_confirmation_and_audit(studio_business):
    a = studio_business
    user = uid(a, "alice")
    pid = uuid4()

    def call(**kw):
        with psycopg.connect(a.e.owner, autocommit=True) as c:
            return grants.provision(c, a.e.tenant, user, **kw)

    def change(**kw):
        plan = call(**kw)
        assert plan["confirm"]
        return call(**kw, confirm=plan["confirm"], reason="maintenance", apply=True)

    with pytest.raises(grants.Refused, match="VERIFIED_PERSON"):
        call(grant="can_resume")
    stale = call(grant="users.manage")
    change(grant="can_resume", person_id=pid)
    with pytest.raises(grants.Refused, match="CHECK_AGAIN"):
        call(grant="users.manage", confirm=stale["confirm"], reason="new", apply=True)
    with pytest.raises(grants.Refused, match="PERSON_MISMATCH"):
        call(grant="can_git", person_id=uuid4())
    with psycopg.connect(a.e.owner) as c:
        with pytest.raises(grants.Refused, match="PERSON_ALREADY_BOUND"):
            grants.provision(c, a.e.tenant, uid(a, "bob"), grant="can_git", person_id=pid)
    for perm in grants.ADMIN:
        plan = call(grant=perm)
        if perm == "releases.accept":
            assert "RELEASE_NEEDS_ANOTHER_ACCEPTOR" in plan["warnings"]
        with ThreadPoolExecutor(2) as pool:
            applied = list(pool.map(lambda _: call(grant=perm, confirm=plan["confirm"],
                                                    apply=True, reason="maintenance")["applied"], range(2)))
        assert sorted(applied) == [False, True]
        for allowed in [True, False]:
            with psycopg.connect(a.e.owner) as c:
                c.execute("SELECT set_config('inv.tenant_id',%s,true)", (str(a.e.tenant),))
                c.execute("SET LOCAL ROLE inv_app")
                assert c.execute("SELECT public.business_admin_allowed(%s,%s,%s)",
                                 (a.e.tenant, user, perm)).fetchone() == (allowed,)
            if allowed:
                change(revoke=perm)
    with psycopg.connect(a.e.owner) as c:
        c.execute("UPDATE public.users SET status='suspended' WHERE user_id=%s", (user,))
    with pytest.raises(grants.Refused, match="ACTIVE_ACCOUNT"):
        call(grant="can_git")
    change(revoke="can_resume")
    assert call()["before"] == []
    with psycopg.connect(a.e.owner) as c:
        assert c.execute("SELECT person_id,enabled FROM inv.operator_grants WHERE tenant_id=%s",
                         (a.e.tenant,)).fetchall() == [(pid, False)]
        audit = c.execute("SELECT detail FROM public.audit_events WHERE tenant_id=%s AND action=%s",
                          (a.e.tenant, grants.ACTION)).fetchall()
        assert len(audit) == 8 and all(r[0]["reason"] == "maintenance" for r in audit)
        assert a.jwt.subject("alice") not in str(audit)
    with psycopg.connect(a.e.runtime) as c, pytest.raises(grants.Refused, match="INSTALLATION_OPERATOR"):
        grants.provision(c, a.e.tenant, user)
    with psycopg.connect(a.e.owner) as c, pytest.raises(grants.Refused, match="LINKED_ACCOUNT"):
        grants.provision(c, uuid4(), user, grant="can_git", person_id=uuid4())


def test_invalid_change_and_failed_audit_leave_no_grant(studio_business, capsys):
    a = studio_business
    user = uid(a, "requester")
    for bad in (["--grant", "all"], ["--grant", "can_git", "--grant", "can_contain"],
                ["--grant", "users.manage", "--revoke", "users.manage"]):
        assert grants.main(["--tenant", str(a.e.tenant), "--user-id", user, "--check", *bad]) == 2
        assert json.loads(capsys.readouterr().out) == {"refused": "INVALID_INPUT"}
    with psycopg.connect(a.e.owner, autocommit=True) as c:
        plan = grants.provision(c, a.e.tenant, user, grant="users.manage")
        with pytest.raises(grants.Refused, match="REASON_REQUIRED"):
            grants.provision(c, a.e.tenant, user, grant="users.manage", confirm=plan["confirm"],
                             apply=True, reason=" ")
        # A transaction-local constraint forces the actual audit INSERT to fail.
        with c.transaction():
            c.execute("ALTER TABLE public.audit_events ADD CONSTRAINT test_grant_audit "
                      "CHECK (action <> 'operator.authority.change') NOT VALID")
            try:
                with pytest.raises(psycopg.errors.CheckViolation):
                    grants.provision(c, a.e.tenant, user, grant="users.manage", confirm=plan["confirm"],
                                     apply=True, reason="maintenance")
                assert not c.execute("SELECT 1 FROM inv.business_admin_grants WHERE tenant_id=%s AND user_id=%s",
                                     (a.e.tenant, user)).fetchone()
            finally:
                c.execute("ALTER TABLE public.audit_events DROP CONSTRAINT test_grant_audit")


def test_warnings_follow_the_single_operator_rule_while_it_is_on(studio_business):
    """The two-person warnings would describe a rule that is off, and never count a second person."""
    sys.path.insert(0, str(ROOT / "tests"))
    import single_operator_db as single
    a = studio_business
    person = uuid4()
    for permission in ("can_contain", "can_approve", "can_git"):
        cli(a, "requester", permission, person=person)
    with psycopg.connect(a.e.owner, autocommit=True) as c:
        before = grants.provision(c, a.e.tenant, uid(a, "requester"))
        assert before["approvalMode"] == "independent-two"
        assert {"CONTAINMENT_NEEDS_TWO_OTHER_APPROVERS", "GIT_NEEDS_TWO_OTHER_PROJECT_APPROVERS"} <= set(before["warnings"])
        c.execute("UPDATE inv.project_grants SET can_approve=true WHERE tenant_id=%s AND subject_id=%s",
                  (a.e.tenant, a.jwt.subject("requester")))
        c.execute("UPDATE public.project_members SET role_code='owner' WHERE user_id=%s", (uid(a, "requester"),))
        single.enable_single(c, a.e.tenant, a.jwt.subject("requester"), person)
        now = grants.provision(c, a.e.tenant, uid(a, "requester"))
        assert now["approvalMode"] == "single-operator" and not [w for w in now["warnings"] if "TWO_OTHER" in w]
        assert "SINGLE_OPERATOR_CANNOT_APPROVE" not in now["warnings"]
        assert "GIT_NEEDS_SINGLE_OPERATOR_PROJECT_APPROVAL" not in now["warnings"]
        c.execute("UPDATE inv.project_grants SET can_approve=false WHERE tenant_id=%s AND subject_id=%s",
                  (a.e.tenant, a.jwt.subject("requester")))
        assert "GIT_NEEDS_SINGLE_OPERATOR_PROJECT_APPROVAL" in grants.provision(c, a.e.tenant, uid(a, "requester"))["warnings"]
        assert "SINGLE_OPERATOR_CANNOT_APPROVE" in grants.provision(
            c, a.e.tenant, uid(a, "requester"), revoke="can_approve")["warnings"]
