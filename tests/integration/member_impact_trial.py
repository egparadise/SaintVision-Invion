"""Paired disposable comparison only. No physical fleet or release performance claim."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier, Event, Thread
from time import monotonic, sleep
from uuid import uuid4
import os

import psycopg
import pytest
from business_start_support import call, new_request, own, prepare
from inv.approvals import Principal
from inv.business_auth import kernel_grant
from test_business_start_real_pg import linked
from test_containment import approval, remote, node_runtime
import test_containment as containment
from test_operator_quarantine import test_quarantine_order_and_admission as quarantine

pytestmark = pytest.mark.postgres
updated = os.environ["IMPACT_REV"] == "change"


def stamp(name, start, **fields):
    print("IMPACT", name, "ms", round(1000*(monotonic()-start), 3), fields, flush=True)


@pytest.fixture(autouse=True)
def pressure(env):
    """Use one autocommit monitor. Never output queries, IDs, or connection strings."""
    with psycopg.connect(env.owner, autocommit=True) as db:
        end = Event()
        samples = []
        def record():
            while not end.is_set():
                samples.append(db.execute("""SELECT count(*),count(*) FILTER (WHERE wait_event_type='Lock')
                    FROM pg_stat_activity WHERE backend_type='client backend'""").fetchone())
                end.wait(.025)
        def deadlocks():
            return db.execute("SELECT deadlocks FROM pg_stat_database WHERE datname=current_database()").fetchone()[0]
        before = deadlocks()
        worker = Thread(target=record)
        worker.start()
        try:
            yield
        finally:
            end.set()
            worker.join()
            limit = db.execute("SHOW max_connections").fetchone()[0]
            delta = deadlocks()-before
            print("IMPACT sessions", max(x[0] for x in samples), "limit", limit,
                  "lock_waiters", max(x[1] for x in samples), "deadlocks", delta, flush=True)
            assert delta == 0


def burst(name, fn, expected):
    barrier = Barrier(50)
    def run(i):
        barrier.wait(timeout=30)
        tick = monotonic()
        response = fn(i)
        return (monotonic()-tick)*1000, response
    with ThreadPoolExecutor(50) as pool:
        rows = list(pool.map(run, range(50)))
    ms = sorted(t for t, _ in rows)
    codes = Counter(r.status_code for _, r in rows)
    print("IMPACT burst", name, "P95ms", round(ms[47],3), "max", round(ms[-1],3), dict(codes), flush=True)
    assert codes == {expected:50}
    return [r.json() for _,r in rows]


def test_api_bursts(linked):
    a = linked
    path = a.base+"/runs"
    runs = burst("submit", lambda _: call(a,"POST",path,{}), 201)
    assert len({r["runId"] for r in runs}) == 50
    def read(i, actor):
        return call(a,"GET",path+"/"+runs[i]["runId"],actor=actor)
    burst("one_reader",lambda i: read(i,"requester"),200)
    burst("three_readers",lambda i: read(i,("requester","alice","bob")[i%3]),200)
    cancelled = burst("cancel",lambda i: call(a,"POST",path+"/"+runs[i]["runId"]+"/cancel",
                       {"expectedVersion":runs[i]["version"]}),200)
    assert all(row["state"]=="cancelled" and not row["resourceReleasePending"] for row in cancelled)


def test_reader_overlap_and_scope(linked):
    a = linked
    # Two actual projects for the same account. Tenant and user variations also
    # exercise the exact server key expression in PostgreSQL, not a client hash.
    other = call(a,"POST","/v1/projects",{"code":"other-"+uuid4().hex[:8],"displayName":"Other"},status=201).json()["projectId"]
    call(a,"PUT",f"/v1/projects/{other}/members/{a.users['alice']}",{"roleCode":"approver"},status=200)
    import provision_account
    with psycopg.connect(a.e.owner,autocommit=True) as c:
        provision_account.apply(c,reason="paired read",tenant=str(a.e.tenant),project=other,
                                user=a.users["alice"],subject=a.jwt.subject("alice"),grant="approve")
    keys = own(a,"""SELECT count(*),count(DISTINCT hashtextextended(
        'member-remove:'||t||':'||p||':'||u,0)) FROM unnest(%s::text[]) t
        CROSS JOIN unnest(%s::text[]) p CROSS JOIN unnest(%s::text[]) u""",
        ([str(a.e.tenant),str(a.e.other)], [a.project,other], list(a.users.values())))
    assert keys == [(12,12)]
    with a.e.db.transaction(a.e.tenant) as locked:
        assert kernel_grant(locked,a.project,a.jwt.subject("alice"))["enabled"]
        stamp_start=monotonic()
        for actor in ("alice","bob"):
            call(a,"GET",a.base+"/approvals",actor=actor,status=200)
        stamp("compatible_reads",stamp_start,unique_keys=12)
    with psycopg.connect(a.e.owner) as holder:
        holder.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                       (f"member-remove:{a.e.tenant}:{a.project}:{a.users['alice']}",))
        call(a,"GET",a.base+"/approvals",actor="alice",status=503 if updated else 200)
        call(a,"GET",a.base+"/approvals",actor="bob",status=200)
        call(a,"GET",f"/v1/projects/{other}/approvals",actor="alice",status=200)
    call(a,"GET",a.base+"/approvals",actor="alice",status=200)


@contextmanager
def held_removal(a, monkeypatch, after_project=False):
    """Pause a real DELETE before or after its existing project-row lock."""
    from saintvision.services import settings
    reached, resume = Event(), Event()
    original = settings.lock_project
    def pause(*args, **kwargs):
        if after_project:
            result = original(*args, **kwargs)
        reached.set()
        assert resume.wait(30)
        return result if after_project else original(*args, **kwargs)
    with monkeypatch.context() as patch, ThreadPoolExecutor(1) as pool:
        patch.setattr(settings,"lock_project",pause)
        begin=monotonic()
        future=pool.submit(call,a,"DELETE",a.base+"/members/"+a.users["alice"])
        try:
            assert reached.wait(5)
            yield
            assert not future.done()
        finally:
            resume.set()
            response=future.result(timeout=6)
            stamp("delete",begin,after_project=after_project,status=response.status_code)
            assert response.status_code==200
    call(a,"GET",a.base+"/approvals",actor="alice",status=403)


def test_unrelated_actions(linked,monkeypatch):
    a=linked
    a.people={n:Principal(a.e.tenant,a.jwt.subject(n)) for n in a.users}
    run,body=new_request(a)
    row=prepare(a,run,body,status=201).json()["approval"]
    other=call(a,"POST",a.base+"/runs",{},status=201).json()
    with held_removal(a,monkeypatch):
        tick=monotonic()
        r=call(a,"GET",a.base+"/approvals",actor="alice",status=503 if updated else 200)
        stamp("target",tick,status=r.status_code)
        if updated:
            assert r.json()["retryable"]
        burst("other_during_delete",lambda _: call(a,"GET",a.base+"/approvals",actor="bob"),200)
        tick=monotonic()
        url=f"{a.base}/approvals/{row['approvalId']}"
        nonce=call(a,"POST",url+"/challenge",{},"bob",status=200).json()["nonce"]
        call(a,"POST",url+"/decision",{"decision":"approve","nonce":nonce,
             "actionDigest":row["actionDigest"]},"bob",status=200)
        stamp("approval",tick)
        tick=monotonic()
        call(a,"POST",f"{a.base}/runs/{other['runId']}/cancel",{"expectedVersion":other["version"]},status=200)
        stamp("other_cancel",tick)
        tick=monotonic()
        quarantine(a,True,"stop-not-confirmed")
        stamp("quarantine_with_votes",tick)


def test_project_row_scope(linked,monkeypatch):
    a=linked
    with ThreadPoolExecutor(1) as pool:
        with held_removal(a,monkeypatch,after_project=True):
            tick=monotonic()
            f=pool.submit(call,a,"GET",a.base+"/approvals",actor="bob")
            sleep(.25)
            print("IMPACT project_row_pending_250ms",not f.done(),flush=True)
        status=f.result().status_code
        stamp("other_after_project",tick,status=status)
        assert status==200


def test_running_kill_during_removal(linked,remote,monkeypatch):
    original=containment.change
    def timed(a,operation,*args,**kwargs):
        tick=monotonic()
        result=original(a,operation,*args,**kwargs)
        if operation=="kill":
            stamp("kill",tick)
        return result
    monkeypatch.setattr(containment,"change",timed)
    with held_removal(linked,monkeypatch):
        tick=monotonic()
        containment.test_running_kill_preempts_network_call_and_releases_only_after_real_stop(remote)
        stamp("kill_scenario_with_stop_receipt",tick)


def test_extended_project_lock(linked,monkeypatch):
    """Measure a deliberately stalled existing project row, without changing any timeout."""
    a=linked
    a.people={n:Principal(a.e.tenant,a.jwt.subject(n)) for n in a.users}
    run,body=new_request(a)
    row=prepare(a,run,body,status=201).json()["approval"]
    url=f"{a.base}/approvals/{row['approvalId']}"
    nonce=call(a,"POST",url+"/challenge",{},"bob",status=200).json()["nonce"]
    vote={"decision":"approve","nonce":nonce,"actionDigest":row["actionDigest"]}
    other=call(a,"POST",a.base+"/runs",{},status=201).json()
    checks={
        "read": ("GET",a.base+"/approvals",None,"bob",uuid4().hex),
        "approve": ("POST",url+"/decision",vote,"bob",uuid4().hex),
        "cancel": ("POST",f"{a.base}/runs/{other['runId']}/cancel",
                   {"expectedVersion":other["version"]},"requester",uuid4().hex),
    }
    def invoke(name):
        tick=monotonic()
        response=call(a,*checks[name])
        stamp("stalled_"+name,tick,status=response.status_code,code=response.json().get("code"))
        return response
    with held_removal(a,monkeypatch,after_project=True):
        with ThreadPoolExecutor(3) as pool:
            answers=list(pool.map(invoke,checks))
        tick=monotonic()
        quarantine(a,True,"stop-not-confirmed")
        stamp("stalled_quarantine",tick)
    for name,answer in zip(checks,answers):
        if answer.status_code==503:
            assert answer.json()["retryable"] and answer.json()["code"]=="RES-0007"
            call(a,*checks[name],status=200)
        else:
            assert answer.status_code==200
    print("IMPACT after_release all successful",flush=True)
