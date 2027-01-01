"""One disposable host only. Never supplies a physical acceptance verdict."""
from contextvars import ContextVar
from functools import wraps
import json
from math import ceil
from pathlib import Path
from time import perf_counter as clock, sleep
from types import SimpleNamespace

import anyio
import httpx
import psycopg
from inv.app import create_app
from inv.control import Control
from jwt_support import jwt_fixture
from test_five_node_http_adapter_live import LiveServer
import test_live_renewal_load as live
from test_live_renewal_load import approval, storage, node_runtime, pytestmark, own

current = ContextVar("measurement", default=None)


def observe(app, patch, rows):
    def instrument(owner, attr, field):
        original = getattr(owner, attr)

        @wraps(original)
        def measured(*args, **kwargs):
            row = current.get()
            if row is None:
                return original(*args, **kwargs)
            start = clock()
            try:
                return original(*args, **kwargs)
            finally:
                row[field] += 1000 * (clock() - start)
                if field == "sql":
                    row["statements"] += 1

        patch.setattr(owner, attr, measured)

    instrument(psycopg, "connect", "connect")
    instrument(psycopg.Cursor, "execute", "sql")
    instrument(psycopg.Connection, "commit", "commit")
    dispatch = anyio.to_thread.run_sync

    async def queued(fn, *args, **kw):
        row = current.get()
        if row is None:
            return await dispatch(fn, *args, **kw)
        start = clock()

        def entered(*a):
            row["threadQueue"] += (clock() - start) * 1000
            return fn(*a)

        return await dispatch(entered, *args, **kw)

    patch.setattr(anyio.to_thread, "run_sync", queued)

    async def measured(scope, receive, send):
        if scope["type"] != "http":
            return await app(scope, receive, send)
        row = dict(connect=0, sql=0, statements=0, commit=0, threadQueue=0)
        token = current.set(row)
        start = clock()

        async def capture(message):
            if message["type"] == "http.response.body" and not message.get("more_body"):
                row["server"] = (clock() - start) * 1000
                row["db"] = row["sql"] + row["commit"]
                row["appResidual"] = row["server"] - row["db"] - row["connect"] - row["threadQueue"]
                rows.append(dict(row))
            await send(message)

        try:
            await app(scope, receive, capture)
        finally:
            current.reset(token)

    return measured


def sample(a, nodes, jobs, patch, path):
    jwt = jwt_fixture(path, a.e.tenant)
    own(a, """INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,can_request,can_approve)
               VALUES (%s,%s,%s,true,true)""", (a.e.tenant, a.e.project, jwt.subject("reader")))
    rows = []
    server = LiveServer(observe(create_app(a.e.db, jwt.auth), patch, rows))
    server.start()
    ids = [j.run["runId"] for j in jobs]

    def verify():
        live.check_running(jobs)
        assert len(nodes) == 5 and all(n.ready() for n in nodes)
        assert len(set(ids)) == 10
        assert all(a.e.runs.get(a.e.tenant, rid)["state"] == "running" for rid in ids)

    try:
        with httpx.Client(base_url=server.origin + "/v1/projects/" + a.e.project + "/",
                          headers={"Authorization": "Bearer " + jwt.token("reader")}) as http:
            verify()
            for i in range(30):
                rid = ids[i % 10]
                for label, url in (("list", "runs"), ("detail", "runs/" + rid),
                                   ("logs", "runs/" + rid + "/logs"), ("approvals", "approvals")):
                    before = len(rows)
                    start = clock()
                    result = http.get(url)
                    elapsed = (clock() - start) * 1000
                    assert len(rows) == before + 1
                    rows[-1].update(route=label, http=elapsed, outside=elapsed-rows[-1]["server"],
                                    status=result.status_code)
                    if result.status_code != 200:
                        print("HTTP error", label, result.status_code, result.json().get("code"))
                if i % 10 == 9:
                    verify()
                    for send in a.renewer.sweep(a.e.tenant):
                        send.result(timeout=10)
        for label in ("list", "detail", "logs", "approvals", "all"):
            group = [r for r in rows if r["route"] == label or label == "all"]
            p95 = {k: round(sorted(r[k] for r in group)[ceil(len(group)*.95)-1], 3)
                   for k in group[0] if k not in {"route", "status"}}
            print("REFERENCE", label, len(group), p95, flush=True)
        assert len(rows) == 120 and all(r["status"] == 200 and r["statements"] for r in rows)
    finally:
        server.stop()
        Path("dist/read-ten.json").write_text(json.dumps({"scope":"single-host-reference-ms","rows":rows}))


def test_screen_reads_ten_running(node_runtime, storage, tmp_path, monkeypatch):
    # Use the default fixture node for the fifth service, with four execution workers.
    original = live.add_node
    added = []

    def add(a):
        if len(added) == 4:
            return SimpleNamespace(e=a.e, node=a.node, resources=(a.e.resource, a.memory))
        added.append(original(a))
        return added[-1]

    with monkeypatch.context() as setup:
        setup.setattr(live, "NODES", 5)
        setup.setattr(live, "add_node", add)
        fleet = live.fleet.__wrapped__(node_runtime, storage)
        a, nodes = next(fleet)
    jobs = []
    try:
        for i in range(10):
            own(a, "UPDATE inv.nodes SET heartbeat_at=clock_timestamp()")
            for send in a.renewer.sweep(a.e.tenant):
                send.result(timeout=10)
            jobs.append(live.start(a, nodes[i % 4], i))
        with monkeypatch.context() as patch:
            sample(a, nodes, jobs, patch, tmp_path)
    finally:
        try:
            for job in jobs:
                rid = job.run["runId"]
                version = a.e.runs.get(a.e.tenant, rid)["version"]
                Control(a.e.db).cancel(a.people["requester"], a.e.project, rid, version, "end-"+rid)
            deadline = clock() + 60
            while clock() < deadline:
                if live.count(a, "node_stop_receipts") == len(jobs):
                    break
                if a.worker.once(a.e.tenant, control_only=True) == "idle":
                    sleep(.1)
            assert live.count(a, "node_stop_receipts") == len(jobs)
            with a.e.db.transaction(a.e.tenant) as conn:
                assert not conn.execute("SELECT 1 FROM inv.resource_leases WHERE released_at IS NULL").fetchone()
            print("RELEASED", len(jobs), flush=True)
        finally:
            fleet.close()
