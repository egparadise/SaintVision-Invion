"""Only a confirmed busy observation is repeatable during resource provisioning."""
import json
from types import SimpleNamespace

import pytest

from tools import provision_node_execution as cli


@pytest.fixture
def sample(monkeypatch):
    state = SimpleNamespace(now=0, waits=[], calls=[])

    def wait(delay):
        state.waits.append(delay)
        state.now += delay

    def resource_snapshot(channel, request, *, timeout):
        state.calls.append((request["nonce"], timeout))
        return state.reply(request)

    monkeypatch.setattr(cli, "time", SimpleNamespace(monotonic=lambda: state.now, sleep=wait))
    state.read = lambda: cli.capacity_sample(SimpleNamespace(resource_snapshot=resource_snapshot), None, 10)
    return state


def busy(request):
    raise cli.DomainError("NODE-0050", "busy", 503, retryable=True)


def test_snapshot_busy_then_available(sample):
    sample.reply = lambda request: busy(request) if len(sample.calls) < 3 else request
    nonce, result = sample.read()
    assert nonce == result["nonce"] == sample.calls[-1][0]
    assert sample.waits == [0.2, 0.4]
    assert len({n for n, _ in sample.calls}) == 3
    assert [t for _, t in sample.calls] == pytest.approx([10, 9.8, 9.4])


def test_snapshot_busy_exhausted(sample):
    sample.reply = busy
    with pytest.raises(cli.Refused, match="^NODE_OBSERVATION_BUSY$"):
        sample.read()
    assert len(sample.calls) == 3 and sample.waits == [0.2, 0.4]


def test_snapshot_busy_deadline(sample):
    def slow(request):
        sample.now = 9.9
        busy(request)

    sample.reply = slow
    with pytest.raises(cli.Refused, match="^NODE_OBSERVATION_BUSY$"):
        sample.read()
    assert len(sample.calls) == 1 and not sample.waits


@pytest.mark.parametrize("error", [
    cli.DomainError("NODE-0030", "connection", 503),
    cli.DomainError("NODE-0032", "identity", 403),
    cli.DomainError("NODE-0050", "binding", 403),
    cli.DomainError("NODE-0050", "order", 409, retryable=True),
    cli.DomainError("NODE-0050", "not retryable", 503),
    ValueError("input"),
    ConnectionRefusedError(),
], ids=["connection", "identity", "binding", "order", "final", "input", "refused"])
def test_snapshot_other_errors_final(sample, error):
    def refuse(request):
        raise error

    sample.reply = refuse
    with pytest.raises(type(error)) as caught:
        sample.read()
    assert caught.value is error
    assert len(sample.calls) == 1 and not sample.waits


def test_server_profile_uses_effective_limits_and_exact_destination(tmp_path, monkeypatch):
    monkeypatch.delenv("INV_API_CONFIG", raising=False)
    path = tmp_path / "profile.json"
    default = dict(version="training", images=["sha256:" + "a" * 64],
                   executables=["/python"], renewable=True)
    path.write_text(json.dumps(default))
    with pytest.raises(cli.Refused, match="SERVER_PROFILE_REQUIRED"):
        cli.server_profile(None, "tenant", "other")
    report = dict(profileVersion="training", limits=dict(
        maxCpuMillisPerExecution=500, maxMemoryBytesPerExecution=2**26))
    with pytest.raises(cli.Refused, match="1000mCPU/536870912B"):
        cli.compare_size(cli.server_profile(path, "tenant", "other"), report)
    config = tmp_path / "api.json"
    target = dict(nodeId="other", profile=dict(default, max_cpu_millis=400, max_memory_bytes=2**26))
    workspace = dict(nodeId="first", profile=default, destinations=[target])
    data = dict(identity=dict(tenant_id="tenant"), workspace=workspace)
    config.write_text(json.dumps(data))
    monkeypatch.setenv("INV_API_CONFIG", str(config))
    profile = cli.server_profile(None, "tenant", "other")
    assert cli.compare_size(profile, report)["serverCpuMillis"] == 400
    with pytest.raises(cli.Refused, match="SERVER_PROFILE_DIFFERS"):
        cli.server_profile(path, "tenant", "other")
    with pytest.raises(cli.Refused, match="PROFILE_TENANT_DIFFERS"):
        cli.server_profile(None, "wrong", "other")
    with pytest.raises(cli.Refused, match="UNIQUE_NODE_PROFILE_REQUIRED"):
        cli.server_profile(None, "tenant", "missing")
    workspace["destinations"].append(target)
    config.write_text(json.dumps(data))
    with pytest.raises(cli.Refused, match="UNIQUE_NODE_PROFILE_REQUIRED"):
        cli.server_profile(None, "tenant", "other")
