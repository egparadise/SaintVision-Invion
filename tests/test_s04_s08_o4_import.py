"""Exercise original O4 receipts, the collector CLI and publication on disposable PostgreSQL."""
import datetime as dt
import json
import os
from copy import deepcopy
from dataclasses import replace
import secrets
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from test_api import NOW, client, register_node, seeded  # noqa: F401
from tools import collect_s04_s08_operational_evidence as collector
from tools import s04_o4_window_receipt as producer

pytestmark = pytest.mark.postgres


@pytest.mark.parametrize("scenario,expected,rc", [
    ("eligible", "RECORDED_ONLY", 3), ("rejections", "NOT_OBSERVED", 3),
    ("write-failure", "MEASURED_FAIL", 1),
])
def test_import_original_o4_window(client, seeded, app_engine, database_url, tmp_path, monkeypatch,
                                   scenario, expected, rc):
    from saintvision.api.v1 import storage
    from saintvision.errors import InvError, VAL_SCHEMA

    def fail_write(*args, **kwargs):
        raise InvError(VAL_SCHEMA, "fixture write error", status=503)

    name = app_engine.url.database
    tenant = str(seeded["tenant_a"])
    node = register_node(client, app_engine, seeded)
    end = NOW + dt.timedelta(seconds=1)
    window = producer.ContributionWindow(client.app, database=name, tenant=tenant, start=NOW, end=end)
    key = secrets.token_hex(32)
    headers = {"Authorization": "Bearer token-a", "Idempotency-Key": key}
    body = {"nodeId": node, "declaredPath": "/private/original"}
    with TestClient(window) as observed:
        if scenario == "rejections":
            assert observed.post(producer.PATH, headers=headers, json=dict(body, nodeId="node_" + "0" * 25)).status_code == 404
            assert observed.post(producer.PATH, headers=headers, json=dict(body, declaredPath="/unsafe/../etc")).status_code == 422
        if scenario == "write-failure":
            with monkeypatch.context() as patch:
                patch.setattr(storage, "store_idempotent_response", fail_write)
                assert observed.post(producer.PATH, headers=headers, json=body).status_code == 503
        for _ in range(2):
            assert observed.post(producer.PATH, headers=headers, json=body).status_code == 201
        assert observed.post(producer.PATH, headers=headers, json=dict(body, declaredPath="/different")).status_code == 409
    client.app.state.clock = lambda: end
    original = window.receipt()
    path, _ = producer.publish(original, tmp_path, "original")
    pair = collector.O4Import(original, name, tenant, original["start"], original["end"])
    out = tmp_path / "aggregate"
    args = ["--dsn-env", "INV_TEST_DATABASE_URL", "--label", "capture", "--out-dir", str(out),
            "--o4-receipt", str(path), "--o4-database-name", name, "--o4-tenant", tenant,
            "--o4-window-start", original["start"], "--o4-window-end", original["end"]]
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    run = subprocess.run([sys.executable, "tools/collect_s04_s08_operational_evidence.py", *args],
                         env={**env, "INV_TEST_DATABASE_URL": database_url}, capture_output=True, text=True)
    assert run.returncode == rc, run.stderr
    data = json.loads((out / "capture.json").read_text(encoding="utf8"))
    row = data["observations"]["O4"]
    assert data["schemaVersion"] == collector.O4_IMPORT_VERSION and data["acceptanceClaim"] is False
    assert row["metrics"] == original["counts"] and row["status"] == expected
    assert row["metrics"]["requests"] == {"rejections": 5, "eligible": 3, "write-failure": 4}[scenario]
    assert row["unbackedClientRejectionsByCode"] == dict.fromkeys(("RES-0004", "VAL-PATH-UNSAFE"), int(scenario == "rejections"))
    assert row["operationalStatus"] == "NOT_OBSERVED"
    serialized = json.dumps(data) + (out / "capture.md").read_text(encoding="utf8")
    assert all(value not in serialized for value in (key, tenant, name, "/private/original", "token-a"))
    collector.validate_evidence(data, o4_import=pair)
    damaged = deepcopy(original)
    damaged["counts"]["requests"] += 1
    for supplied in (None, replace(pair, receipt=damaged), replace(pair, tenant=str(seeded["tenant_b"])),
                     replace(pair, window_end=original["start"]), replace(pair, database_name="inv_backend_test_" + "f"*32)):
        with pytest.raises(ValueError):
            collector.write_evidence(data, tmp_path / "invalid", "refused", o4_import=supplied)
    with pytest.raises(ValueError):
        pair.compare({"databaseNameSha256": "0" * 64})
    changed = deepcopy(data)
    changed["observations"]["O4"]["metrics"]["matchedOriginals"] = True
    with pytest.raises(ValueError):
        collector.write_evidence(changed, tmp_path / "invalid", "refused", o4_import=pair)
    assert not (tmp_path / "invalid").exists()
