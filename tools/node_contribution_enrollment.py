"""Initial read-only contribution replacement on a paused, pre-renewal Linux node."""
import argparse
from contextlib import contextmanager
from dataclasses import asdict
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from urllib.parse import urlsplit
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from node_contribution_approval import (ContributionModeRefused, PURPOSE, canonical, load, proposal,
                                        require_independent, verify)
import node_contribution_history as lineage
from node_fixed_backup import signed_document
from node_fixed_files import read
from node_fixed_host import inspect_target, object_id
from node_fixed_relocation import snapshot
from node_host_container import create, docker, require_paused, stopped
from node_signed_layout import inspect_projection, validate
from node_transition_approval import TRUST, digest, require, secure

SOURCE = Path("/srv/saintvision-contributions")
ID = re.compile(r"stc_[0-9A-HJKMNP-TV-Z]{26}\Z")


@contextmanager
def exclusive(root):
    import fcntl
    fd = os.open(secure(root), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def registration(cur, host, contribution, *, checking=False, restoring=False):
    if hasattr(cur, "device_registration"):
        return cur.device_registration(host, contribution, checking=checking, restoring=restoring)
    from provision_node_execution import installer, channel, busy
    identity = host["tenant"], host["node"]
    installer(cur, identity[0], True)
    if not checking and not restoring:
        require_independent(cur, identity[0])
    if not checking:
        from node_work_preflight import check_pending_work
        for key in (host["tenant"] + "/" + host["epoch"], "inv.node-renewal:" + ":".join(identity)):
            require(cur.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) AS ok",
                                (key,)).fetchone()["ok"], "concurrent writer")
        if cur.execute("SELECT to_regclass('sv_transition.membership_additions') AS tab").fetchone()["tab"]:
            require(not cur.execute("""SELECT 1 FROM sv_transition.membership_additions
                WHERE tenant=%s AND epoch=%s AND phase IN ('claimed','enrolled') LIMIT 1""",
                (identity[0], host["epoch"])).fetchone(), "unfinished membership")
            require(not cur.execute("""SELECT 1 FROM sv_transition.operations
                WHERE scope=%s AND phase NOT IN ('complete','superseded') LIMIT 1""",
                (identity[0] + "/" + host["epoch"],)).fetchone(), "unfinished transition")
        require(not cur.execute("""SELECT 1 FROM inv.node_renewal_scopes s
            LEFT JOIN inv.node_renewal_fences f USING(attempt_id,tenant_id,node_id)
            WHERE tenant_id=%s AND node_id=%s AND s.epoch=%s AND f.phase IS DISTINCT FROM 'verified' LIMIT 1""",
            (*identity, host["epoch"])).fetchone(), "unfinished renewal")
        check_pending_work(cur, identity[0], [identity[1]])
    proof, status = channel(cur, identity, True)
    require(proof.recovery_epoch == host["epoch"] and status in ("online", "offline")
            and (not checking or status == "online"), "node unavailable")
    require(checking or not busy(cur, identity), "node busy")
    require(cur.execute("""SELECT 1 FROM inv.business_node_links
        WHERE tenant_id=%s AND node_id=%s FOR SHARE""", identity).fetchone(), "node link missing")
    if restoring:
        return proof
    rows = cur.execute("""SELECT contribution_id, registered_by_user_id, declared_path,
        normalized_path, version, mode, status, node_id FROM public.storage_contributions
        WHERE tenant_id=%s AND node_id=%s AND (contribution_id=%s OR status='active')
        FOR UPDATE""", (*identity, contribution)).fetchall()
    require(len(rows) == 1, "single contribution required")
    row = dict(rows[0])
    status = row.pop("status")
    require(row["contribution_id"] == contribution and row["node_id"] == identity[1]
            and row["declared_path"] == row["normalized_path"] == "/contribution"
            and row["registered_by_user_id"] and row["mode"] == "read_only"
            and (status == "pending" or checking and status == "active"), "registration differs")
    return row, proof, status


def paths(host, prior, storage):
    from node_signed_layout import check_storage_source
    config, state, root = (Path(host[k]) for k in ("configSource", "stateSource", "workerRoot"))
    require(object_id(config, 0) == host["configObject"] and object_id(state, 1000) == host["stateObject"],
            "mount source changed")
    for directory in (root, prior):
        secure(directory)
    check_storage_source(storage, config, state, root, prior, TRUST)
    return config, state, root


def check_command(previous, candidate):
    command = previous["Config"]["Cmd"]
    index = command.index("--limits") if "--limits" in command else len(command)
    expected = [*command[:index], "--storage-policy", "/config/storage-by-cert", *command[index:]]
    require(candidate["Config"]["Cmd"] == expected and candidate["Image"] == previous["Image"],
            "unexpected replacement command")


def candidate_name(request):
    return "sv-contribution-" + digest(canonical(request))[:32]


def prepare(cur, args):
    from node_created_start import MATERIAL, PURPOSE as START, record
    from node_fixed_files import storage_policy
    prior, root = args.previous_root, args.root
    require_paused(prior)
    old, previous = inspect_target(prior)

    config = Path(old["configSource"])
    layout = load(config / "transition-layout/layout.json")
    require("storage" not in layout and layout["socket"] is not None and root != prior
            and not os.path.lexists(root / "fixed-host.json"), "fresh target required")
    row, proof, _ = registration(cur, old, args.contribution)
    source = SOURCE / args.contribution
    info = source.lstat()
    storage = dict(contributionId=args.contribution, rootVersion=row["version"],
                   source=str(source), device=info.st_dev, inode=info.st_ino, endpoint=proof.endpoint)
    host = dict(old, workerRoot=str(root))
    _, state, _ = paths(host, prior, storage)
    require(not any((state / "journal").glob(".storage-*")), "storage floor already exists")
    cert = x509.load_pem_x509_certificate(read(old, "node-cert.pem"))
    require(cert.fingerprint(hashes.SHA256()).hex() == proof.certificate_sha256, "leaf differs")
    request = dict(contribution=args.contribution, previous=old["container"], root=str(root),
                   previousRoot=str(prior), channel=asdict(proof))
    history = lineage.history(cur, old, asdict(proof), root, retirement=getattr(args, "retirement", None), partial=True)
    if history:
        request["history"] = history
    record(root / "intent.json", canonical(request))
    from node_fixed_runtime import docker_action, require_idle_adoption
    if previous["running"]:
        require_idle_adoption(prior)
        record(root / "idle.json", canonical(old))
        if hasattr(cur, "permit"):
            def before_stop():
                from node_host_boot import UNIT_PATH, unit
                require(secure(UNIT_PATH).read_bytes() == unit(prior), "supervision changed")
                require_paused(prior)
                paths(host, prior, storage)
                require(inspect_target(prior)[0] == old, "prior changed during permit")
            cur.permit("stop", old["container"], revalidate=before_stop)
        docker_action("stop", old["container"])
    require(load(root / "idle.json") == old, "missing idle observation")
    require(inspect_target(prior)[0] == old, "prior binding changed")
    paths(host, prior, storage)
    stopped(old["container"])
    name = candidate_name(request)
    endpoint = urlsplit(proof.endpoint)
    # Recover a create whose reply was lost. Only an unstarted, measured ID can be proposed.
    cid = docker("ps", "-aq", "--no-trunc", "--filter", f"name=^/{name}$")
    if not cid:
        hostname = docker("inspect", "--format", "{{.Config.Hostname}}", old["container"])
        cid = create(name=name, hostname=hostname, config=config, address=endpoint.hostname,
                     port=endpoint.port, reference=layout["image"], image=layout["image"],
                     command=previous["Config"]["Cmd"], previous=old["container"], storage=storage)
    entry, _ = inspect_projection(cid)
    require(entry["status"] == "created" and entry["Image"] == layout["image"], "unexpected candidate")
    check_command(previous, entry)
    measured = dict(image=entry["Image"], config=entry["Config"], host=entry["HostConfig"],
                    mounts=entry["Mounts"])
    layout = dict(layout, storage=storage, containerSpec=digest(canonical(measured)))
    host.update(container=cid, layout=digest(canonical(layout)))
    operation = cur.operation if hasattr(cur, "device_registration") else str(uuid4())
    policy = storage_policy(layout, proof.version, proof.certificate_sha256)
    grant = {k: host[k] for k in ("tenant", "epoch", "node", "generation", "container", "expires")}
    grant.update(purpose=START, operation=operation, previous=old["container"],
                 material={k: digest(read(old, k)) for k in MATERIAL}, host=digest(canonical(host)),
                 journal=dict(original=snapshot(state), preserved=snapshot(state, startup=True),
                              storagePolicySHA256=digest(policy)))
    for suffix in ("json", "sig"):
        record(root / ("previous." + suffix), secure(config / ("transition-layout/layout." + suffix)).read_bytes())
    plan = dict(previousSignature=digest(secure(root / "previous.sig").read_bytes()), purpose=PURPOSE, operation=operation, previousRoot=str(prior), previousHost=old,
                registration=row, channel=asdict(proof), layout=layout, host=host, start=grant)
    if history:
        plan["history"] = history
    if hasattr(cur, "device_registration"):
        plan["stage"] = cur.stage_hash
    record(root / "proposal.json", canonical(plan))
    return plan


def decision(root, plan, action):
    from node_created_start import record
    # A copied proposal cannot move the decision away from its signed root.
    require(str(root) == plan["host"]["workerRoot"], "wrong target")
    record(root / "decision.json", canonical(dict(action=action, proposal=digest(canonical(plan)))))


def replace(path, value, old, group, mode):
    secure(path.parent)
    if os.path.lexists(path):
        data = secure(path).read_bytes()
        if data == value:
            return
        require(old is not None and digest(data) == old, "unexpected installed document")
    else:
        require(old is None, "missing previous document")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        os.fchown(f.fileno(), 0, group)
        os.fchmod(f.fileno(), mode)
        f.write(value)
        f.flush()
        os.fsync(f.fileno())
    try:
        os.replace(temp, path)
        fd = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        temp.unlink(missing_ok=True)


def recheck(cur, plan, *, checking=False):
    layout, host = plan["layout"], plan["host"]
    storage = layout["storage"]
    row, proof, status = registration(cur, host, storage["contributionId"], checking=checking)
    require(row == plan["registration"] and asdict(proof) == plan["channel"]
            and row["version"] == storage["rootVersion"] and proof.endpoint == storage["endpoint"],
            "stale approval")
    paths(host, Path(plan["previousRoot"]), storage)
    cert = x509.load_pem_x509_certificate(read(host, "node-cert.pem"))
    require(cert.fingerprint(hashes.SHA256()).hex() == proof.certificate_sha256, "leaf differs")
    lineage.revalidate(cur, plan, partial=not checking)
    if checking:
        lineage.link(cur, plan)
    return proof, status


def policy_directory(config):
    policy = config / "storage-by-cert"
    if not os.path.lexists(policy):
        policy.mkdir(mode=0o700)
    secure(policy)
    require(policy.is_dir() and policy.stat().st_gid in (0, 1000), "unsafe policy directory")
    os.chown(policy, 0, 1000)
    policy.chmod(0o750)


def install(cur, root, plan, issuer):
    from node_created_start import record, start
    from node_fixed_files import publish_storage_policy
    from node_host_boot import UNIT_PATH, unit
    host, layout, grant = plan["host"], plan["layout"], plan["start"]
    prior = Path(plan["previousRoot"])
    old = plan["previousHost"]
    require_paused(prior)
    stopped(grant["previous"])
    proof, _ = recheck(cur, plan)
    config = Path(host["configSource"])
    entry, gid = inspect_projection(host["container"])
    predecessor, _ = inspect_projection(grant["previous"])
    check_command(predecessor, entry)
    require(old["container"] == grant["previous"] and prior == Path(old["workerRoot"])
            and host == dict(old, container=entry["Id"], workerRoot=str(root), layout=host["layout"])
            and digest(secure(root / "previous.json").read_bytes()) == old["layout"]
            and layout == dict(load(root / "previous.json"), storage=layout["storage"],
                               containerSpec=layout["containerSpec"]), "lineage changed")
    signatures = {k: bytes.fromhex(issuer[k]) for k in ("layout", "host", "start")}
    validate(canonical(layout), signatures["layout"], TRUST, node=host["node"], tenant=host["tenant"],
             epoch=host["epoch"], generation=host["generation"], container=entry, socket_gid=gid)
    for name in ("host", "start"):
        signed_document(canonical(plan[name]), signatures[name], plan[name]["purpose"], TRUST)
    require(not os.path.lexists(root / "rollback.json"), "rolled back")
    if not os.path.lexists(root / "decision.json"):
        require(entry["status"] == "created" and inspect_target(prior)[0] == old
                and snapshot(Path(host["stateSource"])) == grant["journal"]["original"],
                "predecessor changed")
    # A paused systemd unit must stay disabled until independent heartbeat admission.
    if hasattr(cur, "permit") or UNIT_PATH.exists():
        require(secure(prior / "boot-paused").read_bytes() == b"maintenance", "pause required")
        require(secure(UNIT_PATH).read_bytes() in (unit(prior), unit(root)), "unexpected host unit")
        record(root / "boot-paused", b"maintenance")
    require_paused(root)
    decision(root, plan, "install")
    lineage.revalidate(cur, plan, copy=True)
    policy_directory(config)
    publish_storage_policy(host, layout, proof.version, proof.certificate_sha256)
    for name, path in (("host", root / "fixed-host"), ("start", root / "created-start"),
                       ("layout", config / "transition-layout/layout")):
        previous = (old["layout"], plan["previousSignature"]) if name == "layout" else (None, None)
        group, mode = (1000, 0o440) if name == "layout" else (0, 0o400)
        replace(path.with_suffix(".json"), canonical(plan[name]), previous[0], group, mode)
        replace(path.with_suffix(".sig"), signatures[name], previous[1], group, mode)
    require(inspect_target(root)[0] == host, "installed target differs")

    def current():
        stopped(grant["previous"])
        require_paused(prior)
        recheck(cur, plan)
        lineage.revalidate(cur, plan)
        return True

    # Emergency isolation must already address the new ID before Docker can start it.
    if hasattr(cur, "permit") or UNIT_PATH.exists():
        record(root / "boot-container", host["container"].encode())
        if hasattr(cur, "permit"):
            from node_host_container import boot_lock
            with boot_lock(prior):
                require_paused(prior)
                replace(UNIT_PATH, unit(root), digest(unit(prior)), 0, 0o644)
        else:
            replace(UNIT_PATH, unit(root), digest(unit(prior)), 0, 0o644)
    if hasattr(cur, "permit"):
        def final_measurement():
            require(secure(UNIT_PATH).read_bytes() == unit(root), "supervision changed")
            require_paused(root)
            current()
            binding, target = inspect_target(root)
            require(binding == host and not target["running"], "target changed during permit")
            from node_created_start import initial_storage_floor
            initial_storage_floor(binding, grant["journal"])
        current.before_start = lambda: cur.permit("start", host["container"], revalidate=final_measurement)
    start(root, root / "created-start.json", root / "created-start.sig", revalidate=current)
    lineage.link(cur, plan, publish=True)
    return "awaiting-sample"


def restore(cur, root, plan, *, cancel):
    from node_created_start import record
    from node_fixed_runtime import docker_action
    from node_host_boot import UNIT_PATH, unit
    from node_host_container import start_paused
    old, host = plan["previousHost"], plan["host"]
    prior = Path(plan["previousRoot"])
    require_paused(prior)
    proof = registration(cur, old, None, restoring=True)
    require(asdict(proof) == plan["channel"], "channel changed")
    stopped(host["container"])
    lineage.revalidate(cur, plan, partial=True)
    require(load(root / "idle.json") == old and old["workerRoot"] == str(prior),
            "predecessor differs")
    if cancel:
        require(inspect_target(prior)[0] == old, "predecessor changed")
        decision(root, plan, "cancel")
    else:
        decision(root, plan, "install")
        require(not os.path.lexists(root / "initial-created-start.done"), "serving target cannot roll back")
        from node_fixed_files import storage_floor, storage_policy
        channel = plan["channel"]
        floor = storage_floor(storage_policy(plan["layout"], channel["version"], channel["certificate_sha256"]))
        require(snapshot(Path(old["stateSource"]), startup=True, storage=floor)
                == plan["start"]["journal"]["preserved"], "journal diverged")
        record(root / "rollback.json", canonical(plan["operation"]))
        config = Path(old["configSource"]) / "transition-layout"
        for suffix, expected, current in (("json", old["layout"], host["layout"]),
                                          ("sig", plan["previousSignature"],
                                           digest(bytes.fromhex(load(root / "issuer.json")["layout"])))):
            raw = secure(root / ("previous." + suffix)).read_bytes()
            require(digest(raw) == expected, "backup changed")
            replace(config / ("layout." + suffix), raw, current, 1000, 0o440)
        if UNIT_PATH.exists():
            replace(UNIT_PATH, unit(prior), digest(unit(root)), 0, 0o644)
    binding, entry = inspect_target(prior)
    require(binding == old, "predecessor changed")
    if not entry["running"]:
        def restore_check():
            stopped(host["container"])
            if hasattr(cur, "permit"):
                cur.permit("restore", old["container"])
        start_paused(prior, old["container"], docker_action, check=restore_check)
    require(inspect_target(prior)[1]["running"], "predecessor unavailable")
    return "cancelled" if cancel else "rolled-back"


def sample(proof, plan, args):
    from inv.node_transport import NodeTLSClient
    from inv.storage_sampling import SampleItem, new_challenge, verify_sample
    from saintvision.ids import new_id
    client = NodeTLSClient(ca_file=args.ca, certificate_file=args.cert, key_file=args.key)
    row = plan["registration"]
    challenge = new_challenge(channel=proof, project_id=args.project, run_id=args.run,
                              contribution_id=row["contribution_id"], root_version=row["version"],
                              catalogued=1, items=(SampleItem(new_id("data_location"), 1, args.path,
                                                             args.size, args.sha256),))
    envelope, der = client.storage_sample(proof, challenge)
    observation = verify_sample(challenge, envelope, certificate_der=der)
    require(observation.sample_healthy and observation.sampled == observation.examined == 1,
            "signed sample differs")
    return observation


def activate_owner(plan, args):
    import http.client
    import ssl
    api = urlsplit(args.api)
    require(api.scheme == "https" and api.netloc and not api.username
            and api.path in ("", "/") and not api.query and not api.fragment, "invalid API origin")
    client = http.client.HTTPSConnection(api.hostname, api.port, context=ssl.create_default_context(
        cafile=args.api_ca), timeout=40)
    try:
        cid = plan["registration"]["contribution_id"]
        client.request("POST", f"/v1/storage/contributions/{cid}/activation",
                       headers={"Authorization": "Bearer " + os.environ["INV_CONTRIBUTOR_TOKEN"]})
        response = client.getresponse()
        require(response.status == 200, "owner activation refused")
    finally:
        client.close()


def activate_pending(conn, plan, args):
    from psycopg.rows import dict_row
    # Hold only the mode lock across the owner API call, never the contribution row.
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        require_independent(cur, plan["host"]["tenant"])
        activate_owner(plan, args)


def confirm(conn, root, plan, args):
    from node_contribution_approval import verify_installed
    from psycopg.rows import dict_row

    def current():
        verify_installed(root, plan["start"])
        expected = {k: v for k, v in plan["start"].items() if k != "expires"}
        require(load(root / "initial-created-start.done") == expected, "start not confirmed")
        host, entry = inspect_target(root)
        require(host == plan["host"] and entry["running"] and not entry["restarting"], "node not serving")
        stopped(plan["start"]["previous"])
        with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
            return recheck(cur, plan, checking=True)

    proof, _ = current()
    sample(proof, plan, args)
    _, status = current()
    if args.action == "activate" and status == "pending":
        activate_pending(conn, plan, args)
        _, status = current()
        require(status == "active", "activation unconfirmed")
    return "active" if status == "active" else "sample-confirmed-pending"


def cancel_incomplete(cur, root, prior, contribution):
    """Recover after the old stop but before the proposal or any policy write."""
    from node_created_start import record
    from node_fixed_runtime import docker_action
    from node_host_container import start_paused
    request = load(root / "intent.json")
    require_paused(prior)
    old, entry = inspect_target(prior)
    proof = registration(cur, old, None, restoring=True)
    history = lineage.history(cur, old, asdict(proof), root, partial=True)
    expected = dict(contribution=contribution, previous=old["container"], root=str(root),
                    previousRoot=str(prior), channel=asdict(proof))
    if history:
        expected["history"] = history
    require(request == expected
            and not any(os.path.lexists(root / name) for name in
                        ("proposal.json", "decision.json", "fixed-host.json", "initial-created-start.json")), "unsafe cancellation")
    if not entry["running"]:
        require(load(root / "idle.json") == old, "missing prior stop authority")
    record(root / "cancelled.json", canonical(request))

    def check():
        require(inspect_target(prior)[0] == old, "predecessor changed")
        cid = docker("ps", "-aq", "--no-trunc", "--filter", "name=^/" + candidate_name(request) + "$")
        if cid:
            stopped(cid)

        if hasattr(cur, "permit") and not entry["running"]:
            cur.permit("restore", old["container"])

    if entry["running"]:
        check()
    if not entry["running"]:
        start_paused(prior, old["container"], docker_action, check=check)
    require(inspect_target(prior)[1]["running"], "predecessor unavailable")
    return "cancelled"


def execute(conn, args):
    if getattr(args, "site", None):
        from node_contribution_control import execute_control
        return execute_control(conn, args)
    from psycopg.rows import dict_row
    from node_fixed_runtime import exclusive as rotation_lock
    from node_host_container import boot_lock
    root = args.root
    with conn.transaction():
        if conn.execute("SELECT to_regclass('sv_transition.closed_node_steps')").fetchone()[0]:
            raise ValueError("managed nodes require the signed receiver")
    with exclusive(root):
        file = root / "proposal.json"
        plan = proposal(file) if os.path.lexists(file) else None
        if args.action == "cancel" and plan is None:
            require(args.previous_root and args.contribution and ID.fullmatch(args.contribution)
                    and not args.confirm, "identify interrupted preparation")
            prior = secure(args.previous_root)
            with rotation_lock(prior / "leaf-rotation.lock"), conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
                return {"stage": cancel_incomplete(cur, root, prior, args.contribution)}
        require(not os.path.lexists(root / "cancelled.json"), "cancelled operation")
        if args.action == "prepare":
            require(ID.fullmatch(args.contribution), "invalid contribution")
            if plan is None:
                prior = args.previous_root
                with rotation_lock(secure(prior) / "leaf-rotation.lock"), boot_lock(prior), \
                        conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
                    plan = prepare(cur, args)
            require(str(args.previous_root) == plan["previousRoot"]
                    and args.contribution == plan["registration"]["contribution_id"]
                    and not os.path.lexists(root / "decision.json"), "wrong preparation")
            return {"stage": "prepared", "sha256": digest(canonical(plan))}
        require(plan and str(root) == plan["host"]["workerRoot"]
                and args.confirm == digest(canonical(plan)), "different proposal")
        prior = secure(Path(plan["previousRoot"]))
        with rotation_lock(prior / "leaf-rotation.lock"), rotation_lock(root / "leaf-rotation.lock"):
            if args.action in ("check", "activate"):
                return {"stage": confirm(conn, root, plan, args)}
            with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
                if args.action == "cancel":
                    return {"stage": restore(cur, root, plan, cancel=True)}
                issuer = load(root / "issuer.json")
                verify(plan, issuer, [load(root / f"vote{i}.json") for i in (1, 2)])
                if args.action == "rollback":
                    with boot_lock(root):
                        require_paused(root)
                        return {"stage": restore(cur, root, plan, cancel=False)}
                with boot_lock(prior):
                    return {"stage": install(cur, root, plan, issuer)}


def main():
    import psycopg
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("authorize", "prepare", "cancel", "install", "status", "resume", "rollback", "check", "activate"):
        cmd = commands.add_parser(name, allow_abbrev=False)
        cmd.add_argument("--root", type=Path, required=True)
        cmd.add_argument("--site", type=Path, required=name in ("authorize", "status", "resume"))
        if name in ("prepare", "authorize"):
            cmd.add_argument("--retirement", type=Path)
        if name in ("prepare", "authorize", "cancel"):
            cmd.add_argument("--previous-root", type=Path, required=name != "cancel")
            cmd.add_argument("--contribution", required=name != "cancel")
        if name not in ("prepare", "authorize"):
            cmd.add_argument("--confirm", required=name not in ("cancel", "status"))
        if name in ("check", "activate"):
            for option in ("project", "run", "path", "sha256"):
                cmd.add_argument("--" + option, required=True)
            for option in ("ca", "cert", "key"):
                cmd.add_argument("--" + option, required=True, type=Path)
            cmd.add_argument("--size", type=int, required=True)
        if name == "activate":
            cmd.add_argument("--api", required=True)
            cmd.add_argument("--api-ca", type=Path, required=True)
    args = parser.parse_args()
    try:
        require(os.geteuid() == 0, "protected Linux host required")
        with psycopg.connect(os.environ["INV_PROVISION_DSN"], autocommit=True) as conn:
            result = execute(conn, args)
        print(json.dumps(result))
        return 0
    except ContributionModeRefused as exc:
        print(json.dumps({"stage": "refused", "reason": str(exc)}), file=sys.stderr)
        return 2
    except Exception as exc:
        print(json.dumps({"stage": "unconfirmed", "kind": type(exc).__name__}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
