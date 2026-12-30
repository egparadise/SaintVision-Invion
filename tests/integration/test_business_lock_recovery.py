"""An edit lock no binding uses: who may find it, who may release it and what ends it. Real PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from time import monotonic, sleep
from uuid import uuid4

import psycopg
import pytest

from inv.approvals import Principal
from inv.business_handoff import BusinessHandoff
from inv.containment import ContainmentReconciler
from inv.errors import DomainError
from test_business_handoff import (  # noqa: F401
    approval, business, gateway, node_runtime, prepare, pytestmark, release, remote, stop, storage,
    workspace_http)


def owner(a, sql, *params):
    with psycopg.connect(a.e.owner) as conn:
        cursor = conn.execute(sql, params)
        return cursor.fetchall() if cursor.description else None


def operator(a, name="stranger"):
    """A second person of this project who may request work, but holds no lock."""
    owner(a, "INSERT INTO public.project_members(tenant_id,project_id,user_id,role_code) VALUES(%s,%s,%s,'operator')",
          a.e.tenant, a.e.project, a.users[name])


def held(a):
    return owner(a, """SELECT count(*) FILTER (WHERE released_at IS NULL), count(*) FROM public.workspace_edit_locks
        WHERE run_id=%s""", a.run["runId"])[0]


def bindings(a):
    return owner(a, "SELECT count(*) FROM public.execution_bindings WHERE run_id=%s", a.run["runId"])[0][0]


def releases(a):
    """The audit record: which lock, by whom and why."""
    return [row[0] for row in owner(
        a, "SELECT payload FROM inv.outbox WHERE event_type='inv.workspace.editing_resumed' AND run_id=%s",
        a.run["runId"])]


def take(a, actor, key):
    return a.http.post(f"/v1/workspaces/{a.workspace_id}/edit-lock", json=a.stop_input, headers=a.headers(actor, key=key))


def bind(a, key="business-prepare"):
    return a.http.post(f"/v1/runs/{a.run['runId']}/bindings", json={
        "projectId": a.e.project, "lockId": a.lock["lockId"], "prepare": a.prepare_input}, headers=a.headers(key=key))


def cancel(a, actor="requester", key="cancel"):
    return a.http.post(a.url + "/cancel", json={"expectedVersion": a.run["version"]}, headers=a.headers(actor, key=key))


def current(a, actor="requester"):
    response = a.http.get(a.url + "/resumptions/current", headers=a.headers(actor))
    assert response.status_code == 200, response.text
    return response


def test_only_one_of_two_people_gets_the_lock(business):
    a = business
    operator(a)
    together = Barrier(2)

    def press(actor):
        together.wait()
        return take(a, actor, "lock-" + actor)

    with ThreadPoolExecutor(max_workers=2) as pool:
        answers = dict(zip(("requester", "stranger"), pool.map(press, ("requester", "stranger"))))
    assert sorted(r.status_code for r in answers.values()) == [201, 409], {k: r.text for k, r in answers.items()}
    winner, loser = sorted(answers, key=lambda name: answers[name].status_code)
    assert answers[loser].json()["code"] == "GRAPH-0003"
    lock = answers[winner].json()
    assert held(a) == (1, 1) and lock["lockId"] not in answers[loser].text
    # The refused person left nothing behind and their repeated request changes nothing.
    assert take(a, loser, "lock-" + loser).status_code == 409
    assert take(a, winner, "lock-" + winner).json() == lock and held(a) == (1, 1)


def test_a_binding_whose_answer_was_lost_is_the_only_one(business):
    a = business
    stop(a)
    first = bind(a)
    assert first.status_code == 201, first.text
    # The browser never saw that answer. It repeats its request; a new session makes another one.
    assert bind(a).json() == first.json()
    assert bind(a, key="another-session").status_code == 409
    assert bindings(a) == 1 and held(a) == (1, 1)
    assert owner(a, "SELECT count(*) FROM inv.approval_requests WHERE run_id=%s AND status='pending'", a.run["runId"]) == [(1,)]
    view = current(a).json()
    assert view["preparedResumeId"] == first.json()["resumeId"] and view["editLock"] is None


def test_only_the_holder_learns_about_an_unbound_lock_and_continues_with_it(business):
    a = business
    operator(a)
    before = current(a, "stranger").json()
    assert current(a).json()["editLock"] is None
    stop(a)
    assert current(a).json()["editLock"] == {"lockId": a.lock["lockId"], "checkoutId": a.checkout_id}
    assert current(a, "stranger").json() == before
    # A new browser session knows only this answer; it binds with the lock instead of asking for another.
    assert take(a, "requester", "after-a-new-login").status_code == 409
    prepare(a)
    assert current(a).json()["editLock"] is None and bindings(a) == 1 and held(a) == (1, 1)


def test_cancelling_releases_an_unbound_lock_and_records_who_and_why(business):
    a = business
    operator(a)
    stop(a)
    assert release(a, "stranger").status_code == 403 and held(a) == (1, 1)
    response = cancel(a, "stranger")
    assert response.status_code == 200, response.text
    assert held(a) == (0, 1)
    record = {"lockId": a.lock["lockId"], "releasedBy": a.jwt.subject("stranger"), "reason": "run_cancelled"}
    assert releases(a) == [record]
    assert cancel(a, "stranger").json() == response.json()
    assert bind(a).status_code in (403, 409) and bindings(a) == 0
    # Releasing it again stays harmless and adds no second record.
    assert release(a).status_code == 200 and releases(a) == [record]


def test_the_kill_switch_releases_the_unbound_lock_of_a_run_it_ends(business):
    a = business
    stop(a)
    owner(a, "UPDATE inv.tenant_controls SET kill_switch=true WHERE tenant_id=%s", a.e.tenant)
    assert ContainmentReconciler(a.e.db).once(a.e.tenant) == "cancelled"
    assert held(a) == (0, 1)
    assert releases(a) == [{"lockId": a.lock["lockId"], "releasedBy": "containment-reconciler:v1", "reason": "kill_switch"}]


@pytest.mark.parametrize("order", [("bind", "cancel"), ("cancel", "bind")], ids="-then-".join)
def test_a_binding_and_a_cancellation_never_both_succeed(business, order):
    a = business
    operator(a)
    stop(a)
    requests = {"bind": lambda: bind(a), "cancel": lambda: cancel(a, "stranger")}

    def waiting(count):
        limit = monotonic() + 20
        while owner(a, """SELECT count(*) FROM pg_stat_activity
                WHERE datname=current_database() AND wait_event_type='Lock'""")[0][0] != count:
            assert monotonic() < limit, "the request did not reach the Run lock"
            sleep(0.05)

    with ThreadPoolExecutor(max_workers=2) as pool:
        # Both really meet at the Run lock; PostgreSQL then serves them in the order they arrived.
        with psycopg.connect(a.e.owner) as gate:
            gate.execute("SELECT 1 FROM inv.runs WHERE run_id=%s FOR UPDATE", (a.run["runId"],))
            answers = {}
            for position, name in enumerate(order, 1):
                answers[name] = pool.submit(requests[name])
                waiting(position)
        first, second = (answers[name].result(timeout=60) for name in order)
    assert first.status_code in (200, 201), first.text
    assert second.status_code in (403, 409), second.text
    state = owner(a, "SELECT state FROM inv.runs WHERE run_id=%s", a.run["runId"])[0][0]
    if order[0] == "bind":
        assert (bindings(a), held(a), state) == (1, (1, 1), "awaiting_approval")
        assert releases(a) == []
    else:
        assert (bindings(a), held(a), state) == (0, (0, 1), "cancelled")
        assert [r["reason"] for r in releases(a)] == ["run_cancelled"]


def leave_project(a):
    owner(a, "DELETE FROM public.project_members WHERE user_id=%s", a.users["requester"])


def test_a_holder_who_lost_the_project_only_releases_the_lock(business):
    a = business
    operator(a)
    stop(a)
    leave_project(a)
    assert bind(a).status_code == 403 and bindings(a) == 0
    assert a.http.get(a.url + "/resumptions/current", headers=a.headers()).status_code == 403
    assert release(a, "stranger").status_code == 403 and held(a) == (1, 1)
    # The same subject of another organization does not reach the lock at all.
    with pytest.raises(DomainError) as other:
        BusinessHandoff(a.service).release(
            Principal(a.e.other, a.jwt.subject("requester")), a.lock["lockId"], str(uuid4()))
    assert other.value.status == 404 and held(a) == (1, 1)
    first = release(a)
    assert first.status_code == 200, first.text
    assert held(a) == (0, 1) and release(a).json() == first.json()
    assert releases(a) == [{"lockId": a.lock["lockId"], "releasedBy": a.jwt.subject("requester"),
                            "reason": "holder_after_losing_project"}]


@pytest.mark.parametrize("blocked", ["suspended", "unmapped"])
def test_a_blocked_account_releases_nothing_and_the_run_can_still_be_cancelled(business, blocked):
    a = business
    operator(a)
    stop(a)
    leave_project(a)
    if blocked == "suspended":
        owner(a, "UPDATE public.users SET status='suspended' WHERE user_id=%s", a.users["requester"])
    else:
        owner(a, "UPDATE inv.business_subjects SET enabled=false WHERE user_id=%s", a.users["requester"])
    assert release(a).status_code in (401, 403) and held(a) == (1, 1)
    assert cancel(a, "stranger").status_code == 200 and held(a) == (0, 1)


def test_losing_the_project_never_releases_a_bound_lock(business):
    a = business
    stop(a)
    prepare(a)
    leave_project(a)
    refused = release(a)
    assert refused.status_code == 403 and refused.json()["code"] == "AUTH-0030", refused.text
    assert held(a) == (1, 1) and releases(a) == []
