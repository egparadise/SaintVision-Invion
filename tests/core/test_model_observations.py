"""Resource probes share the measurement only, with no result cache."""
import asyncio
from threading import Event
from types import SimpleNamespace

import pytest

from inv.errors import DomainError
from inv.model_runs import ResourceObservations
from inv.observation import NodeObservation


def runtime(name, tenant="one", timeout=3):
    return SimpleNamespace(node=SimpleNamespace(tenant_id=tenant, node_id=name),
                           client=SimpleNamespace(timeout=timeout))


async def connected():
    return False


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
