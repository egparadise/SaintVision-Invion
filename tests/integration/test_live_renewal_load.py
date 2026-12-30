"""Synthetic CP load using four independent mTLS daemons on one disposable Docker engine."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from dataclasses import replace
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from inv.control import Control
from inv.errors import DomainError
from inv.dispatch import DeliveryWorker
from inv.ids import new_id
from inv.leases import Allocation
from inv.long_runs import RenewalWorker
from inv.node_transport import NodeTLSClient, NodeDelivery
from inv.policy import action_digest
from inv.sessions import RenewalAuthority
from inv.tooling import NodePrincipal, ToolGateway
from pki_support import authority, credentials, issue
from test_approvals import approval, challenge, count, decide, dispatch, request  # noqa: F401
from test_live_renewal import launch_service, stop_service, pytestmark, wait_until, command  # noqa: F401
from test_long_run_load_real_pg import database_metrics, percentile, publish, TOTAL, NODES
from test_long_runs_real_pg import own, poll, session
from test_node_runtime import node_runtime  # noqa: F401
from test_snapshots import storage  # noqa: F401
from test_tool_admission import claim
from tools.long_run_load import cancellation_summary, renewal_summary


class TimedClient(NodeTLSClient):
    def long_renew(self, channel, items):
        began = monotonic()
        result = super().long_renew(channel, items)
        self.observations.append(dict(began=began, ended=monotonic(), items=result["items"]))
        return result


@pytest.fixture
def fleet(node_runtime, storage):
    a = node_runtime
    a.profile = replace(a.profile, renewable=True, max_timeout_seconds=300)
    a.gateway = ToolGateway(a.e.db, a.profile)
    a.workload.update(command=["/probe", "long-load"], timeoutSeconds=300)
    a.workload["resources"]["cpuMillis"] = 150
    a.policy["actionDigest"] = action_digest(a.workload)
    ca = authority()
    cert = issue(ca, f"spiffe://saintvision.ai/tenant/{a.e.tenant}/control-plane/epoch/{a.e.epoch}")
    a.client = TimedClient(**credentials(a.path, ca, cert, prefix="control"))
    a.client.observations = []
    key = Ed25519PrivateKey.generate()
    a.authority = RenewalAuthority((key,), frozenset({"roof:test:1"}), frozenset({a.profile.version}))
    a.delivery = NodeDelivery(a.e.db, a.client, authority=a.authority)
    a.worker = DeliveryWorker(a.e.db, a.delivery, output_provider=storage.provider)
    a.renewer = RenewalWorker(a.e.db, a.client, a.delivery.channels, a.authority)
    nodes = []
    try:
        for i in range(NODES):
            n = add_node(a)
            nodes.append(n)
            n.path = a.path / f"service-{i}"
            n.path.mkdir(mode=0o700)
            n.args = list(a.args)
            n.args[n.args.index("--node")+1] = n.e.node
            n.args[n.args.index("--state")+1] = str(n.path / "state")
            launch_service(n, ca, cert, key.public_key(), concurrent=13)
        yield a, nodes
    finally:
        a.renewer.close()
        for n in nodes:
            stop_service(n)


def add_node(a):
    e = SimpleNamespace(**vars(a.e))
    e.node, cpu, memory = new_id("nod"), new_id("res"), new_id("res")
    own(a, """INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch,clock_skew_seconds)
        VALUES(%s,%s,'online',%s,0)""", (e.tenant, e.node, e.epoch))
    for resource, kind in ((cpu, "cpu"), (memory, "memory")):
        own(a, "INSERT INTO inv.resources VALUES(%s,%s,%s,%s,%s,%s)", (e.tenant, resource, e.node, kind, *([1950 if kind == "cpu" else 1024**3] * 2)))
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
                                [Allocation(node.resources[0], 150), Allocation(node.resources[1], 64*1024**2)], key=f"load-{number}", ttl_seconds=60)
    b.proofs = {lease["leaseId"]: lease["fencingToken"] for lease in leases}
    assert not claim(b, queue_signing_key=a.key).may_start
    cid = b.command["commandId"]
    assert a.worker.once(a.e.tenant, command_id=cid) == "progress"

    def started():
        poll(b, command_id=cid)
        row = session(b)
        return row["node_state"] == "running" and row["acked_sequence"] == 1

    wait_until(started)
    return b


def check_running(jobs):
    running = set(command("docker", "ps", "--format", '{{.Label "ai.saintvision.command"}}').splitlines())
    matched = sum(j.command["commandId"] in running for j in jobs)
    print("Observed running before phase", matched, "of", len(jobs), flush=True)
    assert matched == len(jobs)


@pytest.mark.parametrize("trial", range(1, 5))
def test_live_load(fleet, trial):
    print("Live load trial", trial, flush=True)
    a, nodes = fleet
    jobs = []
    for number in range(TOTAL):
        own(a, "UPDATE inv.nodes SET heartbeat_at=clock_timestamp()")
        for send in a.renewer.sweep(a.e.tenant):
            send.result(timeout=10)
        jobs.append(start(a, nodes[number // 13], number))
        if len(jobs) == 13:
            check_running(jobs)
            measure_thirteen(a, jobs)
    measure_cancel(a, jobs, 16)


SCOPE = dict(measurementScope="FOUR_REAL_NODE_DAEMONS_ONE_ENGINE", realNode=True)


def measure_thirteen(a, jobs):
    a.client.observations.clear()
    before = database_metrics(a)
    committed_rounds, confirmed_rounds, confirmed_counts, samples = [], [], [], []
    previous_acceptance = {}
    previous_sequence = {j.command["commandId"]: session(j)["acked_sequence"] for j in jobs}
    epoch = monotonic()
    for turn in range(3):
        sleep(max(0, epoch + turn*10 - monotonic()))
        own(a, "UPDATE inv.nodes SET heartbeat_at=clock_timestamp()")
        own(a, "UPDATE inv.execution_sessions SET next_renew_at=clock_timestamp()")
        began = monotonic()
        sends = a.renewer.sweep(a.e.tenant)
        committed_rounds.append(monotonic() - began)
        confirmed_counts.append(sum(s.result(timeout=30) for s in sends))
        confirmed_rounds.append(monotonic() - began)
        assert len(a.client.observations) == turn + 1
        observation = a.client.observations[-1]
        for ack in observation["items"]:
            # Kimi's aggregator counts rounds from 1. Check actual wire
            # sequence separately, including the pre-measurement setup sweeps.
            assert ack["sequence"] == previous_sequence[ack["commandId"]] + 1
            previous_sequence[ack["commandId"]] = ack["sequence"]
            accepted_at = observation["ended"] if ack["result"] == "accepted" else None
            samples.append({
                "commandId": ack["commandId"], "sequence": turn + 1,
                "runningAt": previous_acceptance.get(ack["commandId"], observation["began"]),
                "startedAt": observation["began"], "acceptedAt": accepted_at, "result": ack["result"],
            })
            if accepted_at is not None:
                previous_acceptance[ack["commandId"]] = accepted_at
    after = database_metrics(a)
    measured = renewal_summary(samples, expected_rounds=3)
    publish({**SCOPE,
        "status": measured["status"], "controlLanes": 8, "executions": 13, "nodes": 1, "renewalRounds": 3,
        "renewalSchedule": "TEN_SECOND_TARGET",
        "renewalCommitSeconds": committed_rounds, "renewalConfirmedSeconds": confirmed_rounds,
        "renewalsConfirmed": sum(confirmed_counts), "maxRenewalRoundTripSeconds": measured["maxRoundTripSeconds"],
        "p95RenewalRoundTripSeconds": measured["p95RoundTripSeconds"],
        "maxRenewalProcessingIntervalSeconds": measured["maxRenewalIntervalSeconds"],
        "intervalBasis": "PREVIOUS_ACCEPT_OR_REQUEST_START_FOR_FIRST_FORCED_ROUND",
        "missingSampleCount": measured["missingSampleCount"],
        "databaseBefore": before, "databaseAfter": after,
    }, "renewal-13")
    assert measured["status"] == "MEASURED"
    assert confirmed_counts == [13, 13, 13] and len(jobs) == 13


def measure_cancel(a, jobs, lanes):
    own(a, "UPDATE inv.nodes SET heartbeat_at=clock_timestamp()")
    own(a, "UPDATE inv.execution_sessions SET next_renew_at=clock_timestamp()")
    before = database_metrics(a)
    began = monotonic()
    sends = a.renewer.sweep(a.e.tenant)
    committed = monotonic() - began
    confirmed = sum(s.result(timeout=30) for s in sends)
    renewed = monotonic() - began

    check_running(jobs)
    stop, accepted = Event(), {}

    def retry(operation):
        limit = monotonic() + 10
        while True:
            try:
                return operation()
            except DomainError as exc:
                if exc.code != "RES-0007" or not exc.retryable or monotonic() >= limit:
                    raise
                sleep(.05)

    def consume():
        while not stop.is_set():
            outcome = retry(lambda: a.worker.once(a.e.tenant, control_only=True))
            stop.wait(0.1 if outcome in {"stopped", "progress"} else 1.0)

    def cancel(job):
        version = a.e.runs.get(a.e.tenant, job.run["runId"])["version"]
        retry(lambda: Control(a.e.db).cancel(a.people["requester"], a.e.project, job.run["runId"], version,
                               "load-cancel-" + job.run["runId"]))
        with a.e.db.transaction(a.e.tenant) as conn:
            accepted[job.run["runId"]] = conn.execute(
                "SELECT created_at FROM inv.outbox WHERE event_type='inv.run.cancel_requested' AND run_id=%s",
                (job.run["runId"],)).fetchone()["created_at"]

    with ThreadPoolExecutor(max_workers=lanes) as workers, ThreadPoolExecutor(max_workers=8) as users:
        consumers = [workers.submit(consume) for _ in range(lanes)]
        try:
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
        finally:
            stop.set()
        for future in consumers:
            future.result()
    with a.e.db.transaction(a.e.tenant) as conn:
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
    publish({**SCOPE,
        "status": measured["status"] if confirmed == TOTAL else "INCOMPLETE_RENEWAL",
        "unconfirmedRenewals": TOTAL - confirmed, "controlLanes": lanes,
        "executions": TOTAL, "nodes": NODES, "renewalCommitSeconds": committed,
        "renewalConfirmedSeconds": renewed, "renewalsConfirmed": confirmed,
        "acceptanceTimestampBasis": "DB_CANCEL_OUTBOX_CREATED_AT",
        "cancelToStopP50": percentile(stop_waits, 0.5), "cancelToStopP95": measured["p95StopSeconds"],
        "cancelToStopMax": measured["maxStopSeconds"], "stopsNotReceived": measured["missingStopCount"],
        "cancelToLeaseReturnP50": percentile(waits, 0.5),
        "cancelToLeaseReturnP95": measured["p95LeaseReleaseSeconds"],
        "cancelToLeaseReturnMax": measured["maxLeaseReleaseSeconds"],
        "leasesNotReturned": measured["missingLeaseReleaseCount"],
        "allWithin10Seconds": measured["allWithinLimit"],
        "databaseBefore": before, "databaseAfter": after,
    }, f"cancel-50-lanes-{lanes}")
    assert confirmed == TOTAL and measured["complete"] and len(stop_waits) == TOTAL
    assert count(a, "execution_attempts") == count(a, "node_stop_receipts") == TOTAL
    assert measured["allWithinLimit"] and len(accepted) == TOTAL
