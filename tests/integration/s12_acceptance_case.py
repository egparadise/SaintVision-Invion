"""Prepare a disposable CI deployment through its normal procedures, then measure AC-12 on it.

Run only by .github/workflows/s12-acceptance-evidence.yml, which starts PostgreSQL with the archive
settings of docker-compose.pitr.yml.  Nothing here writes an answer the collector reads: the
backup, the target-time recovery, the operator's inputs and the assignment gate are carried out
and the product's own services record what was measured.  The case fails when a procedure fails;
the collector alone decides the items.

One runner holds the database, its archive and its backup, so a pass means that the tools and the
procedure work.  It says nothing about PC3, where the same items have to be measured again.
"""

from contextlib import contextmanager
from dataclasses import asdict, replace
import datetime as dt
import hashlib
import json
import math
import os
from pathlib import Path
import select
import shutil
import subprocess
import sys
import tarfile
import threading
import time
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session

import on_site_evidence
import operational_readiness
import recovery_drill
from business_start_support import approve, call, linked_project, new_request, own, prepare
from inv.containment import ContainmentReconciler
from inv.dispatch import DeliveryWorker
from inv.node_channels import NodeChannels
from inv.object_store import LocalObjectStore, ObjectStoreRegistry
from inv.observation import NodeObservation
from inv.storage_check_collect import CatalogueProjectReader, StorageCheckCollector
from inv.storage_sampling import canonical
from inv.workspace_api import RestrictedWorkspaceRuntime, WorkspaceAPI
from inv.workspace_files import WorkingGenerations
from jwt_support import jwt_fixture
from saintvision.db.session import tenant_scope
from saintvision.services import pilot, verification
from saintvision.storage.readroot import ReadRoot
from test_approvals import approval  # noqa: F401 -- fixture
from test_node_delivery import remote  # noqa: F401 -- fixture
import test_node_runtime
from test_snapshots import storage  # noqa: F401 -- fixture

pytestmark = pytest.mark.postgres
ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / ".work" / "s12"
OUT = ROOT / os.environ.get("OUT_DIR", "evidence/s12-acceptance")
POSTGRES = os.environ.get("INV_S12_POSTGRES", "inv-s12-postgres")
UTC = dt.timezone.utc


@pytest.fixture
def node_runtime(approval, tmp_path):  # noqa: F811
    """The Node starts with the Python profile, so its first channel version is the current one."""
    a = test_node_runtime.node_runtime.__wrapped__(approval, tmp_path)
    a.profile = replace(a.profile, version="restricted:python-first:1", max_timeout_seconds=15,
                        images=frozenset({os.environ["INV_PYTHON_NODE_IMAGE"]}),
                        executables=frozenset({"/usr/local/bin/python3"}))
    for option, value in (("--profile", a.profile.version), ("--image", next(iter(a.profile.images))),
                          ("--executable", "/usr/local/bin/python3")):
        a.args[a.args.index(option) + 1] = value
    a.workload.update(imageDigest=next(iter(a.profile.images)), timeoutSeconds=10)
    return a


class Catalogue:
    """The project boundary on the business login, which exists only once the server is configured."""

    def contribution_is_wholly_in(self, **scope):
        engine = create_engine(os.environ["INV_BUSINESS_DSN"])
        try:
            return CatalogueProjectReader(engine).contribution_is_wholly_in(**scope)
        finally:
            engine.dispose()


@pytest.fixture
def deployment(remote, storage, monkeypatch, tmp_path):  # noqa: F811
    f = remote
    f.storage = storage
    f.runtime = RestrictedWorkspaceRuntime(
        f.e.db, profile=f.profile, node=f.node, resources={"cpu": f.e.resource, "memory": f.memory},
        signing_key=f.key, policy_version="first-workspace:1", client=f.client)
    working = tmp_path / "working"
    working.mkdir(mode=0o700)
    realm = tmp_path / "business"
    realm.mkdir()
    f.runtime.observe()
    jwt = jwt_fixture(realm, f.e.tenant, issuer=f"https://synthetic-idp.invalid/{f.e.tenant}")
    with linked_project(f.e, jwt, monkeypatch, WorkspaceAPI(f.e.db, WorkingGenerations(working), f.runtime),
                        object_stores=ObjectStoreRegistry([LocalObjectStore(storage.provider)]),
                        storage_sample_collector=StorageCheckCollector(f.e.db, f.client, Catalogue())) as a:
        a.node = f
        yield a


@contextmanager
def heartbeats(a):
    """What the deployed observation loop does; stopped where the source has to hold still."""
    stop, errors = threading.Event(), []

    def loop():
        while not stop.wait(3):
            try:
                a.node.runtime.observe()
            except Exception as error:  # noqa: BLE001 -- reported below, never hidden
                errors.append(repr(error))
    a.node.runtime.observe()
    thread = threading.Thread(target=loop)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(30)
    assert not errors and not thread.is_alive(), errors


def docker(*arguments):
    done = subprocess.run(["docker", *arguments], capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, f"docker {arguments[0]} failed: {done.stderr[-600:]}"
    return done.stdout.strip()


def wait(what, check, seconds=120):
    deadline = time.monotonic() + seconds
    while not (value := check()):
        assert time.monotonic() < deadline, f"{what} did not happen within {seconds} s"
        time.sleep(.3)
    return value


@contextmanager
def records(a):
    """The trusted worker's session: tenant scope, one transaction."""
    info = conninfo_to_dict(a.e.owner)
    engine = create_engine(URL.create("postgresql+psycopg"), connect_args=info)
    try:
        with Session(engine) as session, session.begin(), tenant_scope(session, UUID(str(a.e.tenant))):
            yield session
    finally:
        engine.dispose()


# ------------------------------------------------------------------ operator inputs

def register_node_and_offer(a):
    f = a.node
    NodeObservation(a.e.db, f.client).poll_resources(f.node)
    assert own(a, "SELECT count(*) FROM inv.business_node_links WHERE tenant_id=%s", (a.e.tenant,)) == [(1,)]
    own(a, "INSERT INTO inv.business_admin_grants(tenant_id,user_id,permission) VALUES(%s,%s,'resources.manage')",
        (a.e.tenant, a.users["requester"]))
    kernel = dict(own(a, "SELECT kind,sum(capacity)::bigint FROM inv.resources WHERE tenant_id=%s GROUP BY 1", (a.e.tenant,)))
    measured = own(a, "SELECT capability_id,kind,total_quantity,unit FROM public.node_capabilities WHERE tenant_id=%s", (a.e.tenant,))
    assert {row[1] for row in measured} == {"cpu", "ram"}
    for capability, kind, total, unit in measured:
        amount = min(int(total), kernel["cpu" if kind == "cpu" else "memory"])
        answer = call(a, "PUT", f"/v1/capabilities/{capability.strip()}/offer", {"offeredQuantity": amount, "unit": unit}, status=200)
        assert answer.json()["offeredQuantity"] == amount


def first_sample(a, folder, contribution, version, location, size):
    """Only the command and public routes can change this location."""
    file = folder / "data.bin"
    original = file.read_bytes()
    checksum = hashlib.sha256(original).hexdigest()
    run = call(a, "POST", a.base + "/runs", {}, status=201).json()["runId"]
    tls = a.node.client_files
    args = dict(tenant=a.e.tenant, project=a.project, run=run, node=a.e.node,
                root=folder, contribution=contribution, location=location, path=file.name,
                size=size, version=1, sha256=checksum, reason="first sample")
    args["root-version"] = version

    def command(*mode, expected=None, interrupt=False, **changes):
        cmd = [sys.executable, "tools/provision_storage_baseline.py"]
        if interrupt:
            # Kill this disposable client after the real mTLS response and before any commit.
            cmd = [sys.executable, "-c", """
import os, sys
sys.path.insert(0, "tools")
import provision_storage_baseline as tool
send = tool.NodeTLSClient.storage_sample
def disconnect(*args):
    send(*args)
    os._exit(71)
tool.NodeTLSClient.storage_sample = disconnect
sys.exit(tool.main())
"""]
        for key, value in (args | changes).items():
            cmd.extend(["--" + key, str(value)])
        proc = subprocess.run([*cmd, *mode], capture_output=True, timeout=35,
                              env=dict(os.environ, INV_PROVISION_DSN=a.e.owner))
        if interrupt:
            assert proc.returncode == 71, proc.stdout
            return
        assert proc.returncode == (2 if expected else 0), proc.stdout
        result = json.loads(proc.stdout)
        if expected:
            assert result["refused"] == expected
        return result

    def read(ready=False):
        page = call(a, "GET", a.base + "/storage/locations", status=200).json()
        row, = [r for r in page["items"] if r["locationId"] == location]
        assert row["ready"] is ready and bool(row["verifiedAt"]) is ready
        assert row["checksumSha256"] == (checksum if ready else None)

    def verify(registration, **options):
        return command("--verify", registration, "--ca", tls["ca_file"],
                       "--cert", tls["certificate_file"], "--key", tls["key_file"], **options)

    read()
    # Test branch only: the operator's pasted blocks do the same work in an interactive shell.
    import re
    sys.path.insert(0, str(Path("tests/fixtures").resolve()))
    import shell_blocks as paste
    private = folder.parent / "private"; private.mkdir(mode=0o700)
    lost = private / "python-lost"  # the client dies after the real answer of the Node and before any commit
    lost.write_text("#!/bin/bash\nfor x; do [ \"$x\" != --verify ] || { shift; exec " + sys.executable + " -c '"
                    "import os, sys; sys.path.insert(0, \"tools\"); import provision_storage_baseline as tool\n"
                    "send = tool.NodeTLSClient.storage_sample\n"
                    "def gone(*args): send(*args); os._exit(71)\n"
                    "tool.NodeTLSClient.storage_sample = gone; sys.exit(tool.main())' \"$@\"; }; done\nexec " + sys.executable + " \"$@\"\n")
    lost.chmod(0o755)

    def values(text, **new):
        for name, value in new.items():
            text, n = re.subn(rf"\b{name}='[^']*'", lambda m: f"{name}='{value}'", text, count=1)
            assert n == 1, name
        return text

    shell = paste.Shell()
    shell.paste(paste.B["T0"]); shell.paste(f"cd '{Path.cwd()}'; THIS_NODE='{a.e.node}'")
    shell.paste(f"export REPO='{Path.cwd()}' PYTHON_BIN='{sys.executable}' PRIVATE='{private}' APPROVED_SHA={'a' * 40}; ready REPO PYTHON_BIN APPROVED_SHA PRIVATE")

    def on_node():
        code, out = shell.paste(values(paste.fill("57a"), FOLDER=folder, FILE=file.name))
        assert code == 0, out
        return re.search(r"BYTES='(\d+)' SHA256='([0-9a-f]{64})'\s", out[out.rindex("BYTES='"):]).groups()

    def on_server(wanted, code_wanted, python=sys.executable, **changes):
        found = dict(TENANT=a.e.tenant, PROJECT=a.project, RUN=run, NODE=a.e.node, CONTRIBUTION=contribution, FOLDER=folder,
                     ROOT_VERSION=version, LOCATION=location, LOCATION_VERSION=1, FILE=file.name, BYTES=size, SHA256=checksum,
                     REASON="first sample", CA=tls["ca_file"], CERT=tls["certificate_file"], KEY=tls["key_file"])
        shell.paste(f"PYTHON_BIN='{python}'")
        code, out = shell.paste(values(paste.fill("57b"), **found | changes), [a.e.owner, a.e.node])
        assert a.e.owner not in out, "the connection value was shown"
        print("block", wanted, code, [line for line in paste.result(out) if line.startswith(("{", "BASELINE_OK", "EXIT"))], flush=True)
        assert code == code_wanted and wanted in out[out.index("RETYPE"):], out
        return re.findall(r'"registration": "([0-9a-f]{64})"', out)

    assert on_node() == (str(size), checksum)
    on_server("LOCATION_CHANGED", 2, BYTES=size + 1)
    on_server("FOLDER_CHANGED", 2, ROOT_VERSION=version + 1)
    on_server("SAMPLE_MISMATCH", 2, SHA256="0" * 64); read()
    file.write_bytes(b"x" * size)
    on_server("SAMPLE_MISMATCH", 2); read()
    file.write_bytes(original)
    first, = on_server('"ready": false', 2, python=lost); read()
    again = on_server("BASELINE_OK " + location, 0); assert again == [first, first], again
    read(True)
    on_server("BASELINE_ALREADY_SET", 2); read(True)
    events = own(a, """SELECT action FROM public.audit_events WHERE tenant_id=%s AND target_id=%s
        AND detail->>'registration'=%s ORDER BY occurred_at""", (a.e.tenant, a.e.node, first))
    assert [e[0].rsplit("-", 1)[1] for e in events] == ["expectation"] * 3 + ["verified"], events


def contribute_folder(a, folder):
    f = a.node
    folder.mkdir()
    (folder / "data.bin").write_bytes(b"synthetic contributed bytes\n" * 64)
    base = "/v1/storage/contributions"
    created = call(a, "POST", base, {"nodeId": a.e.node, "declaredPath": str(folder)}, status=201).json()["contribution"]
    contribution = created["contributionId"]
    call(a, "POST", f"{base}/{contribution}/activation", {}, status=200)
    size = (folder / "data.bin").stat().st_size
    location = call(a, "POST", a.base + "/storage/locations", {
        "contributionId": contribution, "kind": "dataset", "relativePath": "data.bin", "byteSize": size,
        "name": "s12", "version": "1"}, status=201).json()["locationId"]
    # The Node owner installs the folder policy and restarts the Node on the same address.
    version = own(a, "SELECT version FROM public.storage_contributions WHERE contribution_id=%s", (contribution,))[0][0]
    policy = f.path / "storage-policy.json"
    policy.write_bytes(canonical(dict(
        channel=asdict(NodeChannels(a.e.db).snapshot(f.node, observation_only=True)),
        contribution_id=contribution, root_version=version, root=str(folder))))
    policy.chmod(0o600)
    args = list(f.daemon.args)
    args[args.index("--listen") + 1] = urlsplit(f.endpoint).netloc
    f.daemon.terminate()
    f.daemon.communicate(timeout=12)
    f.daemon = subprocess.Popen([*args, "--storage-policy", str(policy)], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True)
    assert select.select([f.daemon.stdout], [], [], 10)[0] and f.daemon.stdout.readline(), "the Node did not restart"
    first_sample(a, folder, contribution, version, location, size)
    return contribution


def run_real_work(a):
    """One approved Run on the real Node, so that leases, fencing tokens and receipts exist."""
    run, body = new_request(a, files={"src/app.py": b"print('s12 recovery source')\n"})
    body["workload"]["command"].append("src/app.py")
    body["workload"]["resources"] = a.node.workload["resources"]
    body["workload"]["timeoutSeconds"] = 10
    prepared = prepare(a, run, body, status=201).json()
    approve(a, prepared["approval"])
    call(a, "POST", f"{a.base}/runs/{run}/start/enqueue", {
        "startId": body["startId"], "approvalId": prepared["approval"]["approvalId"],
        "expectedVersion": prepared["run"]["version"]}, status=202)
    assert DeliveryWorker(a.e.db, a.node.delivery, output_provider=a.node.storage.provider).once(a.e.tenant) == "stopped"
    assert call(a, "GET", f"{a.base}/runs/{run}", status=200).json()["state"] == "succeeded"


def check_folder(a, contribution):
    run = call(a, "POST", a.base + "/runs", {}, status=201).json()["runId"]
    call(a, "POST", f"{a.base}/runs/{run}/storage-samples", {"contributionId": contribution}, status=201)


# ------------------------------------------------------------------ the assignment gate

def admission(a):
    with psycopg.connect(a.e.owner) as conn:
        return operational_readiness.admission(conn, str(a.e.tenant))


def exercise_the_assignment_gate(a):
    """Close it and open it again as operators do, with two approvals each time."""
    for name, contain, resume, vote in (("requester", True, False, False), ("carol", False, True, False),
                                        ("alice", False, False, True), ("bob", False, False, True)):
        own(a, "INSERT INTO inv.operator_grants(tenant_id,subject_id,person_id,can_contain,can_resume,can_approve)"
               " VALUES(%s,%s,%s,%s,%s,%s)", (a.e.tenant, a.jwt.subject(name), uuid4(), contain, resume, vote))
    root = "/v1/operations"
    for operation, actor, path, status in (("kill", "requester", "/kill-switch", 202), ("clear", "carol", "/kill-switch/clear", 200)):
        now = call(a, "GET", root + "/kill-switch", actor=actor, status=200).json()
        intent = {"expectedVersion": now["version"], "reasonCode": "maintenance"}
        proposed = call(a, "POST", root + "/containment-approvals", {**intent, "operation": operation, "nodeId": None},
                        actor=actor, status=201).json()["approvalId"]
        change = {**intent, "approvalId": proposed}
        assert call(a, "POST", root + path, change, actor=actor).status_code == 403
        for voter in ("alice", "bob"):
            url = f"{root}/containment-approvals/{proposed}"
            challenge = call(a, "POST", url + "/challenge", {}, actor=voter, status=200).json()
            call(a, "POST", url + "/decision", {**challenge, "decision": "approve"}, actor=voter, status=200)
        call(a, "POST", root + path, change, actor=actor, status=status)
        assert ("kill switch" in admission(a)["closed"]) is (operation == "kill")
        if operation == "kill":  # the deployed worker settles what is left; clearing is refused until then
            worker = ContainmentReconciler(a.e.db)
            wait("settling after the stop", lambda: worker.once(a.e.tenant) == "idle", 30)


# ------------------------------------------------------------------ backup and recovery

def base_backup():
    target = WORK / "backups" / "base-1"
    docker("exec", POSTGRES, "pg_basebackup", "-U", os.environ["INV_S12_POSTGRES_USER"], "-D", "/backups/base-1",
           "-F", "p", "-X", "stream", "-c", "fast")
    assert (target / "backup_label").is_file()
    return target


def observed(dsn):
    return {"counts": recovery_drill._table_counts(dsn), "content": recovery_drill._content_digest(dsn),
            "privileges": recovery_drill._privileges(dsn), "authorisation": recovery_drill._authorisation_model(dsn)}


def source_clock(a):
    return own(a, "SELECT clock_timestamp()")[0][0]


def recover_to_a_time(a, backup):
    """Lose everything after T, restore the base backup, replay the archive to T and compare."""
    before, fencing_before = observed(a.e.owner), recovery_drill._fencing_state(a.e.owner)
    began, shots = source_clock(a), {"before": on_site_evidence.snapshot(a.e.owner)}
    time.sleep(.5)
    target_time = source_clock(a)
    time.sleep(.5)
    lost = call(a, "POST", "/v1/projects", {"code": "after-" + uuid4().hex[:8], "displayName": "After T"}, status=201).json()["projectId"]
    present = "SELECT count(*) FROM public.projects WHERE project_id=%s"
    assert own(a, present, (lost,)) == [(1,)]
    segment = own(a, "SELECT pg_walfile_name(pg_switch_wal())")[0][0]
    wait("WAL archiving", lambda: own(a, "SELECT coalesce(last_archived_wal,'') >= %s FROM pg_stat_archiver", (segment,))[0][0])
    assert (WORK / "archive" / segment).is_file()
    fencing_after = recovery_drill._fencing_state(a.e.owner)

    shots["after"] = on_site_evidence.snapshot(a.e.owner)
    failed_at, started = source_clock(a), time.monotonic()
    data, name, port = WORK / "restore", POSTGRES + "-restored", 55433
    shutil.copytree(backup, data)
    (data / "recovery.signal").touch()
    dsn = make_conninfo(a.e.owner, host="127.0.0.1", port=port)
    try:
        docker("run", "-d", "--name", name, "--user", f"{os.getuid()}:{os.getgid()}", "-p", f"127.0.0.1:{port}:5432",
               "-v", f"{data}:/var/lib/postgresql/data", "-v", f"{WORK / 'archive'}:/wal_archive:ro",
               os.environ["INV_S12_POSTGRES_IMAGE"], "postgres", "-c", "restore_command=cp /wal_archive/%f %p",
               "-c", f"recovery_target_time={target_time.isoformat()}", "-c", "recovery_target_action=promote")

        def promoted():
            try:
                with psycopg.connect(dsn, connect_timeout=2) as conn:
                    return conn.execute("SELECT NOT pg_is_in_recovery()").fetchone()[0]
            except psycopg.OperationalError:
                assert docker("inspect", "-f", "{{.State.Running}}", name) == "true", "the restored server stopped"
        wait("recovery to the target time", promoted)
        with psycopg.connect(dsn) as conn:
            recovered_to = conn.execute("SELECT pg_last_xact_replay_timestamp()").fetchone()[0]
            assert conn.execute(present, (lost,)).fetchone() == (0,), "a change made after T came back"
            assert conn.execute(present, (a.project,)).fetchone() == (1,)
        after = observed(dsn)
        assert min(before["counts"].values()) >= 0 and before == after
        fencing = recovery_drill._fencing_verdict(fencing_before, fencing_after, recovery_drill._fencing_state(dsn))
        service = recovery_drill._service_resumption(dsn, "inv_app", "inv_kernel")
        assert service["resumed"], service
        assert recovered_to <= target_time
        shots["target"] = on_site_evidence.snapshot(dsn)
        shots["still"] = on_site_evidence.snapshot(a.e.owner)
        judge_like_the_site(a, shots, began, target_time)
        measured = pilot.DrillMeasurement(rpo_seconds=math.ceil((failed_at - recovered_to).total_seconds()),
                                          rto_seconds=math.ceil(time.monotonic() - started))
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=60)
    return measured, fencing, {
        "targetTime": target_time.isoformat(), "recoveredTo": recovered_to.isoformat(), "failedAt": failed_at.isoformat(),
        "rpoSeconds": measured.rpo_seconds, "rtoSeconds": measured.rto_seconds, "tablesCompared": len(before["counts"]),
        "rowsCompared": sum(before["counts"].values()), "changeAfterTargetAbsent": True, "fencing": fencing,
        "scope": "one disposable CI host with synthetic data; not an operational recovery"}


def judge_like_the_site(a, shots, began, target_time):
    """The judge of on-site evidence reads this real recovery and refuses it only for what CI lacks."""
    site, name, ended = on_site_evidence.Site(a.e.owner, str(a.e.tenant)), on_site_evidence.RECOVERY, source_clock(a)
    # The Node has been silent since the source had to hold still, so it is not a connected one now.
    wait("the silent Node leaving", lambda: site.nodes() == set(), 30)
    assert site.active_user(a.users["requester"])
    assert site.deployment("none") is None and site.retried("none", "none") is False and site.backup("none") is None
    ran = [site.run(run) for (run,) in own(a, "SELECT run_id FROM inv.runs WHERE tenant_id=%s AND state='succeeded'", (a.e.tenant,))]
    assert ran and all(row["nodes"] == [a.e.node] and row["completed"] for row in ran)
    assert site.tables() == set(shots["before"]["counts"]) and len(site.tables()) > 100
    database = site.identity()
    assert database["disposable"] and database["timeline"] == 1 and not database["recovering"]
    folder = WORK / "on-site"
    folder.mkdir()
    facts = {"targetTime": target_time.isoformat(), "backup": "none"}
    for shot, value in shots.items():
        raw = json.dumps(value).encode()
        (folder / f"{shot}.json").write_bytes(raw)
        facts[shot] = {"file": f"{shot}.json", "sha256": hashlib.sha256(raw).hexdigest()}
    sha = os.environ["SOURCE_HEAD_SHA"]
    (folder / f"{name}.json").write_text(json.dumps({
        "schemaVersion": on_site_evidence.SCHEMA, "item": name, "codeSha": sha, "images": {}, "environment": "production",
        "syntheticData": False, "systemIdSha256": database["system"], "startedAt": began.isoformat(), "finishedAt": ended.isoformat(),
        "facts": facts}), encoding="utf-8")
    evidence = on_site_evidence.Evidence(folder, name, code_sha=sha, images={}, database=database, committed=began, now=ended)
    # Every comparison of the two servers holds; there is no off-site backup here, and that is where it stops.
    with pytest.raises(on_site_evidence.Refused, match="사용한 백업이 운영 DB의 기록에 없음"):
        on_site_evidence.recovery(evidence, site, database)
    for hosted in (True, False):  # neither a runner nor a disposable database can answer for the site
        judged = on_site_evidence.judge(folder, manifest=None, site=site, code_sha=sha, committed=began, now=ended, hosted=hosted)
        assert judged[name]["status"] == "FAIL"


def record_backup_and_drill(a, backup, measured, fencing, facts):
    """Written only after the comparison, by the services that compute the verdict themselves."""
    folder = WORK / "verified"
    folder.mkdir()
    archive = folder / "base-1.tar"
    with tarfile.open(archive, "w") as tar:
        tar.add(backup, arcname="base-1")
    tenant, now = UUID(str(a.e.tenant)), dt.datetime.now(UTC)
    with records(a) as session:
        # Same host as the database: not off-site, and the off-site item stays unmet.
        row = pilot.record_backup(session, tenant_id=tenant, kind="base", location_ref="s12-ci/base-1.tar", now=now,
                                  off_site=False, byte_size=archive.stat().st_size)
        verification.verify_backup_bytes(session, tenant_id=tenant, backup_id=row.backup_id, path=archive, now=now,
                                         allowed_root=ReadRoot(folder))
        drill = pilot.record_recovery_drill(
            session, tenant_id=tenant, scope="database", outcome="passed", performed_by_user_id=a.users["requester"],
            now=now, measurement=measured, backup_id=row.backup_id, integrity_verified=True,
            fencing_verified=fencing["fencingVerified"], fencing_note=fencing["fencingNote"], notes=facts)
        assert row.verified and drill.met_targets


# ------------------------------------------------------------------ the measurement

def collect(a):
    head = os.environ["SOURCE_HEAD_SHA"]
    command = [sys.executable, "tools/collect_s12_acceptance_evidence.py", "--tenant", str(a.e.tenant),
               "--pitr-archive", str(WORK / "archive"), "--pitr-backups", str(WORK / "backups"), "--out-dir", str(OUT),
               "--executor", "github-actions", "--reachable-ref", os.environ["INV_S12_REACHABLE_REF"],
               "--note", f"derived by CI at {head} on one disposable host; the tools and the procedure work. "
                         "It promotes no score, claims no acceptance and says nothing about PC3"]
    if os.environ.get("INV_S12_WEB_SMOKE_SHA"):
        command += ["--web-smoke-proof", os.environ["INV_S12_WEB_SMOKE_PROOF"], "--web-smoke-sha", os.environ["INV_S12_WEB_SMOKE_SHA"]]
    done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=300,
                          env={**os.environ, "INV_READINESS_DSN": a.e.owner, "INV_PITR_DSN": a.e.owner})
    print(done.stdout[-3000:], done.stderr[-3000:])
    (WORK / "collector-exit").write_text(str(done.returncode), encoding="utf-8")
    return done.returncode


def test_the_deployment_is_prepared_recovered_and_measured(deployment, tmp_path):
    a = deployment
    register_node_and_offer(a)
    contribution = contribute_folder(a, tmp_path / "contributed")
    backup = base_backup()
    # Everything from here to T exists only in the archive.
    with heartbeats(a):
        run_real_work(a)
        check_folder(a, contribution)
        exercise_the_assignment_gate(a)
    measured, fencing, facts = recover_to_a_time(a, backup)
    record_backup_and_drill(a, backup, measured, fencing, facts)
    with heartbeats(a):
        assert admission(a)["observedGatesOpen"] is True
        assert on_site_evidence.Site(a.e.owner, str(a.e.tenant)).nodes() == {a.e.node}
        assert on_site_evidence.Site(a.e.owner, str(uuid4())).nodes() == set()
        assert collect(a) in (0, 1, 3)
    (OUT / "recovery-drill.txt").write_text(json.dumps(facts, indent=1, sort_keys=True) + "\n", encoding="utf-8")
