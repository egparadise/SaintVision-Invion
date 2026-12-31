"""The hosted gateway check must preserve failures without printing raw logs."""

import subprocess

import pytest

from tests import pc3_gateway_start as gateway


def test_initial_gateway_failure_keeps_original_error_and_filters_logs(
    tmp_path, monkeypatch, capsys
):
    refused = subprocess.CalledProcessError(7, ["curl"])

    def run(args, **kwargs):
        if args[0] == "curl":
            assert kwargs["timeout"] == 22
            raise refused
        if args[1] == "logs":
            return subprocess.CompletedProcess(
                args, 0, "", "[emerg] cannot load certificate SECRET"
            )
        return subprocess.CompletedProcess(args, 1)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: "restarting 3 1 false T1 T2")
    with pytest.raises(subprocess.CalledProcessError) as error:
        gateway.wait_for_initial_api(tmp_path, tmp_path)
    assert error.value is refused
    out = capsys.readouterr().out
    assert '"restarts": "3"' in out and '"certificate": 1' in out
    assert "SECRET" not in out


def test_missing_docker_cannot_hide_gateway_timeout(tmp_path, monkeypatch, capsys):
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(["curl"], 22)

    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(subprocess.TimeoutExpired):
        gateway.wait_for_initial_api(tmp_path, tmp_path)
    assert '"diagnosticsIncomplete": true' in capsys.readouterr().out
