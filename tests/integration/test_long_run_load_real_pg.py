"""Control Plane and PostgreSQL load measurements; Node doubles are not acceptance evidence."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime
import json
import os
from pathlib import Path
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
from tools.long_run_load import cancellation_summary, renewal_summary

pytestmark = pytest.mark.postgres
TOTAL, NODES, LATENCY, STOP = 50, 4, 0.02, 1.0


class SlowNode(Node):
    def __init__(self):
        super().__init__()
        self.renewal_observations = []

    def _enter(self, name, contract, value):
        sleep(LATENCY)
        super()._enter(name, contract, value)

    def long_renew(self, channel, items):
        began = monotonic()
        result = super().long_renew(channel, items)
        self.renewal_observations.append({
            "began": began, "ended": monotonic(), "items": deepcopy(result["items"]),
        })
        return result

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
    prolong(b)
    return b


def percentile(values, share):
    if not values:
        return None
    return sorted(values)[max(0, int(len(values) * share + 0.999) - 1)]


def database_metrics(a):
    with a.e.db.transaction(a.e.tenant) as conn:
        activity = conn.execute(
            "SELECT count(*) AS total,count(*) FILTER (WHERE state='active') AS active "
            "FROM pg_catalog.pg_stat_activity WHERE datname=current_database()"
        ).fetchone()
        database = conn.execute(
            "SELECT xact_commit,xact_rollback,blks_read,blks_hit FROM pg_catalog.pg_stat_database "
            "WHERE datname=current_database()"
        ).fetchone()
    return {
        "connections": activity["total"], "activeConnections": activity["active"],
        "xactCommit": database["xact_commit"], "xactRollback": database["xact_rollback"],
        "blocksRead": database["blks_read"], "blocksHit": database["blks_hit"],
    }


def publish(figures, name):
    figures = {
        "schemaVersion": "long-run-control-plane-load:1", "dataClass": "synthetic",
        "measurementScope": "CONTROL_PLANE_POSTGRES_WITH_NODE_DOUBLE", "realNode": False,
        "fiveNodeLoadTest": False, "operationalAcceptance": False, **figures,
    }
    print("LOAD " + json.dumps(figures))
    output = os.getenv("LONG_RUN_LOAD_REPORT")
    if output:
        path = Path(output)
        path = path.with_name(path.stem + "-" + name + path.suffix)
        path.write_text(json.dumps(figures, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
            summary.write("`" + json.dumps(figures) + "`\n\n")


def install_node(a):
    a.fake = a.delivery.client = a.delivery.long_runs.client = SlowNode()
    a.renewer.close()
    a.renewer = RenewalWorker(a.e.db, a.fake, a.delivery.channels, a.authority)


def test_thirteen_concurrent_renewals_on_one_node(long):  # noqa: F811
    a = long
    install_node(a)
    node = add_node(a)
    jobs = []
    for number in range(13):
        own(a, "UPDATE inv.nodes SET heartbeat_at=clock_timestamp()")
        [s.result() for s in a.renewer.sweep(a.e.tenant)]
        jobs.append(start(a, node, number))
    assert len(a.fake.runs) == 13 and {r["state"] for r in a.fake.runs.values()} == {"running"}
    before = database_metrics(a)
    committed_rounds, confirmed_rounds, confirmed_counts, samples = [], [], [], []
    previous_acceptance = {}
    for renewal_round in range(1, 4):
        own(a, "UPDATE inv.execution_sessions SET next_renew_at=clock_timestamp()")
        began = monotonic()
        sends = a.renewer.sweep(a.e.tenant)
        committed_rounds.append(monotonic() - began)
        confirmed_counts.append(sum(s.result(timeout=30) for s in sends))
        confirmed_rounds.append(monotonic() - began)
        observation = a.fake.renewal_observations[-1]
        for ack in observation["items"]:
            accepted_at = observation["ended"] if ack["result"] == "accepted" else None
            samples.append({
                "commandId": ack["commandId"], "sequence": ack["sequence"], "round": renewal_round,
                "runningAt": previous_acceptance.get(ack["commandId"], observation["began"]),
                "startedAt": observation["began"], "acceptedAt": accepted_at, "result": ack["result"],
            })
            if accepted_at is not None:
                previous_acceptance[ack["commandId"]] = accepted_at
    after = database_metrics(a)
    measured = renewal_summary(samples, expected_rounds=3)
    publish({
        "status": measured["status"], "controlLanes": 8, "executions": 13, "nodes": 1, "renewalRounds": 3,
        "renewalSchedule": "FORCED_DUE_BACK_TO_BACK_NOT_10_SECOND_CADENCE",
        "renewalCommitSeconds": committed_rounds, "renewalConfirmedSeconds": confirmed_rounds,
        "renewalsConfirmed": sum(confirmed_counts), "maxRenewalRoundTripSeconds": measured["maxRoundTripSeconds"],
        "p95RenewalRoundTripSeconds": measured["p95RoundTripSeconds"],
        "maxBackToBackRenewalProcessingIntervalSeconds": measured["maxRenewalIntervalSeconds"],
        "intervalBasis": "PREVIOUS_ACCEPT_OR_REQUEST_START_FOR_FIRST_FORCED_ROUND",
        "missingSampleCount": measured["missingSampleCount"],
        "databaseBefore": before, "databaseAfter": after,
    }, "renewal-13")
    assert confirmed_counts == [13, 13, 13] and len(jobs) == 13
    assert len(a.fake.renewal_observations) == 3
    assert len(a.fake.starts) == count(a, "execution_attempts") == 13


@pytest.mark.parametrize("lanes", [5, 16])
def test_fifty_renewals_and_fifty_cancellations(long, lanes):  # noqa: F811
    a = long
    install_node(a)
    nodes = [add_node(a) for _ in range(NODES)]
    jobs = []
    for number in range(TOTAL):
        own(a, "UPDATE inv.nodes SET heartbeat_at=clock_timestamp()")
        [s.result() for s in a.renewer.sweep(a.e.tenant)]
        jobs.append(start(a, nodes[number % NODES], number))
    assert {r["state"] for r in a.fake.runs.values()} == {"running"} and len(a.fake.runs) == TOTAL
    own(a, "UPDATE inv.execution_sessions SET next_renew_at=clock_timestamp()")
    before = database_metrics(a)
    began = monotonic()
    sends = a.renewer.sweep(a.e.tenant)
    committed = monotonic() - began
    confirmed = sum(s.result(timeout=30) for s in sends)
    renewed = monotonic() - began

    stop, accepted = Event(), {}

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
        accepted.update({r["run_id"]: r["created_at"] for r in conn.execute(
            "SELECT run_id,created_at FROM inv.outbox WHERE event_type='inv.run.cancel_requested'")})
        receipt_rows = conn.execute(
            """SELECT c.run_id,r.envelope->>'finishedAt' AS t FROM inv.node_stop_receipts r
            JOIN inv.tool_claims c ON c.command_id=r.command_id"""
        ).fetchall()
    after = database_metrics(a)
    releases = {
        r["run_id"]: (r["t"] - accepted[r["run_id"]]).total_seconds()
        for r in rows if r["run_id"] in accepted
    }
    stops = {
        r["run_id"]: (datetime.fromisoformat(r["t"]) - accepted[r["run_id"]]).total_seconds()
        for r in receipt_rows if r["run_id"] in accepted
    }
    stop_waits = list(stops.values())
    waits = list(releases.values())
    samples = [{
        "commandId": job.command["commandId"], "acceptedAt": 0,
        "stoppedAt": stops.get(job.run["runId"]), "leaseReleasedAt": releases.get(job.run["runId"]),
    } for job in jobs]
    measured = cancellation_summary(samples)
    publish({
        "status": measured["status"], "controlLanes": lanes,
        "executions": TOTAL, "nodes": NODES, "renewalCommitSeconds": committed,
        "renewalConfirmedSeconds": renewed, "renewalsConfirmed": confirmed,
        "acceptanceTimestampBasis": "CANCEL_TRANSACTION_OUTBOX_CREATED_AT",
        "cancelToStopP50": percentile(stop_waits, 0.5), "cancelToStopP95": measured["p95StopSeconds"],
        "cancelToStopMax": measured["maxStopSeconds"], "stopsNotReceived": measured["missingStopCount"],
        "cancelToLeaseReturnP50": percentile(waits, 0.5),
        "cancelToLeaseReturnP95": measured["p95LeaseReleaseSeconds"],
        "cancelToLeaseReturnMax": measured["maxLeaseReleaseSeconds"],
        "leasesNotReturned": measured["missingLeaseReleaseCount"],
        "allWithin10Seconds": measured["allWithinLimit"], "nodeStopSeconds": STOP,
        "databaseBefore": before, "databaseAfter": after,
    }, f"cancel-50-lanes-{lanes}")
    assert confirmed == TOTAL and measured["complete"] and len(stop_waits) == TOTAL
    assert len(a.fake.starts) == count(a, "execution_attempts") == count(a, "node_stop_receipts") == TOTAL
