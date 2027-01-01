"""Disposable GitHub runner only. No real inventory, logins or field service."""
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4
from psycopg.types.json import Jsonb
from tools import screen_load
from test_role_release_tools import inspection_manifest
from datetime import datetime, timedelta, timezone
import json

import psycopg
import pytest

from inv.ids import new_id
from test_run_five_node_release_load import FakeAdapter, reduced_manifest
from tools import placement_field_probe as field
from tools import run_five_node_release_load as plan



pytestmark = [pytest.mark.docker_host, pytest.mark.postgres]


@pytest.fixture(autouse=True)
def hosted():
    assert os.environ.get("GITHUB_ACTIONS") == "true"
    assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted"


def test_field_chain(request, tmp_path, monkeypatch):
    env = request.getfixturevalue("env")
    head, tree = field.checkout()
    manifest = reduced_manifest()
    _, topology = plan.validate_manifest(manifest)
    manifest["sourceSha"] = head
    monkeypatch.setenv("INV_RELEASE_INSPECTION_DSN", env.owner)
    monkeypatch.setenv("INV_PLACEMENT_READ_DSN", env.owner)
    observed = field.release._database()
    assert observed["observed"] and observed["controlEpoch"] == env.epoch
    image = field.release._container("saintvision-postgres")["imageId"]
    release = inspection_manifest(tmp_path, image)
    release.update(sourceSha=head, controlEpoch=env.epoch, alembicVersion=observed["alembicVersion"])
    (tmp_path/"release.json").write_text(json.dumps(release))
    images = {name: image.split(":")[1] for name in field.release.CANDIDATE}
    inventory = dict(schemaVersion="1.0.0", controlPlaneHostId="cp", nodes=[])
    devices = {}
    stamp = datetime.now(timezone.utc)
    age, retention = 1, 7
    completed = stamp - timedelta(days=age)
    started = completed - timedelta(minutes=1)
    with psycopg.connect(env.owner) as conn:
        for i, device in enumerate(topology.node_device_ids):
            node = new_id("nod")
            devices[device] = node
            cp = device == topology.service_device_id
            item = dict(nodeId=node, ip=f"127.0.0.{10+i}", certificateSHA256=f"{i+1:064x}",
                        profile="lan-workspace-v1", hostId="cp" if cp else str(i),
                        failureDomainId=str(i), coLocatedWithControlPlane=cp,
                        measurementEligible=dict(s05=not cp,s07=not cp),
                        exclusionReason="cp-host-colocation" if cp else None)
            inventory["nodes"].append(item)
            conn.execute("""INSERT INTO inv.nodes(tenant_id,node_id,status,heartbeat_at,recovery_epoch,clock_skew_seconds)
                            VALUES (%s,%s,'online',clock_timestamp(),%s,0)""", (env.tenant,node,env.epoch))
            conn.execute("""INSERT INTO inv.node_channels(tenant_id,node_id,recovery_epoch,version,
                         endpoint,certificate_sha256,certificate_not_after,enabled)
                         VALUES (%s,%s,%s,1,%s,%s,clock_timestamp()+interval '1 hour',true)""",
                         (env.tenant,node,env.epoch,"https://"+item["ip"]+":18443",item["certificateSHA256"]))
            snap = dict(tenantId=env.tenant,nodeId=node,recoveryEpoch=env.epoch,profileVersion=item["profile"],
                        cpuCapacityMillis=4000,memoryCapacityBytes=8000000000,memoryAvailableBytes=6000000000)
            conn.execute("""INSERT INTO inv.node_resource_snapshots(tenant_id,node_id,recovery_epoch,
                         channel_version,received_at,snapshot) VALUES(%s,%s,%s,1,clock_timestamp(),%s)""",
                         (env.tenant,node,env.epoch,Jsonb(snap)))
        conn.execute("""INSERT INTO public.backup_records
            (backup_id,tenant_id,kind,location_ref,verified,checksum_sha256,verified_at,
             started_at,completed_at,retention_until,byte_size)
            VALUES (%s,%s,'base','synthetic',true,%s,%s,%s,%s,%s,1024)""",
            (new_id("bkp"), env.tenant, "0"*64, completed, started, completed,
             stamp + timedelta(days=retention)))


    inventory["revision"] = field.lab.five_node_inventory_revision(inventory)
    (tmp_path/"inventory.json").write_text(json.dumps(inventory))
    manifest["inventoryRevision"] = inventory["revision"].removeprefix("sha256:")
    manifest["placement"] = dict(tenantId=env.tenant,projectId=env.project,images=images,deviceNodes=devices)
    probe = field.FieldProbe(manifest, topology, tmp_path)
    times = dict(runId=manifest["runId"], observedAt=stamp.isoformat(),
                 validUntil=(stamp + timedelta(minutes=1)).isoformat())
    wal = dict(at=times["observedAt"], state="on", alarms=[], dataDiskFreeBytes=4096,
               dataDiskFloorBytes=1024, archiveDiskFreeBytes=4096, missingAfterBackup=0,
               lastArchived="synthetic", newestBackup=dict(startedAt=started.isoformat(), encryptedBytes=1024))
    health = dict(FakeAdapter(manifest).preflight(manifest), **times, pitr=wal)
    (tmp_path/"health.json").write_text(json.dumps(health), encoding="utf8")
    (tmp_path/"pc5.json").write_text(json.dumps(dict(times, pc5MemoryFreeMiB=1024,
                                                   pc5MemoryBelow512Seconds=0)), encoding="utf8")


    assert probe.preflight() == (tree, images)
    assert probe.backup["ageSeconds"] >= 86400
    probe.unused(["empty"])
    assert probe.lookup("empty") is None
    assert probe.events([]) == {}
    run = env.runs.create(env.tenant, env.project)["runId"]
    with pytest.raises(plan.ManifestError, match="active work"):
        probe.idle()
    manifest["screen"] = dict(policyRuns=[run], runs=[run], eventRuns=[])
    screen = screen_load.Observation(manifest, topology, tmp_path)
    assert screen.server_ms() > 0
    assert screen.decisions()[run]["duration"] is None
    event = screen.event(run)
    assert event["event_state"] == "draft" and screen.event(run,event["event_id"]) == event
    with pytest.raises(plan.ManifestError, match="running cohort differs"):
        screen.preflight()
    release["controlEpoch"] = str(uuid4())
    (tmp_path/"release.json").write_text(json.dumps(release))
    with pytest.raises(plan.ManifestError, match="release differs"):
        probe.preflight()


def test_storage_inventory(request, tmp_path):
    env = request.getfixturevalue("env")
    secret = Path("/run/saintvision")/("test-"+uuid4().hex)
    with secret.open("x") as out:
        secret.chmod(0o600)
        json.dump(dict(accessKeyId=uuid4().hex,secretAccessKey=uuid4().hex),out)
    try:
        cfg = tmp_path/"store.json"
        cfg.write_text(json.dumps(dict(providerId="fixture",region="test",prefix="example",
                         credentialFile=str(secret),endpoint="http://127.0.0.1:1",bucket="fixture")))
        for args in ([],["--retry"]):
            value = subprocess.check_output([sys.executable,"tools/reconcile_storage_parts.py",
                        "--tenant",env.tenant,"--epoch",env.epoch,"--object-store",str(cfg),*args],
                        env=dict(os.environ,INV_DATABASE_URL=env.runtime))
            assert json.loads(value) == dict(remaining=0,byState={})
    finally:
        secret.unlink()


def test_release_approval_docker_timestamps(tmp_path):
    from tools import recover_pc3_data as recovery
    from hashlib import sha256
    head, _ = field.checkout()
    receipt = dict(schemaVersion="role-release-backup:1", status="completed", sourceSha=head,
                   database="saintvision", postgresVolume="pg", minioVolume="storage",
                   backupCompletedAt=datetime.now(timezone.utc).isoformat(), workspaceData={})
    for name in ("objects","working","restore"):
        (tmp_path/(name+".tar")).write_bytes(name.encode())
        receipt["workspaceData"][name] = dict(state="backed-up", archiveSha256=sha256(name.encode()).hexdigest())
    path = tmp_path/"receipt.json"
    env = dict(INV_RELEASE_EXECUTE="1", INV_RELEASE_SOURCE_SHA=head, INV_RELEASE_APPROVED_SHA=head,
               INV_RELEASE_BACKUP_RECEIPT=str(path), INV_POSTGRES_VOLUME="pg", INV_MINIO_VOLUME="storage")
    path.write_text(json.dumps(receipt))
    recovery.approval(env, "up")
    recovery.approval(env, "rollback")
    receipt["backupCompletedAt"] = (datetime.now(timezone.utc)-timedelta(days=1)).isoformat()
    path.write_text(json.dumps(receipt))
    with pytest.raises(ValueError, match="new backup"):
        recovery.approval(env, "up")


def test_operator_reads_and_collector_children(request, monkeypatch, tmp_path):
    from tools import node_first_record as first
    from tools import collect_s12_acceptance_evidence as collector
    env = request.getfixturevalue("env")
    with psycopg.connect(env.owner) as db:
        names = first.roles(db)
        assert len(set(names)) == 3 and names[0].startswith("sv_cutover_login_")
    monkeypatch.setenv("TEST_READ_DSN", env.owner)
    ready = collector.run_operational_readiness("TEST_READ_DSN", env.tenant, None)
    assert ready["status"] == "complete"
    assert ready["payload"]["acceptanceEvidence"]["evidenceComplete"] is False
    pitr = collector.run_pitr_readiness("TEST_READ_DSN")
    assert pitr["status"] == "complete"
    archive, backups = tmp_path/"archive", tmp_path/"backups"
    archive.mkdir()
    backups.mkdir()
    dry = collector.run_pitr_dry_run("TEST_READ_DSN", archive, backups, datetime.now(timezone.utc))
    assert dry["status"] == "complete"
