"""Run the actual preflight and backup query on the migrated disposable database."""
from datetime import datetime, timedelta, timezone
import json

import psycopg
import pytest

from inv.ids import new_id
from test_run_five_node_release_load import FakeAdapter, reduced_manifest
from tools import placement_field_probe as field
from tools import run_five_node_release_load as plan


@pytest.mark.postgres
@pytest.mark.parametrize("age,retention,accepted", [
    pytest.param(1, 7, True, id="recent"),
    pytest.param(365, 7, True, id="old-retained"),
    pytest.param(365, -1, False, id="expired"),
    pytest.param(-1, 7, False, id="future"),
])
def test_backup_preflight(env, tmp_path, monkeypatch, age, retention, accepted):
    manifest = reduced_manifest()
    _, topology = plan.validate_manifest(manifest)
    nodes = [env.node] + [new_id("nod") for _ in range(4)]
    images = {role: "b" * 64 for role in field.release.CANDIDATE}
    manifest["placement"] = dict(tenantId=env.tenant, projectId=env.project, images=images,
                                 deviceNodes=dict(zip(topology.node_device_ids, nodes, strict=True)))
    stamp = datetime.now(timezone.utc)
    completed = stamp - timedelta(days=age)
    started = completed - timedelta(minutes=1)
    with psycopg.connect(env.owner) as conn:
        for node in nodes[1:]:
            conn.execute("""INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch,clock_skew_seconds)
                            VALUES (%s,%s,'online',%s,0)""", (env.tenant, node, env.epoch))
        conn.execute("""INSERT INTO public.backup_records
            (backup_id,tenant_id,kind,location_ref,verified,checksum_sha256,verified_at,
             started_at,completed_at,retention_until,byte_size)
            VALUES (%s,%s,'base','synthetic',true,%s,%s,%s,%s,%s,1024)""",
            (new_id("bkp"), env.tenant, "0"*64, completed, started, completed,
             stamp + timedelta(days=retention)))

    # Substitute only inputs that would otherwise contact the field installation.
    monkeypatch.setenv("INV_PLACEMENT_READ_DSN", env.owner)
    monkeypatch.setattr(field, "checkout", lambda: (manifest["sourceSha"], "c"*40))
    monkeypatch.setattr(field.lab, "load_five_node_inventory", lambda _: dict(
        revision=manifest["inventoryRevision"], nodes=[dict(nodeId=n) for n in nodes]))
    probe = field.FieldProbe(manifest, topology, tmp_path)
    monkeypatch.setattr(field.lab, "five_node_lab_dry_run", lambda *_: dict(
        allFiveSmokeReady=True, timedWaveReady=True, timedWaveNodeIds=probe.workers))
    monkeypatch.setattr(field.release, "_manifest", lambda _: manifest)
    monkeypatch.setattr(field.release, "inspect", lambda m: dict(
        schemaVersion="role-release-inspection-result:1", configuration="candidate-five",
        status="VERIFIED", sourceSha=m["sourceSha"], services={
            role: dict(matches=True, running=True, imageId="sha256:"+image, revision=m["sourceSha"])
            for role, image in images.items()}))
    times = dict(runId=manifest["runId"], observedAt=stamp.isoformat(),
                 validUntil=(stamp + timedelta(minutes=1)).isoformat())
    wal = dict(at=times["observedAt"], state="on", alarms=[], dataDiskFreeBytes=4096,
               dataDiskFloorBytes=1024, archiveDiskFreeBytes=4096, missingAfterBackup=0,
               lastArchived="synthetic", newestBackup=dict(startedAt=started.isoformat(), encryptedBytes=1024))
    health = dict(FakeAdapter(manifest).preflight(manifest), **times, pitr=wal)
    (tmp_path/"health.json").write_text(json.dumps(health), encoding="utf8")
    (tmp_path/"pc5.json").write_text(json.dumps(dict(times, pc5MemoryFreeMiB=1024,
                                                   pc5MemoryBelow512Seconds=0)), encoding="utf8")

    if not accepted:
        with pytest.raises(plan.ManifestError, match="verified retained backup unavailable"):
            probe.preflight()
        assert not hasattr(probe, "backup")
        return
    before = datetime.now(timezone.utc)
    assert probe.preflight() == ("c"*40, images)
    after = datetime.now(timezone.utc)
    assert datetime.fromisoformat(probe.backup["completedAt"]) == completed
    assert (before-completed).total_seconds() <= probe.backup["ageSeconds"] <= (after-completed).total_seconds()
    assert probe.backup["freshnessLimitSeconds"] is None
    assert probe.backup["missingAfterBackup"] == 0
