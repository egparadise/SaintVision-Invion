import json
from pathlib import Path
from uuid import uuid4

import pytest
import yaml

from tools import pc3_alarm, prepare_server_config


ROOT = Path(__file__).resolve().parents[1]


def test_observer_uses_only_its_private_volume_and_bounded_local_logs():
    config = yaml.safe_load((ROOT / "docker-compose.prod.yml").read_text(encoding="utf8"))
    service = config["services"]["observer"]
    assert service["command"] == ["python", "-B", "-m", "inv.observer_worker", "--release"]
    assert service["read_only"] and service["user"] == "65532:65532"
    assert service["restart"] == "unless-stopped" and "ports" not in service
    assert service["cap_drop"] == ["ALL"] and service["security_opt"] == ["no-new-privileges:true"]
    assert not service.get("privileged") and "/run/observer-health/last" in service["healthcheck"]["test"][-1]
    assert service["logging"] == {"driver": "local", "options": {"max-size": "5m", "max-file": "4"}}
    assert [entry.split("=")[0] for entry in service["environment"]] == ["INV_RECOVERY_EPOCH"]
    mount, = service["volumes"]
    assert mount["source"] == "observer_config" and mount["read_only"]
    assert mount["target"] == prepare_server_config.OBSERVER_ROOT
    assert config["volumes"]["observer_config"]["external"]


def test_observer_receives_only_client_bundle_and_dsn(tmp_path):
    dsn = tmp_path / "dsn"
    dsn.write_bytes(b"synthetic")
    dsn.chmod(0o600)
    worker = {"tenantId": str(uuid4()), "tls": {
        name: "/run/saintvision-worker/" + name for name in ("key_file", "certificate_file", "ca_file")
    }, "outputRoot": "/excluded"}
    files = {"worker.json": json.dumps(worker).encode(), "unrelated": b"excluded",
             "key_file": b"key", "certificate_file": b"cert", "ca_file": b"ca"}
    if dsn.stat().st_mode & 0o077:
        with pytest.raises(ValueError):
            prepare_server_config.observer_files(files, dsn)
        return
    result = prepare_server_config.observer_files(files, dsn)
    assert set(result) == {"observer.json", "runtime.dsn", "client.pem", "ca.pem", "key.pem"}
    assert json.loads(result["observer.json"]) == {"tenantId": worker["tenantId"]}
    assert result["key.pem"] == b"key" and result["client.pem"] == b"cert"
    dsn.chmod(0o644)
    with pytest.raises(ValueError):
        prepare_server_config.observer_files(files, dsn)


@pytest.mark.parametrize("status,code", [("ok", 0), ("firing", 1), ("unknown", 2), ("error", 2)])
def test_local_alarm_has_no_dsn_tenant_or_details(monkeypatch, tmp_path, capsys, status, code):
    tenant = str(uuid4())
    (tmp_path / "tenant").write_text(tenant)
    (tmp_path / "dsn").write_text("private-value")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))

    def evaluate(url, scope, now):
        assert url == "private-value" and scope == tenant
        if status == "error":
            raise RuntimeError(url)
        row = dict(alarm="Node", severity="P2", status=status, detail=tenant + url)
        return dict(alarms=[row], evaluatedAt=now, firing=status == "firing",
                    unknown=status == "unknown", notEvaluable=[], governanceGated=[])

    monkeypatch.setattr(pc3_alarm.alarm_check, "evaluate", evaluate)
    assert pc3_alarm.main() == code
    output = capsys.readouterr().out
    assert tenant not in output and "private-value" not in output
    if status == "error":
        assert json.loads(output) == {"status": "unknown"}
    else:
        assert json.loads(output)["alarms"][0]["status"] == status
