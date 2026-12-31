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

    def evaluate(url, scope, now, *, kernel_only):
        assert kernel_only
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


def test_observer_reclaims_before_first_probe(monkeypatch, capsys):
    from contextlib import contextmanager
    from types import SimpleNamespace
    from inv import observer_release, observer_worker

    waits, probes = [], []

    @contextmanager
    def singleton(*args):
        if not waits:
            raise OSError("connection-data")
        def ping(sql):
            if len(waits) == 1:
                raise OSError("private-error")
        yield SimpleNamespace(execute=ping)

    def observe(tenant):
        probes.append(len(waits))
        return dict(observed=1, unavailable=0, unavailableOnline=0, overdueOnline=0)

    monkeypatch.setattr(observer_release, "singleton", singleton)
    stop = SimpleNamespace(is_set=lambda: len(waits) == 3, wait=waits.append)
    observer_worker.supervise(SimpleNamespace(once=observe), "tenant", stop, "private")
    assert waits == [1, 1, 5] and probes == [2]
    assert [json.loads(line) for line in capsys.readouterr().out.splitlines()[:2]] == [
        {"status": "observer-db", "overdueOnline": None}
    ] * 2


def test_observer_duplicate_and_expired_are_terminal(monkeypatch):
    from datetime import datetime, timezone
    from threading import Event
    from inv import observer_release, observer_worker

    def duplicate(*args):
        raise observer_release.DuplicateObserver("private")

    monkeypatch.setattr(observer_release, "singleton", duplicate)
    with pytest.raises(SystemExit, match="^observer-duplicate$"):
        observer_worker.supervise(None, "tenant", Event(), "private")
    with pytest.raises(SystemExit, match="^observer-certificate$"):
        observer_worker.supervise(None, "tenant", Event(), "private", expiry=datetime.now(timezone.utc))


@pytest.mark.parametrize("source,code", [("database", "observer-db"), ("credentials", "observer-certificate")])
def test_preflight_fixed_failure_codes(monkeypatch, source, code):
    from types import SimpleNamespace
    from inv import observer_release, observer_worker

    def invalid(*args):
        raise ValueError("private-data")

    monkeypatch.setattr(observer_release, "database", lambda: (None, None))
    monkeypatch.setattr(observer_release, source, invalid)
    with pytest.raises(SystemExit) as error:
        observer_worker.release(SimpleNamespace(check=True))
    assert error.value.code == code
