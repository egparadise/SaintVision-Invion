"""The real node refuses the fourth job when three approved-size jobs are running, by count, by processor and by memory.

The server's own ceiling is set higher on purpose, so the refusal measured here is the node's.
"""
import json as real
from types import SimpleNamespace

import pytest

import test_live_renewal as live
from inv.errors import DomainError
from inv.leases import Allocation
from inv.policy import action_digest
from test_approvals import approval, challenge, decide, dispatch, request  # noqa: F401
from test_live_renewal import command, pytestmark, wait_until  # noqa: F401
from test_live_renewal_load import add_node, fleet  # noqa: F401
import test_live_renewal_load as load
from test_long_runs_real_pg import own, poll, session
from test_node_runtime import node_runtime  # noqa: F401
from test_snapshots import storage  # noqa: F401
from test_tool_admission import claim

CPU, MEMORY = 500, 64 << 20  # deploy/release/training-profile.example.json
LIMITS = {}


@pytest.fixture(params=["count", "processor", "memory"])
def one(request, monkeypatch):
    wide = dict(maxConcurrent=10, totalCpuMillis=4000, maxCpuMillisPerExecution=CPU, totalMemoryBytes=1 << 30, maxMemoryBytesPerExecution=MEMORY)
    LIMITS.update(wide, **dict(count=dict(maxConcurrent=3), processor=dict(totalCpuMillis=3 * CPU), memory=dict(totalMemoryBytes=3 * MEMORY))[request.param])
    monkeypatch.setattr(live, "json", SimpleNamespace(loads=real.loads, dumps=lambda doc: real.dumps({**doc, **LIMITS} if "maxConcurrent" in doc else doc)))
    monkeypatch.setattr(load, "NODES", 1)
    yield request.param


def test_three_jobs_and_no_fourth(one, fleet):  # noqa: F811
    a, (node,) = fleet
    a.workload["resources"]["cpuMillis"] = CPU
    a.policy["actionDigest"] = action_digest(a.workload)
    widen(a)
    answers = []
    start = a.client.long_start

    def long_start(channel, body):
        try:
            got = start(channel, body)
        except DomainError as error:
            answers.append(error.code)
            raise
        answers.append("started")
        return got
    a.client.long_start = long_start
    jobs, asked = [], []
    for number in range(4):
        b = SimpleNamespace(**{**vars(a), "e": node.e, "node": node.node})
        b.run = a.e.runs.create(a.e.tenant, a.e.project)
        for target in ("validated", "planned"):
            b.run = a.e.runs.transition(a.e.tenant, b.run["runId"], target, expected_version=b.run["version"])
        pending = request(b, key=f"limit-request-{number}")
        for actor in ("alice", "bob"):
            pending = decide(b, pending, actor, challenge(b, pending, actor), key=f"limit-vote-{number}-{actor}")
        b.command = dispatch(b, pending, key=f"limit-dispatch-{number}")
        leases = a.e.leases.reserve(a.e.tenant, a.e.project, b.run["runId"], [Allocation(node.resources[0], CPU), Allocation(node.resources[1], MEMORY)], key=f"limit-{number}", ttl_seconds=60)
        b.proofs = {lease["leaseId"]: lease["fencingToken"] for lease in leases}
        assert not claim(b, queue_signing_key=a.key).may_start
        cid = b.command["commandId"]
        asked.append(cid)
        said = a.worker.once(a.e.tenant, command_id=cid)
        if number < 3:
            assert said == "progress"

            def started():
                poll(b, command_id=cid)
                row = session(b)
                return row["node_state"] == "running" and row["acked_sequence"] == 1
            wait_until(started)
            jobs.append(cid)
    running = command("docker", "ps", "--format", '{{.Label "ai.saintvision.command"}}').splitlines()
    # The worker repeats the same request for a few seconds while a node is full; every repeat must be refused as well.
    running = [cid for cid in running if cid in asked]  # the engine is shared with the node of the case before
    assert answers[:3] == ["started"] * 3 and answers[3:] and set(answers[3:]) == {"NODE-0073"} and sorted(running) == sorted(jobs), (one, answers, len(running))
    print("LIMIT", one, "three running, the fourth refused by the node", answers[-1], flush=True)


def widen(a):
    """The load helper registers 1950 processor units; four jobs need 2000 on the server's side."""
    import psycopg
    with psycopg.connect(a.e.owner) as c:
        names = [r[0] for r in c.execute("SELECT column_name FROM information_schema.columns WHERE table_schema='inv' AND table_name='resources' ORDER BY ordinal_position")]
        c.execute("SET session_replication_role=replica")
        c.execute("UPDATE inv.resources SET " + ",".join(f"{n}=4000" for n in names[4:6]) + " WHERE kind='cpu'")
