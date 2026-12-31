"""Workspace observation has a single deadline across all authenticated probes."""

from types import SimpleNamespace

import pytest

from inv import observation, workspace_api
from inv.errors import DomainError
from inv.workspace_api import RestrictedWorkspaceRuntime


@pytest.fixture
def admission(monkeypatch):
    state = SimpleNamespace(now=0.0, waits=[], calls=[])

    def wait(seconds):
        state.waits.append(seconds)
        state.now += seconds

    def begin(self, node):
        return None, {"nonce": str(len(state.calls))}

    def probe(channel, request, *, timeout):
        state.calls.append((request["nonce"], timeout))
        return state.respond()

    monkeypatch.setattr(workspace_api, "sleep", wait)
    monkeypatch.setattr(workspace_api, "monotonic", lambda: state.now)
    monkeypatch.setattr(observation, "monotonic", lambda: state.now)
    monkeypatch.setattr(observation.NodeObservation, "begin", begin)
    monkeypatch.setattr(observation.NodeObservation, "accept", lambda self, *args: args[-1])
    runtime = SimpleNamespace(
        db=SimpleNamespace(recovery_epoch="epoch"),
        node=SimpleNamespace(node_id="node"),
        profile=SimpleNamespace(version="profile"),
        client=SimpleNamespace(probe=probe),
    )
    state.observe = lambda: RestrictedWorkspaceRuntime.observe(runtime)
    return state


def busy():
    raise DomainError("NODE-0050", "capacity", 503, retryable=True)


def test_sample_releases_control_slot_after_200ms(admission):
    admission.respond = lambda: busy() if admission.now < 0.2 else {"profileVersion": "profile"}
    assert admission.observe().node_id == "node"
    assert 0.2 <= admission.now < 1
    assert len(set(n for n, _ in admission.calls)) == len(admission.calls)
    assert admission.calls[-1][1] == pytest.approx(3 - admission.now)


def test_persistent_busy_returns_same_request_guidance(admission):
    admission.respond = busy
    with pytest.raises(DomainError, match="same request") as exc:
        admission.observe()
    assert exc.value.retryable and exc.value.status == 503 and exc.value.code == "NODE-0050"
    assert len(admission.calls) == 5 and sum(admission.waits) <= 0.75


def test_slow_busy_does_not_restart_the_budget(admission):
    def slow():
        admission.now += 2.99
        busy()

    admission.respond = slow
    with pytest.raises(DomainError, match="NODE-0050"):
        admission.observe()
    assert len(admission.calls) == 1 and not admission.waits


@pytest.mark.parametrize("code,status", [("NODE-0030", 503), ("NODE-0032", 403), ("NODE-0050", 403)])
def test_transport_and_validation_errors_are_final(admission, code, status):
    def refuse():
        raise DomainError(code, "refused", status)

    admission.respond = refuse
    with pytest.raises(DomainError, match=code):
        admission.observe()
    assert len(admission.calls) == 1 and not admission.waits


def test_late_database_accept_cannot_authorize_admission(admission, monkeypatch):
    def probe():
        admission.now += 2.9
        return {"profileVersion": "profile"}

    def accept(self, *args):
        admission.now += 0.3
        return args[-1]

    admission.respond = probe
    monkeypatch.setattr(observation.NodeObservation, "accept", accept)
    with pytest.raises(DomainError, match="NODE-0030"):
        admission.observe()
    assert len(admission.calls) == 1


def test_late_wakeup_does_not_issue_another_challenge(admission, monkeypatch):
    admission.respond = busy
    monkeypatch.setattr(workspace_api, "sleep", lambda _: setattr(admission, "now", 3.0))
    begin = observation.NodeObservation.begin
    issued = []

    def record(self, node):
        issued.append(node)
        return begin(self, node)

    monkeypatch.setattr(observation.NodeObservation, "begin", record)
    with pytest.raises(DomainError, match="NODE-0030"):
        admission.observe()
    assert len(issued) == 1
