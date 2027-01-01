"""Disposable PostgreSQL and the configured portal API, with synthetic people."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
from pathlib import Path
import sys

import psycopg
import pytest

from inv.errors import DomainError
from test_approvals import challenge, request
from test_configured_server import running_server
from test_operator_grants import approval, api, business_login, studio_business, uid  # noqa: F401
from provision_project_role import Refused, provision
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import single_operator_db as single  # noqa: E402

pytestmark = pytest.mark.postgres


@pytest.fixture
def site(studio_business, tmp_path):
    a = studio_business
    with running_server(a.e, tmp_path, a.jwt, business=True) as client, psycopg.connect(a.e.owner, autocommit=True) as c:
        a.c = c
        a.tenant = a.e.tenant
        a.subject = a.jwt.subject("requester")
        a.person = uuid4()
        single.tenant_scope(c, a.tenant)

        def create(actor="requester", code=None, *, status=201):
            answer = client.post("/v1/projects", json={"code": code or "new-" + uuid4().hex, "displayName": "Trial"},
                                 headers=a.headers(actor, key=uuid4().hex))
            assert answer.status_code == status
            if status == 201:
                return answer.json()["projectId"]

        a.create = create
        yield a


def rights(a, project, actor="requester"):
    return a.c.execute("""SELECT can_request,can_approve,created_as_owner,single_approval_version
        FROM inv.project_grants WHERE tenant_id=%s AND project_id=%s AND subject_id=%s""",
        (a.tenant, project, a.jwt.subject(actor))).fetchone()


def enable(a):
    return single.enable_single(a.c, a.tenant, a.subject, a.person)


def test_creator_and_other_projects(site):
    a = site
    old = a.create()
    assert rights(a, old) == (True, False, True, None)
    version = enable(a)
    new = a.create()
    assert rights(a, new) == (True, True, True, version)
    assert rights(a, old) == (True, False, True, None)
    for actor in ("alice", "bob"):
        other = a.create(actor)
        assert rights(a, other, actor) == (True, False, True, None)
        assert rights(a, other) is None and rights(a, new, actor) is None
        assert a.client.get("/v1/projects/" + new + "/approvals", headers=a.headers(actor)).status_code == 403
    assert a.c.execute("""SELECT detail->>'projectId' FROM public.audit_events WHERE tenant_id=%s
        AND action='project.created' AND detail->>'singleOperatorApprovalGranted'='true'""",
        (a.tenant,)).fetchall() == [(new,)]
    a.c.execute("UPDATE inv.operator_grants SET can_approve=false WHERE tenant_id=%s AND subject_id=%s",
                (a.tenant, a.subject))
    assert rights(a, a.create()) == (True, False, True, None)


def test_reconcile_restore_and_replace(site):
    a = site
    old, manual = a.create(), a.create()
    a.c.execute("UPDATE inv.project_grants SET can_approve=true WHERE project_id=%s", (manual,))
    user = uid(a, "requester")

    def change(project, account=user, **opts):
        return provision(a.c, a.tenant, project=project, user=account, role="owner", single=True, **opts)

    with pytest.raises(Refused, match="SINGLE_OPERATOR_REQUIRED"):
        change(old)
    version = enable(a)
    new = a.create()
    with pytest.raises(Refused):
        change(a.create("alice"), uid(a, "alice"))
    assert not change(manual)["changes"] and rights(a, manual)[3] is None
    preview = change(old)
    assert preview["changes"][0]["singleApprovalVersion"] == version
    assert rights(a, old)[1] is False
    with pytest.raises(Refused, match="CHECK_AGAIN"):
        change(old, apply=True, confirm="wrong", reason="trial")
    params = dict(apply=True, confirm=preview["confirm"], reason="trial")
    assert change(old, **params)["applied"] and not change(old, **params)["applied"]
    assert a.c.execute("""SELECT count(*) FROM public.audit_events WHERE action='project.authority.change'
        AND detail->>'projectId'=%s AND detail->>'singleApprovalVersion'=%s""", (old, str(version))).fetchone() == (1,)
    assert rights(a, old) == (True, True, True, version)
    after = single.change_mode(a.c, a.tenant, "independent-two", version)
    revoked = a.c.execute("""SELECT revoked_project_approvals FROM inv.approval_mode_changes
        WHERE tenant_id=%s AND version=%s""", (a.tenant, after)).fetchone()[0]
    assert sorted(r["projectId"] for r in revoked) == sorted([old, new])
    assert rights(a, old) == rights(a, new) == (True, False, True, None)
    assert rights(a, manual) == (True, True, True, None)
    assert enable(a) == after + 1
    assert rights(a, old)[1] is False
    with pytest.raises(Refused, match="CHECK_AGAIN"):
        change(old, **params)
    single.change_mode(a.c, a.tenant, "independent-two", after + 1)
    next_version = single.enable_single(a.c, a.tenant, a.jwt.subject("alice"), uuid4())
    assert rights(a, a.create("alice"), "alice") == (True, True, True, next_version)
    assert rights(a, a.create())[1] is False and rights(a, new)[1] is False


def test_earlier_membership_loss_is_not_counted_again(site):
    a = site
    version = enable(a)
    project = a.create()
    assert rights(a, project) == (True, True, True, version)
    a.c.execute("DELETE FROM public.project_members WHERE project_id=%s", (project,))
    assert rights(a, project) == (False, False, True, version)
    after = single.change_mode(a.c, a.tenant, "independent-two", version)
    assert rights(a, project) == (False, False, True, None)
    assert a.c.execute("""SELECT revoked_project_approvals FROM inv.approval_mode_changes
        WHERE tenant_id=%s AND version=%s""", (a.tenant, after)).fetchone() == ([],)


def test_restore_keeps_manual_grant_but_refuses_self(site):
    a = site
    a.c.execute("UPDATE public.project_members SET role_code='owner' WHERE user_id=%s", (uid(a, "requester"),))
    assert rights(a, a.e.project) == (True, True, False, None)
    single.change_mode(a.c, a.tenant, "independent-two", enable(a))
    assert rights(a, a.e.project) == (True, True, False, None)
    row = request(a)
    with pytest.raises(DomainError, match="AUTH-0033"):
        challenge(a, row, "requester")


def test_audit_failure_and_mode_serialization(site):
    a = site
    version = enable(a)
    a.c.execute("""ALTER TABLE public.audit_events ADD CONSTRAINT fail_trial
        CHECK (action <> 'project.created') NOT VALID""")
    a.create(code="audit-error", status=500)
    assert not a.c.execute("SELECT FROM public.projects WHERE code='audit-error'").fetchall()
    a.c.execute("ALTER TABLE public.audit_events DROP CONSTRAINT fail_trial")
    with ThreadPoolExecutor(1) as pool:
        with a.c.transaction():
            single.change_mode(a.c, a.tenant, "independent-two", version)
            task = pool.submit(a.create)
            with pytest.raises(TimeoutError):
                task.result(timeout=0.15)
        assert rights(a, task.result(timeout=5)) == (True, False, True, None)
