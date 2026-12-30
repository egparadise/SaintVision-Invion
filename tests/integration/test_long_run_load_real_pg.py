"""Control Plane share of the load targets: 50 executions on 4 Nodes (ADR-101, tests 16-18).

PostgreSQL, the worker loop and its thread counts are real.  Nodes are doubles that answer
after 20 ms and need one second to stop an execution, so the figures bound the Control
Plane only.  They are not the acceptance result; that needs real Nodes and containers.
"""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from threading import Event, Timer
from time import monotonic, sleep
from types import SimpleNamespace

import pytest

from inv.control import Control
from inv.ids import new_id
from inv.leases import Allocation
from inv.long_runs import RenewalWorker
from inv.tooling import NodePrincipal
from test_approvals import approval, challenge, count, decide, dispatch, request  # noqa: F401
from test_dispatch_queue import queued
from test_long_runs_real_pg import Node, long, own, prolong  # noqa: F401
from test_tool_admission import gateway  # noqa: F401

pytestmark = pytest.mark.postgres
TOTAL, NODES, LATENCY, STOP = 50, 4, 0.02, 1.0


class SlowNode(Node):
    def _enter(self, name, contract, value):
        sleep(LATENCY)
        super()._enter(name, contract, value)

    def long_cancel(self, channel, value):
        self._enter("cancel", "NodeCancelRequestV2", value)
        command = self.command(value)
        with self.lock:
            r = self.runs[command]
            if r["state"] == "running":
                r["state"] = "stopping"
                Timer(STOP, self.stop, (command, "cancelled"), {"reason": "cancelled", "code": 137}).start()
        return self._status(command)

    @staticmethod
    def command(value):
        from test_long_runs_real_pg import body

        return body(value["permit"])["claim"]["commandId"]


def add_node(a):
    e = SimpleNamespace(**vars(a.e))
    e.node, cpu, memory = new_id("nod"), new_id("res"), new_id("res")
    own(a, """INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch,clock_skew_seconds)
        VALUES(%s,%s,'online',%s,0)""", (e.tenant, e.node, e.epoch))
    for resource, kind in ((cpu, "cpu"), (memory, "memory")):
        own(a, "INSERT INTO inv.resources VALUES(%s,%s,%s,%s,100,100)", (e.tenant, resource, e.node, kind))
    own(a, """INSERT INTO inv.node_channels(tenant_id,node_id,recovery_epoch,version,endpoint,
        certificate_sha256,certificate_not_after,enabled) VALUES(%s,%s,%s,1,'https://127.0.0.1:9443',%s,
        clock_timestamp()+interval '1 hour',true)""", (e.tenant, e.node, e.epoch, "b" * 64))
    own(a, """INSERT INTO inv.node_execution_limits(tenant_id,node_id,protocol_max,max_concurrent,changed_by)
        VALUES(%s,%s,2,13,'operator')""", (e.tenant, e.node))
    return SimpleNamespace(e=e, node=NodePrincipal(e.tenant, e.node), resources=(cpu, memory))


def start(a, node, number):
    b = SimpleNamespace(**{**vars(a), "e": node.e, "node": node.node})
    b.run = a.e.runs.create(a.e.tenant, a.e.project)
    for target in ["validated", "planned"]:
        b.run = a.e.runs.transition(a.e.tenant, b.run["runId"], target, expected_version=b.run["version"])
    pending = request(b, key=f"load-request-{number}")
    for actor in ["alice", "bob"]:
        pending = decide(b, pending, actor, challenge(b, pending, actor), key=f"load-vote-{number}-{actor}")
    b.command = dispatch(b, pending, key=f"load-dispatch-{number}")
    leases = a.e.leases.reserve(a.e.tenant, a.e.project, b.run["runId"],
                                [Allocation(r, 1) for r in node.resources], key=f"load-{number}", ttl_seconds=60)
    b.proofs = {lease["leaseId"]: lease["fencingToken"] for lease in leases}
    queued(b)
    command = b.command["commandId"]
    assert a.worker.once(a.e.tenant, command_id=command) == "progress"
    own(a, "UPDATE inv.execution_deliveries SET next_attempt_at=clock_timestamp() WHERE phase='uncertain'")
    assert a.worker.once(a.e.tenant, command_id=command) == "progress"
    # The fixture approves 30 seconds; a job that reached its total has nothing to renew.
    prolong(b)
    return b


def percentile(values, share):
    return round(sorted(values)[max(0, int(len(values) * share + 0.999) - 1)], 2)


@pytest.mark.parametrize("lanes", [5, 16])
def test_fifty_renewals_and_fifty_cancellations(long, lanes):  # noqa: F811
    a = long
    a.fake = a.delivery.client = a.delivery.long_runs.client = SlowNode()
    a.renewer.close()
    a.renewer = RenewalWorker(a.e.db, a.fake, a.delivery.channels, a.authority)
    nodes = [add_node(a) for _ in range(NODES)]
    jobs = []
    for number in range(TOTAL):
        own(a, "UPDATE inv.nodes SET heartbeat_at=clock_timestamp()")
        # The renewal thread of a real worker keeps the earlier ones alive meanwhile.
        [s.result() for s in a.renewer.sweep(a.e.tenant)]
        jobs.append(start(a, nodes[number % NODES], number))
    assert {r["state"] for r in a.fake.runs.values()} == {"running"} and len(a.fake.runs) == TOTAL
    # All due at once: the worst case for one sweep.
    own(a, "UPDATE inv.execution_sessions SET next_renew_at=clock_timestamp()")
    began = monotonic()
    sends = a.renewer.sweep(a.e.tenant)
    committed = monotonic() - began
    confirmed = sum(s.result(timeout=30) for s in sends)
    renewed = monotonic() - began

    stop = Event()

    def consume():
        while not stop.is_set():
            outcome = a.worker.once(a.e.tenant, control_only=True)
            stop.wait(0.1 if outcome in {"stopped", "progress"} else 1.0)

    def cancel(job):
        version = a.e.runs.get(a.e.tenant, job.run["runId"])["version"]
        Control(a.e.db).cancel(a.people["requester"], a.e.project, job.run["runId"], version,
                               "load-cancel-" + job.run["runId"])

    with ThreadPoolExecutor(max_workers=lanes) as workers, ThreadPoolExecutor(max_workers=8) as users:
        for _ in range(lanes):
            workers.submit(consume)
        list(users.map(cancel, jobs))
        deadline = monotonic() + 60
        while monotonic() < deadline:
            with a.e.db.transaction(a.e.tenant) as conn:
                rows = conn.execute(
                    """SELECT run_id,max(released_at) AS t FROM inv.resource_leases GROUP BY run_id
                    HAVING bool_and(released_at IS NOT NULL)""").fetchall()
            if len(rows) == TOTAL:
                break
            sleep(0.1)
        stop.set()
    with a.e.db.transaction(a.e.tenant) as conn:
        # Written by the cancelling transaction itself; a later reading would hide its commit.
        accepted = {r["run_id"]: r["created_at"] for r in conn.execute(
            "SELECT run_id,created_at FROM inv.outbox WHERE event_type='inv.run.cancel_requested'")}
    assert len(accepted) == TOTAL
    waits = [(r["t"] - accepted[r["run_id"]]).total_seconds() for r in rows if r["run_id"] in accepted]
    figures = {"controlLanes": lanes, "executions": TOTAL, "nodes": NODES, "renewalCommitSeconds": round(committed, 2),
               "renewalConfirmedSeconds": round(renewed, 2), "renewalsConfirmed": confirmed,
               "cancelToLeaseReturnP50": percentile(waits, 0.5), "cancelToLeaseReturnP95": percentile(waits, 0.95),
               "cancelToLeaseReturnMax": percentile(waits, 1), "leasesNotReturned": TOTAL - len(waits),
               "nodeStopSeconds": STOP}
    print("LOAD " + json.dumps(figures))
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
            summary.write("`" + json.dumps(figures) + "`\n\n")
    assert confirmed == TOTAL and len(waits) == TOTAL
    assert len(a.fake.starts) == count(a, "execution_attempts") == count(a, "node_stop_receipts") == TOTAL
