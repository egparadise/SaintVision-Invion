"""Resource probes share the measurement only, with no result cache."""
import asyncio
from contextlib import nullcontext
from copy import deepcopy
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from inv.errors import DomainError
from inv.ids import new_id
from inv.model_runs import ModelRuns, ResourceObservations
from inv.observation import NodeObservation


def runtime(name, tenant="one", timeout=3):
    return SimpleNamespace(node=SimpleNamespace(tenant_id=tenant, node_id=name),
                           client=SimpleNamespace(timeout=timeout))


async def connected():
    return False


@pytest.mark.parametrize("includes_root", [True, False])
@pytest.mark.parametrize("retry", [False, True])
def test_model_preflight_keeps_default_first_without_rewriting_input(includes_root, retry):
    tenant, project = str(uuid4()), new_id("prj")
    root, other = new_id("nod"), new_id("nod")
    actor = SimpleNamespace(tenant_id=tenant, subject_id="requester")
    workload = dict(apiVersion="inv.saintvision.ai/v1alpha1", kind="Workload",
                    tenantId=tenant, projectId=project, workspaceId=new_id("wsp"),
                    workloadId=new_id("wld"), imageDigest="sha256:" + "a" * 64,
                    command=["python"], timeoutSeconds=10,
                    resources=dict(cpuMillis=100, memoryBytes=134217728, gpuCount=0, minVramBytes=0))
    model = new_id("mdl")
    data = dict(workload=workload, **(dict(parentRunId=new_id("run")) if retry else
                                    dict(modelId=model, modelVersion="1.0.0")))
    original = deepcopy(data)
    targets = {n: Mock(node=SimpleNamespace(node_id=n)) for n in (root, other)}
    primary = targets[root]
    primary.destinations = {other: targets[other]}
    if includes_root:
        primary.destinations[root] = primary
    primary.for_workload.side_effect = lambda w: targets[w["targetNodeId"]]
    conn, store = Mock(), Mock()
    store.db.transaction.return_value = nullcontext(conn)
    store.auth._ledger.return_value = None
    store._scope.return_value = (None, None, 2, dict(model_id=model, model_version="1.0.0"))
    conn.execute.return_value.fetchall.return_value = [{"node_id": n} for n in targets]
    service = ModelRuns(store, SimpleNamespace(runtime=primary))
    service._preflight(actor, project, data, "key")
    assert conn.execute.call_args.args[1] == (project, [root, other])
    assert data == original
    for target in targets.values():
        target.policy.assert_called_once_with(actor, workload, for_approval=True)
    with pytest.raises(DomainError, match="Unique nodes required") as err:
        service._preflight(actor, project, dict(data, nodeIds=[other, other]), "dup")
    assert (err.value.status, err.value.code) == (422, "VAL-0003")


@pytest.mark.parametrize("size", [2, 50])
def test_overlap_and_cancellation(monkeypatch, size):
    entered, release = Event(), Event()
    calls = []

    def probe(self, node, *, deadline):
        calls.append((node.tenant_id, node.node_id))
        if node.node_id == "slow" and node.tenant_id == "one":
            entered.set()
            assert release.wait(3)

    monkeypatch.setattr(NodeObservation, "poll_resources", probe)

    async def exercise():
        group = ResourceObservations(SimpleNamespace(recovery_epoch="epoch"))
        slow = runtime("slow")
        waiters = [asyncio.create_task(group.measure([slow], connected)) for _ in range(size)]
        try:
            assert await asyncio.to_thread(entered.wait, 1)
            waiters[0].cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiters[0]
            await group.measure([runtime("fast"), runtime("slow", "two")], connected)
            assert len(calls) == 3
            assert not waiters[-1].done()
        finally:
            release.set()
        await asyncio.gather(*waiters[1:])
        await group.measure([slow], connected)
        assert calls.count(("one", "slow")) == 2

    asyncio.run(exercise())


def test_unresponsive_probe_has_bounded_wait_and_does_not_block_others(monkeypatch):
    release = Event()

    def probe(self, node, *, deadline):
        if node.node_id == "silent":
            release.wait(2)

    monkeypatch.setattr(NodeObservation, "poll_resources", probe)

    async def exercise():
        group = ResourceObservations(SimpleNamespace(recovery_epoch="epoch"))
        try:
            with pytest.raises(DomainError) as error:
                await asyncio.wait_for(group.measure([runtime("silent", timeout=0.1)], connected), 1)
            assert error.value.status == 503 and error.value.retryable
            await group.measure([runtime("other")], connected)
        finally:
            release.set()

    asyncio.run(exercise())


@pytest.mark.parametrize("status,retryable,count", [(409, True, 3), (503, True, 5), (403, False, 1)])
def test_capacity_and_supersession_are_bounded_and_auth_is_final(monkeypatch, status, retryable, count):
    calls = []

    def probe(self, node, *, deadline):
        calls.append(deadline)
        raise DomainError("NODE-0050", "refused", status, retryable)

    monkeypatch.setattr(NodeObservation, "poll_resources", probe)
    group = ResourceObservations(SimpleNamespace(recovery_epoch="epoch"))
    with pytest.raises(DomainError) as error:
        asyncio.run(group.measure([runtime("busy")], connected))
    assert error.value.status == (503 if retryable else 403)
    assert len(calls) == count and len(set(calls)) == 1


def test_expired_worker_queue_never_enters_reservation():
    import anyio
    from inv.model_runs import ModelRuns
    from time import monotonic

    async def exercise():
        limiter = anyio.to_thread.current_default_thread_limiter()
        original = limiter.total_tokens
        limiter.total_tokens = 1
        held = object()
        writes = []
        group = ResourceObservations(SimpleNamespace(recovery_epoch="epoch"))
        service = object.__new__(ModelRuns)
        service._preflight = lambda *args: ([], lambda deadline: writes.append(deadline))

        async def saturate(*args):
            await limiter.acquire_on_behalf_of(held)

        group.measure = saturate
        try:
            start = monotonic()
            with pytest.raises(DomainError) as err:
                await asyncio.wait_for(service.prepare(SimpleNamespace(tenant_id="one"), "p", {},
                                                       "key", group, connected), 4)
            assert err.value.status == 503 and err.value.code == "RES-0007"
            assert monotonic() - start >= 2.9
        finally:
            limiter.release_on_behalf_of(held)
            limiter.total_tokens = original
        await asyncio.sleep(0)
        assert not writes

    asyncio.run(exercise())


def test_shared_file_read_limit_survives_caller_cancellation():
    from inv.model_runs import ModelRuns
    from time import monotonic
    from threading import Lock

    entered, release, lock = Event(), Event(), Lock()
    calls = []

    def read(principal, project, model, version, node):
        with lock:
            calls.append(model)
            if len(calls) == 4:
                entered.set()
        assert release.wait(4)
        return SimpleNamespace(verified_nodes=["a"]), {}

    async def exercise():
        service = object.__new__(ModelRuns)
        service.db = SimpleNamespace(recovery_epoch="epoch")
        service._read = read
        group = ResourceObservations(service.db)
        actor = SimpleNamespace(tenant_id="t", subject_id="requester")

        def start(model, budget=3):
            return asyncio.create_task(service._verified(
                actor, "p", model, "1", None, {"a": runtime("a")}, {}, "k", "op", None,
                group, monotonic() + budget))

        tasks = [start(i) for i in range(8)] + [start(0)]
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            with pytest.raises(DomainError):
                await start("expired", .05)
            assert sorted(calls) == [0, 1, 2, 3]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            assert not group.waiters
            assert len(group.reads) == 8
        finally:
            release.set()
        await asyncio.gather(*list(group.reads.values()))
        assert len(calls) == 4
        await start("fresh")
        assert calls[-1] == "fresh"
        assert not group.reads and not group.waiters

    asyncio.run(exercise())


def test_last_caller_cancels_before_verification_worker_starts():
    import anyio
    from inv.model_runs import ModelRuns
    from time import monotonic

    async def exercise():
        service = object.__new__(ModelRuns)
        service.db = SimpleNamespace(recovery_epoch="epoch")
        group = ResourceObservations(service.db)
        calls = []
        service._read = lambda *args: calls.append(1)
        actor = SimpleNamespace(tenant_id="t", subject_id="requester")
        tokens = anyio.to_thread.current_default_thread_limiter()
        previous = tokens.total_tokens
        tokens.total_tokens = 1
        await tokens.acquire()
        try:
            caller = asyncio.create_task(service._verified(
                actor, "p", "m", "1", None, {"a": runtime("a")}, {}, "k", "op", None,
                group, monotonic() + 3))
            with anyio.fail_after(1):
                while not tokens.statistics().tasks_waiting:
                    await asyncio.sleep(0)
            reads = list(group.reads.values())
            caller.cancel()
            with pytest.raises(asyncio.CancelledError):
                await caller
        finally:
            tokens.release()
            tokens.total_tokens = previous
        await asyncio.gather(*reads, return_exceptions=True)
        assert not calls and not group.interest

    asyncio.run(exercise())
