"""Isolated GitHub runner. Pause between real renewal commit and mTLS delivery."""
from concurrent.futures import ThreadPoolExecutor
import os
from time import monotonic, sleep

import pytest
from inv.control import Control
from tools import screen_load
import test_live_renewal_load as live
from test_live_renewal_load import approval, storage, node_runtime, pytestmark, own, fleet  # noqa: F401


def test_issue_then_ack(fleet):
    assert os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
    a, nodes = fleet
    jobs = []
    probe = object.__new__(screen_load.Observation)
    probe.tenant, probe.project, probe.dsn = a.e.tenant, a.e.project, a.e.owner
    probe.workers, probe.colocated = [n.e.node for n in nodes], a.e.node
    assert len(probe.workers) == 4
    try:
        for i in range(10):
            own(a, "UPDATE inv.nodes SET heartbeat_at=clock_timestamp()")
            for send in a.renewer.sweep(a.e.tenant):
                send.result(timeout=10)
            jobs.append(live.start(a, nodes[i % 4], i))
        live.check_running(jobs)
        ids = [j.run["runId"] for j in jobs]
        probe.manifest = dict(screen=dict(runs=ids, eventRuns=[], policyRuns=[]))
        with pytest.raises(screen_load.plan.ManifestError, match="unrelated work"):
            probe.running()
        Control(a.e.db).cancel(a.people["requester"], a.e.project, a.run["runId"], a.run["version"], "unused")
        probe.running()
        limit = monotonic() + 15
        while True:
            own(a, "UPDATE inv.nodes SET heartbeat_at=clock_timestamp()")
            pair = a.renewer.sessions.renew(a.e.tenant)
            if pair:
                break
            assert monotonic() < limit
            sleep(.1)
        command, renewal = pair
        assert renewal is not None
        job = next(j for j in jobs if j.command["commandId"] == command)
        row = live.session(job)
        assert row["last_sequence"] == row["acked_sequence"] + 1 and row["acked_sequence"] > 0
        print("PROBE issued one pending, ten running", flush=True)
        with pytest.raises(screen_load.plan.ManifestError, match="running cohort differs|renewal"):
            probe.running()
        print("PROBE missing acknowledgement blocked", flush=True)
        def send():
            sleep(.18)
            return a.renewer._send(a.e.tenant, renewal["payload"]["nodeId"], [renewal])
        with ThreadPoolExecutor(1) as pool:
            sent = pool.submit(send)
            if os.getenv("PROBE_OLD"):
                with pytest.raises(screen_load.plan.ManifestError, match="running cohort differs"):
                    probe.running()
                print("PROBE old healthy renewal rejected", flush=True)
            else:
                probe.running()
                assert live.session(job)["acked_sequence"] == row["last_sequence"]
                print("PROBE waited for authentic confirmation", flush=True)
            assert sent.result(timeout=10) == 1
        probe.running()
        print("PROBE after ack accepted", flush=True)
        if not os.getenv("PROBE_OLD"):
            # No more renewals. Wait for a genuine database deadline.
            with probe.reader() as conn:
                remaining = conn.execute("""SELECT extract(epoch FROM min(last_not_after)-clock_timestamp()) AS t
                          FROM inv.execution_sessions WHERE tenant_id=%s AND run_id=ANY(%s)""",
                          (a.e.tenant, ids)).fetchone()["t"]
            assert 0 < remaining <= 50
            sleep(float(remaining) + .1)
            with pytest.raises(screen_load.plan.ManifestError, match="running cohort differs"):
                probe.running()
            print("PROBE expired rejected", flush=True)
    finally:
        for job in jobs:
            rid = job.run["runId"]
            version = a.e.runs.get(a.e.tenant, rid)["version"]
            Control(a.e.db).cancel(a.people["requester"], a.e.project, rid, version, "end-"+rid)
        deadline = monotonic() + 60
        while monotonic() < deadline:
            if live.count(a, "node_stop_receipts") == len(jobs):
                break
            if a.worker.once(a.e.tenant, control_only=True) == "idle":
                sleep(.1)
        assert live.count(a, "node_stop_receipts") == len(jobs)
        with a.e.db.transaction(a.e.tenant) as conn:
            assert not conn.execute("SELECT 1 FROM inv.resource_leases WHERE released_at IS NULL").fetchone()
        print("PROBE released",len(jobs),flush=True)
    with pytest.raises(screen_load.plan.ManifestError, match="running cohort differs"):
        probe.running()
    print("PROBE withdrawn rejected",flush=True)
