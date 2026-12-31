"""Hosted-only signed replacement and renewal using a real Go journal and PostgreSQL."""
from contextlib import nullcontext
import errno
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
from types import SimpleNamespace
from uuid import UUID

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from inv.db import Database
from inv.node_transport import NodeTLSClient
from inv.observation import NodeObservation
from inv.tooling import NodePrincipal
from saintvision.ids import new_id
from saintvision.services.storage import ContributionInput, activate_contribution, register_contribution

from five_fleet_measurements import measure
from fixed_overlap_publication import voters
from fixed_renewal_interruptions import Scenario, inspect, stable
from node_contribution_approval import canonical, proposal, sign
from node_contribution_enrollment import SOURCE, sample
from node_created_start import record
from node_transition_approval import TRUST


def checkpoint(label):
    assert re.fullmatch(r"[A-Za-z0-9_.:-]{1,90}", label)
    with Path("/var/tmp/sv-survivor-checkpoints").open("a", encoding="ascii") as log:
        print("storage", label, file=log)


def signed_files(folder, document, issuer, voters_by_id, prefix=""):
    assert len(voters_by_id) == 2
    record(folder/(prefix+"issuer.json"), canonical(sign(document, issuer)))
    for index, (person, key) in enumerate(voters_by_id.items(), 1):
        record(folder/f"{prefix}vote{index}.json", canonical(sign(document, key, person)))


def configure_site(s, slot, prior, worker, cid, cohort, state, epoch, transport):
    # The local transport models distinct filesystems on one hosted runner.
    # Keep the control key and retirement archive out of the worker settings.
    folder = s.home / ("evidence-" + slot)
    folder.mkdir(mode=0o700)
    site = s.home / (slot + "-site.json")
    common = dict(tenant=s.tenant, node=s.identity, epoch=epoch, previousRoot=str(prior),
                  workerRoot=str(worker), contribution=cid, owner=cohort.owner)
    record(site, canonical(dict(common, controlKey=str(state/"control-key.pem"), transport=transport)))
    target = TRUST/"contribution-worker.json"
    if cohort.worker_config is not None:
        if target.is_symlink() or target.read_bytes() != cohort.worker_config:
            raise RuntimeError("worker configuration changed outside the trial")
        target.unlink()
    elif os.path.lexists(target):
        raise RuntimeError("expected unconfigured disposable worker")
    cohort.worker_config = canonical(dict(common, controlCertificate=str(state/"control-cert.pem")))
    record(target, cohort.worker_config)
    return folder, site


def replace(request, cycle, slot, cohort):
    # Scenario verifies the runner, workspace, run ID and disposable DB port first.
    s = Scenario(request, slot, cycle.bundle, cycle.output)
    from contribution_split_transport import split_transport
    transport = nullcontext("local") if slot == "node2" else split_transport(
        Path(sys.executable), s.worker.with_name("node_contribution_receiver.py"),
        s.identity, s.home/("ssh-" + slot))
    with transport as connection:
        return enroll(request, cycle, slot, cohort, s, connection)


def enroll(request, cycle, slot, cohort, s, connection):
    checkpoint(slot)
    assert not os.path.samefile("/proc/self/ns/mnt", "/proc/1/ns/mnt")
    state = cycle.state
    client = NodeTLSClient(ca_file=state/"ca.pem", certificate_file=state/"control-cert.pem",
                           key_file=state/"control-key.pem")
    login, password = "fixture_sample_" + request["runId"] + "_" + slot, secrets.token_urlsafe(32)
    with psycopg.connect(s.dsn) as conn:
        conn.execute(sql.SQL("CREATE ROLE {} LOGIN IN ROLE inv_kernel PASSWORD {}").format(
            sql.Identifier(login), sql.Literal(password)))
    db = Database(make_conninfo(s.dsn, user=login, password=password), recovery_epoch=request["epoch"])
    observer = NodeObservation(db, client)
    node = NodePrincipal(s.tenant, s.identity)
    engine = create_engine("postgresql+psycopg://", creator=lambda: psycopg.connect(s.dsn))
    tenant, owner = UUID(s.tenant), cohort.owner
    # The fleet bootstrap provisions the kernel tenant only. As in the real
    # account onboarding flow, its business tenant must exist before discovery.
    # Never seed a node or a link: only the authenticated observer can add them.
    if not cohort.ready:
        with psycopg.connect(s.dsn) as conn:
            conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (s.tenant,))
            conn.execute("INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES(%s,%s,'sample') "
                     "ON CONFLICT (tenant_id) DO NOTHING", (tenant, login))
            conn.execute("INSERT INTO public.users(tenant_id,user_id,external_subject,display_name) "
                     "VALUES(%s,%s,%s,'sample owner')", (tenant, owner, login))
        record(cohort.source, b"[2,1]")
        SOURCE.mkdir(mode=0o755)
        SOURCE.chmod(0o755)
        requester, cohort.keys = voters()
        cohort.keys.pop(requester)
        cohort.ready = True
    observer.poll_resources(node)
    with Session(engine, info={"integrated": True}) as session, session.begin():
        session.connection().exec_driver_sql("SELECT set_config('inv.tenant_id',%s,true)", (s.tenant,))
        from saintvision.services.authenticated_nodes import state as business_state
        reason = business_state(session, tenant, s.identity, lock=True)["reason"]
        if reason in ("ready", "ledger-unavailable", "confirmation-required", "observation-required",
                      "transition-pending", "operator-confirmation", "heartbeat-stale", "offline",
                      "draining", "quarantined", "channel-disabled", "unregistered"):
            checkpoint(reason)
        try:
            row = register_contribution(session, tenant_id=tenant, registered_by_user_id=owner,
                                        payload=ContributionInput(s.identity, "/contribution"),
                                        now=datetime.now(timezone.utc))
        except Exception as exc:
            checkpoint(type(exc).__name__)
            code = getattr(getattr(exc, "orig", exc), "sqlstate", None)
            if code and re.fullmatch(r"[A-Z0-9]{5}", code):
                checkpoint(code)
            raise
        assert row.status == "pending"
        cid = row.contribution_id
    source = SOURCE/cid
    source.mkdir(mode=0o755)
    source.chmod(0o755)
    data = cohort.source.read_bytes()
    assert data == b"[2,1]"
    (source/"data.bin").write_bytes(data)
    (source/"data.bin").chmod(0o444)
    original_container = inspect(s.name)["Id"]
    prior = s.root
    root = prior.with_name(slot + "-storage")
    root.mkdir(mode=0o700)
    evidence, site = configure_site(s, slot, prior, root, cid, cohort, state, request["epoch"], connection)
    program = s.worker.with_name("node_contribution_enrollment.py")

    def closed_gate():
        with psycopg.connect(s.dsn) as conn:
            conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (s.tenant,))
            row = conn.execute("SELECT kill_switch, version FROM inv.tenant_controls WHERE tenant_id=%s",
                               (s.tenant,)).fetchone()
            assert row and row[0] is True
            return row[1]

    gate_version = closed_gate()

    def run(action, *args):
        assert closed_gate() == gate_version
        env = dict(os.environ, INV_PROVISION_DSN=s.dsn)
        env.pop("PYTHONPATH", None)
        diagnostics = Path(__file__).with_name("renewal_worker_diagnostics.py")
        result = subprocess.run([sys.executable, str(diagnostics), str(program), action,
                                 "--root", str(evidence), "--site", str(site), *map(str, args)],
                                env=env, capture_output=True, timeout=120)
        if result.returncode:
            checkpoint(action)
            for line in result.stderr.decode("ascii", errors="replace").splitlines():
                if re.fullmatch(r"worker-frame [a-z_][a-z_0-9]*\.py:[0-9]{1,5}", line):
                    checkpoint(line.split()[1])
            raise RuntimeError(f"packaged enrollment {action} failed")
        assert closed_gate() == gate_version
        return json.loads(result.stdout)

    previous = json.loads((s.home/"batches/five-renew/batch.json").read_bytes())
    retirement = state/"leaf-rotation-finalized"/(previous["batchId"] + ".json")
    archived = retirement.read_bytes()
    assert len(json.loads(archived)["nodeFinalizations"]) == 5
    with psycopg.connect(s.dsn) as conn:
        conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (s.tenant,))
        manifest = json.loads(archived)["batchManifest"].encode()
        closed = conn.execute("""
            SELECT s.node_id FROM inv.node_renewal_scopes s
            JOIN inv.node_renewal_fences f USING (tenant_id,node_id,attempt_id)
            WHERE s.tenant_id=%s AND s.epoch=%s AND s.batch_sha256=%s
              AND s.publication='finalize' AND f.phase='verified'
        """, (s.tenant, request["epoch"], hashlib.sha256(manifest).hexdigest())).fetchall()
        checkpoint("five-finalizations-verified-fences-" + str(len(closed)))
        assert sorted(row[0] for row in closed) == sorted(
            item["nodeId"] for name, item in request["nodes"].items() if name != "node5")
        scopes = conn.execute("""
            SELECT s.publication,f.phase FROM inv.node_renewal_scopes s
            LEFT JOIN inv.node_renewal_fences f USING (tenant_id,node_id,attempt_id)
            WHERE s.tenant_id=%s AND s.node_id=%s AND s.epoch=%s ORDER BY s.publication
        """, (s.tenant, s.identity, request["epoch"])).fetchall()
    # Each later addition has one fewer completed regular renewal.
    count = {"node2": 2, "node4": 2, "node1": 1, "node5": 0}[slot]
    assert scopes == [("finalize","verified")]*count + [("install","verified")]*count
    checkpoint("verified-scopes")
    options = ["--previous-root", prior, "--contribution", cid, "--retirement", retirement]
    issuer = load_pem_private_key((s.home/"offline/approval.key").read_bytes(),
                                  (s.home/"offline/approval.password").read_bytes())
    from node_host_boot import UNIT_PATH
    previous = json.loads((prior/"initial-created-start.done").read_bytes())["previous"]
    fingerprint = measure(request)[0][slot].certificate_sha256
    admit(s, previous, fingerprint, observer, db, node)
    boot_action(s, "pause", "--supervision-only")
    assert (prior/"boot-paused").read_bytes() == b"maintenance"
    assert UNIT_PATH.read_bytes() == unit_bytes(s, prior)
    record(prior/"original.service", UNIT_PATH.read_bytes())
    checkpoint("supervisor-paused")
    authorized = run("authorize", *options)
    raw_stage = (evidence/"stage.json").read_bytes()
    assert authorized == {"stage": "authorization-required", "sha256": hashlib.sha256(raw_stage).hexdigest()}
    stage = json.loads(raw_stage)
    assert inspect(s.name)["State"]["Running"]
    s.verify_preserved()
    signed_files(evidence, stage, issuer, cohort.keys, "stage-")
    checkpoint("authorized")
    prepared = run("prepare", *options)
    plan = proposal(evidence/"proposal.json")
    assert plan["host"]["workerRoot"] == str(root) and root != evidence
    assert prepared == {"stage":"prepared", "sha256":hashlib.sha256(canonical(plan)).hexdigest()}
    confirmed = ["--confirm", prepared["sha256"]]
    assert plan["registration"]["registered_by_user_id"] == owner
    signed_files(evidence, plan, issuer, cohort.keys)
    assert run("install", *confirmed)["stage"] == "awaiting-sample"
    if slot == "node4" and cohort.case == "write-after":
        # Model loss of power after install, before the owner activates the folder.
        from node_fixed_runtime import docker_action
        from node_host_container import stopped
        new = plan["host"]["container"]
        stopped(original_container)
        live = inspect(new)
        assert live["State"]["Running"]
        docker_action("stop", new)
        stopped(new)
        assert run("status", *confirmed) == {"stage": "restart-required", "sha256": prepared["sha256"]}
        stopped(original_container)
        stopped(new)
        assert run("resume", *confirmed)["stage"] == "awaiting-sample"
        stopped(original_container)
        again = inspect(new)
        assert again["State"]["Running"] and again["State"]["StartedAt"] != live["State"]["StartedAt"]
        assert stable(again) == stable(live)
        checkpoint("restarted-before-activation")
    assert retirement.read_bytes() == archived
    assert plan["previousHost"]["container"] == original_container
    assert plan["host"]["container"] != original_container
    assert plan["history"]["attestation"] == hashlib.sha256(
        json.loads(archived)["nodeFinalizations"][s.identity].encode()).hexdigest()
    checkpoint("installed")
    s.root = cycle.workers[s.identity] = root
    s.name = plan["host"]["container"]
    s.original = stable(inspect(s.name))
    s.verify_preserved()
    s.floor()
    observer.poll_resources(node)
    args = SimpleNamespace(project=new_id("project"), run=new_id("run"), path="data.bin", size=len(data),
                           sha256=hashlib.sha256(data).hexdigest(), ca=state/"ca.pem",
                           cert=state/"control-cert.pem", key=state/"control-key.pem")
    flags = [v for k,x in vars(args).items() for v in ("--"+k,x)]
    assert run("check", *confirmed, *flags)["stage"] == "sample-confirmed-pending"
    from node_host_boot import pinned
    assert (root/"boot-paused").read_bytes() == b"maintenance"
    assert UNIT_PATH.read_bytes() == unit_bytes(s, root)
    subprocess.run(["systemctl", "daemon-reload"], check=True, timeout=30)
    boot_action(s, "unpause")
    admitted = admit(s, original_container, plan["channel"]["certificate_sha256"], observer, db, node,
                     restored=True, prefix="pending-")
    target, entry = pinned(root)
    assert target == admitted and entry["running"] and not entry["restarting"]
    assert run("check", *confirmed, *flags)["stage"] == "sample-confirmed-pending"
    checkpoint("supervised-pending")
    with Session(engine, info={"integrated": True}) as session, session.begin():
        session.connection().exec_driver_sql("SELECT set_config('inv.tenant_id',%s,true)", (s.tenant,))
        active = activate_contribution(session, tenant_id=tenant, contribution_id=cid, owner_user_id=owner)
        assert active.status == "active" and active.version == plan["registration"]["version"]
    engine.dispose()
    assert run("check", *confirmed, *flags)["stage"] == "active"
    target, entry = pinned(root)
    assert target == admitted and entry["running"] and not entry["restarting"]
    boot_action(s, "pause", "--supervision-only")
    assert (root/"boot-paused").read_bytes() == b"maintenance"
    assert (root/"boot-container").read_text("ascii") == s.name
    assert (prior/"original.service").read_bytes() == unit_bytes(s, prior)
    check_read_only(s, source)
    release_unit(s, "replacement.service")
    checkpoint("active")
    return s, plan, args, db, node


def restart_and_sample(s, plan, current, args, database, node):
    """Use the installed supervisor to recover the same ID on a disposable runner."""
    import time
    from node_host_boot import pinned, UNIT_PATH
    from node_fixed_runtime import docker_action
    from node_host_container import stopped

    old = plan["previousHost"]["container"]
    client = NodeTLSClient(ca_file=args.ca, certificate_file=args.cert, key_file=args.key)
    observer = NodeObservation(database, client)
    if os.path.lexists(UNIT_PATH):
        raise RuntimeError("unexpected systemd unit")
    record(UNIT_PATH, (s.root/"replacement.service").read_bytes())
    UNIT_PATH.chmod(0o644)
    assert UNIT_PATH.read_bytes() == unit_bytes(s, s.root)
    subprocess.run(["systemctl", "daemon-reload"], check=True, timeout=30)
    boot_action(s, "unpause")
    try:
        facts = admit(s, old, current.certificate_sha256, observer, database, node, restored=True)
        before = pinned(s.root)[1]["started"]
        docker_action("stop", s.name)
        until = time.monotonic() + 80
        while time.monotonic() < until:
            target, entry = pinned(s.root)
            assert target == facts
            if entry["running"] and entry["started"] != before:
                break
            time.sleep(0.5)
        else:
            raise TimeoutError("storage supervisor did not recover the admitted container")
        stopped(old)
        s.verify_preserved()
        s.floor()
        observer.poll(node)
        sample(current, plan, args)
        checkpoint("supervised-sample")
    finally:
        if UNIT_PATH.exists():
            release_unit(s, "tested-unit.service")


def admit(s, old, fingerprint, observer, database, node, *, restored=False, prefix=""):
    from node_host_boot import PURPOSE, UNIT_PATH, admission

    if os.environ.get("GITHUB_ACTIONS") != "true" or os.path.lexists(UNIT_PATH) != restored:
        raise RuntimeError("expected an unused disposable supervisor slot")
    boot = [sys.executable, str(s.worker.with_name("node_host_boot.py"))]
    common = ["--worker-root", str(s.root)]
    request = subprocess.check_output([*boot, "request", *common, "--previous", old], timeout=30)
    facts = json.loads(request)
    assert facts["container"] == inspect(s.name)["Id"] and facts["certificate"] == fingerprint
    observer.poll(node)
    with database.transaction(node.tenant_id) as conn:
        from node_signed_layout import canonical as encode
        with conn.cursor(row_factory=psycopg.rows.tuple_row) as cursor:
            raw = encode(admission(cursor, facts))
    key = load_pem_private_key((s.home/"offline/approval.key").read_bytes(),
                               (s.home/"offline/approval.password").read_bytes())
    document, signature = s.root/(prefix+"admit.json"), s.root/(prefix+"admit.sig")
    record(document, raw)
    record(signature, key.sign(PURPOSE.encode()+b"\0"+raw))
    subprocess.run([*boot, "enable", *common, "--document", document,
                    "--signature", signature], check=True, timeout=45)
    return facts


def unit_bytes(s, root):
    return subprocess.check_output([
        sys.executable, "-E", "-s", "-c",
        "from node_host_boot import unit; from pathlib import Path; import sys; "
        "sys.stdout.buffer.write(unit(Path(sys.argv[1])))", str(root),
    ], cwd=s.worker.parent, timeout=15)


def boot_action(s, action, *args):
    subprocess.run([sys.executable, s.worker.with_name("node_host_boot.py"), action,
                    "--worker-root", s.root, *args], timeout=60, check=True, capture_output=True)


def release_unit(s, archive):
    from node_host_boot import UNIT, UNIT_PATH
    expected = unit_bytes(s, s.root)
    if UNIT_PATH.is_symlink() or UNIT_PATH.read_bytes() != expected:
        raise RuntimeError("unexpected supervisor unit")
    subprocess.run(["systemctl", "disable", "--now", UNIT], check=True, timeout=60)
    record(s.root/archive, expected)
    UNIT_PATH.unlink()
    subprocess.run(["systemctl", "daemon-reload"], check=True, timeout=30)


def check_read_only(s, source):
    # Check the live mount, not merely the mode bits. Never truncate or write data.
    entry = inspect(s.name)
    assert entry["State"]["Running"]
    view = Path("/proc")/str(entry["State"]["Pid"])/"root/contribution/data.bin"
    assert view.samefile(source/"data.bin")
    try:
        fd = os.open(view, os.O_WRONLY | os.O_NOFOLLOW)
    except OSError as exc:
        if exc.errno != errno.EROFS:
            raise
    else:
        os.close(fd)
        raise AssertionError("writable contribution mount")
    checkpoint("read-only")


def renew(request, case):
    from five_fleet_regular_cycle import RegularCycle
    assert request["command"] == "five-rerenew" and request["stageIndex"] == 7
    home = Path(request["workspace"]) / "operator"
    tools = home / "normal"
    workers = {node["nodeId"]: home/"workers"/slot for slot, node in request["nodes"].items()}
    csrs = {node["nodeId"]: home/"initial-delivery"/slot/"request.pem"
            for slot, node in request["nodes"].items()}
    authority = {k: home/"authority"/v for k, v in (
        ("ca-key", "issuer.key"), ("ca-key-password-file", "issuer.password"),
        ("ca-chain", "ca.pem"), ("revocations", "revocations.json"))}
    cycle = RegularCycle(pilot=tools/"tools/lan_pilot.py", worker=tools/"deploy/lan/worker_leaf_rotation.py",
                         state=home/"state", worker_roots=workers, output=home/"rounds/five-rerenew",
                         bundle=home/"batches/five-rerenew")
    # Simulate four separate storage hosts on a single disposable runner.
    # The model input is a synthetic control-host file, never read from a mount.
    assert os.environ.get("GITHUB_ACTIONS") == "true" and os.geteuid() == 0
    assert home.resolve().is_relative_to("/var/lib") and not os.path.samefile("/proc/self/ns/mnt", "/proc/1/ns/mnt")
    source = home / "synthetic-model.bin"
    cohort = SimpleNamespace(case=case, owner=new_id("user"), source=source, ready=False, worker_config=None)
    hosts = {slot: replace(request, cycle, slot, cohort)
             for slot in ("node2", "node4", "node1", "node5")}
    assert len({plan["registration"]["contribution_id"] for _, plan, *_ in hosts.values()}) == 4
    cycle.prepare(csrs, authority)
    checkpoint("prepared-renewal")
    cycle.settle(request, interruptions={s.identity: (s, case) for s, *_ in hosts.values()})
    checkpoint("settled-renewal")
    channels = measure(request)[0]
    for slot, (s, plan, args, database, node) in hosts.items():
        checkpoint(slot)
        s.verify_preserved()
        current = channels[slot]
        assert current.version == plan["channel"]["version"] + 1
        assert current.certificate_sha256 != plan["channel"]["certificate_sha256"]
        sample(current, plan, args)
        checkpoint("renewed-sample")
        restart_and_sample(s, plan, current, args, database, node)
    checkpoint("four-supervised-samples")
