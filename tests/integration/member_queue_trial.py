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
