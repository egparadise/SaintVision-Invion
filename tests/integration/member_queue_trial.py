import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import pytest
from business_start_support import call, own
from test_business_start_real_pg import linked
from inv.business_auth import kernel_grant
from inv.errors import DomainError


@pytest.mark.parametrize("load", ["screen", "stream", "overlap"])
def test_progress(linked, load):
    a = linked
    member = a.users["alice"]
    key = uuid4().hex
    target = a.base + "/members/" + member
    stop = Event()

    def reader(ready):
        n = 0
        while not stop.is_set():
            if load == "overlap":
                try:
                    with a.e.db.transaction(a.e.tenant) as conn:
                        kernel_grant(conn, a.project, a.jwt.subject("alice"))
                        ready.set()
                        stop.wait(.25)
                except DomainError as exc:
                    assert exc.status == 503
                    stop.wait(.005)
            else:
                r = call(a, "GET", a.base + "/approvals", actor="alice")
                assert r.status_code in (200, 403, 503)
                ready.set()
                if load == "screen":
                    stop.wait(2)
            n += 1
        return n

    with ThreadPoolExecutor(6) as pool:
        signals = [Event() for _ in range({"screen": 1, "stream": 6, "overlap": 6}[load])]
        tasks = []
        try:
            for ready in signals:
                tasks.append(pool.submit(reader, ready))
                assert ready.wait(5)
                if load == "overlap":
                    time.sleep(.04)
            start = time.monotonic()
            response = call(a, "DELETE", target, key=key)
            elapsed = time.monotonic() - start
        finally:
            stop.set()
        reads = sum(t.result(timeout=6) for t in tasks)
    print("REMOVAL", load, response.status_code, "seconds", elapsed, "reads", reads, flush=True)
    if response.status_code == 503:
        assert response.json()["retryable"] and response.json()["code"] == "SYS-0001"
        call(a, "GET", a.base + "/approvals", actor="alice", status=200)
        call(a, "DELETE", target, key=key, status=200)
    else:
        assert response.status_code == 200
    call(a, "DELETE", target, key=key, status=200)
    call(a, "GET", a.base + "/approvals", actor="alice", status=403)
    assert own(a, "SELECT count(*) FROM public.audit_events WHERE tenant_id=%s AND action='project.member.removed'",
               (a.e.tenant,)) == [(1,)]
    assert response.status_code == 200


def test_urgent_and_unrelated_work_while_removal_has_the_gate(linked):
    import psycopg
    from business_start_support import new_request, prepare
    from inv.approvals import Principal
    from test_operator_quarantine import test_quarantine_order_and_admission as quarantine

    a = linked
    a.people = {n: Principal(a.e.tenant, a.jwt.subject(n)) for n in a.users}
    run, body = new_request(a)
    row = prepare(a, run, body, status=201).json()["approval"]
    cancel = call(a, "POST", a.base + "/runs", {}, status=201).json()
    with psycopg.connect(a.e.owner) as holder:
        holder.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                       (f"member-remove:{a.e.tenant}:{a.project}:{a.users['alice']}",))
        start = time.monotonic()
        call(a, "GET", a.base + "/approvals", actor="alice", status=503)
        url = f"{a.base}/approvals/{row['approvalId']}"
        nonce = call(a, "POST", url + "/challenge", {}, "bob", status=200).json()["nonce"]
        call(a, "POST", url + "/decision", {"decision": "approve", "nonce": nonce,
             "actionDigest": row["actionDigest"]}, "bob", status=200)
        print("REMOVAL independent approval", time.monotonic() - start)
        start = time.monotonic()
        answer = call(a, "POST", f"{a.base}/runs/{cancel['runId']}/cancel",
                      {"expectedVersion": cancel["version"]}, status=200)
        assert answer.json()["state"] == "cancelled"
        print("REMOVAL cancel", time.monotonic() - start)
        start = time.monotonic()
        quarantine(a, True, "stop-not-confirmed")
        print("REMOVAL quarantine including two votes", time.monotonic() - start)
