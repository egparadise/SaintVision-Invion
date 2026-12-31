"""No generic listener exemptions in the hosted gateway fixture."""
from unittest.mock import Mock

import pytest

from tests import hosted_gateway_port as port

ROW = 'LISTEN 0 256 127.0.0.2:443 0.0.0.0:* users:(("outbound-proxy",pid=123,fd=4))\n'
SERVICE = f"Id={port.UNIT}\nActiveState=active\nMainPID=123\n"


@pytest.fixture
def runner(monkeypatch):
    for name, value in (("GITHUB_ACTIONS", "true"), ("RUNNER_ENVIRONMENT", "github-hosted"),
                        ("RUNNER_OS", "Linux")):
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    command = Mock()
    monkeypatch.setattr(port, "output", command)
    return command


@pytest.mark.parametrize("row,unit", [
    (ROW.replace("outbound-proxy", "nginx"), SERVICE),
    (ROW, SERVICE.replace("123", "124")),
    (ROW, SERVICE.replace(port.UNIT, "other.service")),
    (ROW, SERVICE.replace("active", "inactive")),
    (ROW.replace("127.0.0.2", "0.0.0.0"), SERVICE),
    (ROW.replace("127.0.0.2", "[::]"), SERVICE),
    (ROW.replace("127.0.0.2", "127.0.0.1"), SERVICE),
    (ROW.replace("127.0.0.2", "192.0.2.1"), SERVICE),
    (ROW + ROW, SERVICE),
    (ROW.replace("fd=4))", 'fd=4),("other",pid=124,fd=4))'), SERVICE),
], ids=[
    "other-process", "wrong-main-pid", "other-unit", "inactive-unit",
    "ipv4-wildcard", "ipv6-wildcard", "target-loopback", "non-loopback",
    "two-listeners", "shared-socket",
])
def test_unknown_owner_refused(runner, row, unit):
    runner.side_effect = [row, unit]
    with pytest.raises(RuntimeError, match="443-in-use"):
        port.owner()


def test_self_hosted_refused_before_any_command(runner, monkeypatch):
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "self-hosted")
    with pytest.raises(RuntimeError, match="disposable"):
        port.owner()
    runner.assert_not_called()


@pytest.mark.parametrize("proxy", [False, True])
def test_only_listen_address_can_change(tmp_path, runner, proxy, capsys):
    paths = [tmp_path / (name + ".conf") for name in ("idp", "cp-gateway", "default-gateway", "portal-gateway")]
    data = b"server { listen 443 ssl default_server; proxy_pass https://example.invalid:443; }\n"
    for path in paths:
        path.write_bytes(data)
    guard = Mock()
    runner.side_effect = [ROW, SERVICE, "", ROW, SERVICE] if proxy else [""]
    port.configure(tmp_path, tmp_path, guard)
    assert guard.call_count == int(not proxy)
    expected = data.replace(b"listen 443", b"listen 127.0.0.1:443") if proxy else data
    assert all(path.read_bytes() == expected for path in paths)
    assert ("loopback-only" if proxy else "wildcard") in capsys.readouterr().out
    if proxy:
        assert runner.call_args_list[2].args[-1] == "127.0.0.1"


def test_owner_changed_during_probe(runner):
    runner.side_effect = [ROW, SERVICE, "", ""]
    with pytest.raises(RuntimeError, match="ownership changed"):
        port.probe(port.LOCAL, port.owner())
