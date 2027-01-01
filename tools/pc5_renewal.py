"""Fixed, public-only PC5 renewal inbox and verified result handoff."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from uuid import UUID

from cryptography import x509
from cryptography.hazmat.primitives import serialization as ser

from node_transition_approval import HEX, NODE, digest, require, secure, unique
from pc5_manager import BASE, PREFIX, manager
from pc5_material import SOURCE, TRUST_NAME, canonical, collect, publish, verify

HOME = Path(BASE)
ROOT = HOME / "worker"
WORKER = PREFIX + "worker/worker_leaf_rotation.py"
PROPOSAL = {"ca.pem", "node-cert.pem", "control-cert.pem", "peer-policy-overlap.json",
            "peer-policy-final.json", "previous-node-cert.pem", "previous-peer-policy.json",
            "peer-floor-observation.json"}
INSPECT = "inspect-install"
STEPS = (INSPECT, "install", "finalize")
EXPORTS = ("export-install", "export-finalize")


def strict(raw):
    require(b"PRIVATE KEY" not in raw, "private material forbidden")
    value = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(value, dict) and b"PRIVATE KEY" not in canonical(value), "public document required")
    return value


def names(step, regular):
    if step == INSPECT:
        return PROPOSAL | {"rotation.json", "batch.json"}
    require(step in ("install", "finalize"), "unknown input")
    if step == "install":
        return {"fleet-check.json"} | ({"scope.json"} if regular else set())
    return {"commit-receipt.json"} | ({"scope.json"} if regular else {"first-release.json", "first-release.sig"})


def fingerprint(files):
    return digest(canonical({name:digest(data) for name, data in files.items()}))


def validate(files, batch, node, step):
    regular = "scope.json" in files
    require(set(files) == names(step, regular) and NODE.fullmatch(node) and HEX.fullmatch(batch), "wrong inbox")
    for name, raw in files.items():
        if name.endswith(".pem"):
            chain = x509.load_pem_x509_certificates(raw)
            require(chain and b"".join(c.public_bytes(ser.Encoding.PEM) for c in chain) == raw, "certificate only")
        elif name.endswith(".json"):
            strict(raw)
        else:
            require(len(raw) == 64, "detached signature required")
    if regular:
        q = strict(files["scope.json"])
        require(q == dict(batch=batch, publication=step, attempt=str(UUID(q["attempt"]))), "scope differs")
    if step == INSPECT:
        doc, manifest = strict(files["batch.json"]), strict(files["rotation.json"])
        row, = [r for r in doc["nodes"] if r["nodeId"] == node]
        require(digest(files["batch.json"]) == batch and row["proposalDigest"] == digest(files["rotation.json"])
                and manifest["nodeId"] == node and doc["batchId"] == manifest["rotationId"]
                and manifest["files"] == {k:digest(files[k]) for k in PROPOSAL}, "different proposal")
    return fingerprint(files)


def permit(files, bundle, batch, node, generation, step):
    import peer_policy_phase as phase
    from node_fleet_preflight import checked
    from node_finalization_release import verify_node
    raw = bundle["rotation.json"]
    m = strict(raw)
    cert = bundle["control-cert.pem"]
    public = x509.load_pem_x509_certificate(cert).public_key()
    if step == "install":
        grant = checked(strict(files["fleet-check.json"]), public, "install")
        require(grant["proposal"] == digest(raw), "wrong installation grant")
    elif step == "finalize":
        commit = files["commit-receipt.json"]
        expected = phase.commit_body(m, raw)
        if "scope.json" in files:
            value = strict(commit)
            signature = bytes.fromhex(value.pop("controlSignature"))
            require(value == expected, "wrong commit")
            public.verify(signature, phase.canonical(expected)+b"\n")
        else:
            release = files["first-release.json"]
            scope = dict(operation=strict(release)["operation"], batch=batch, node=node, generation=generation,
                         tenant=m["tenantId"], epoch=m["recoveryEpoch"])
            verify_node(release, files["first-release.sig"], scope=scope, commit=commit,
                        expected_commit=expected, control_certificate=cert, trust=HOME/"etc"/TRUST_NAME,
                        batch_nodes=[r["nodeId"] for r in strict(bundle["batch.json"])["nodes"]])


def directory(path):
    path.mkdir(mode=0o700, exist_ok=True)
    require(secure(path).is_dir() and path.stat().st_mode & 0o777 == 0o700, "private directory required")
    return path


def load(folder, step, regular, batch, node):
    key = secure(folder/"ready").read_bytes()
    verify(folder/"ready", key, 0, 0o600)
    files = {}
    for name in names(step, regular):
        raw = secure(folder/name).read_bytes()
        verify(folder/name, raw, 0, 0o600)
        files[name] = raw
    require(validate(files, batch, node, step).encode() == key, "incomplete round")
    return files


def relay_base(batch, step):
    base = secure(HOME/"etc")
    for part in ("renewal-relay", batch, step, "node5", "worker"):
        base = directory(base/part)
    return base


def register(batch, node, step, folder, bundle, files):
    import fcntl
    from tempfile import NamedTemporaryFile
    base = relay_base(batch, step)
    flag = "fleet-check" if step == "install" else "commit-receipt"
    plan = {"worker":WORKER, "worker-root":str(ROOT), "node":node, "bundle":str(bundle),
            "renewal-batch":str(bundle/"batch.json"), flag:str(folder/(flag+".json"))}
    with (base/"lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(not any(os.path.lexists(base/k) for k in ("delivering","completed")), "already delivering")
        scope = base/"scope.json"
        if scope.exists():
            require(strict(secure(scope).read_bytes()) == strict(files["scope.json"]), "attempt differs")
        else:
            publish(HOME, [(scope, files["scope.json"], 0, 0o600)])
        with NamedTemporaryFile(dir=base, delete=False) as out:
            out.write(canonical(plan))
            out.flush()
            os.fsync(out.fileno())
        os.replace(out.name, base/"plan.json")


def receive(step, batch, node, generation, key):
    import fcntl
    require(step in STEPS and HEX.fullmatch(batch) and HEX.fullmatch(key) and NODE.fullmatch(node)
            and os.statvfs(SOURCE).f_flag & os.ST_RDONLY, "invalid offline transfer")
    with (secure(HOME)/"import.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        regular = os.path.lexists(ROOT/"first-fixed-finalized.json") and step != INSPECT
        files = collect(Path(SOURCE), names(step, regular), lambda path:path)
        require(validate(files, batch, node, step) == key, "transfer changed")
        root = directory(directory(HOME/"rounds")/batch)
        bundle = root/INSPECT
        original = files if step == INSPECT else load(bundle, INSPECT, False, batch, node)
        def check():
            permit(files, original, batch, node, int(generation), step)
        check()
        folder = directory(root/step)
        if step != INSPECT:
            folder = directory(folder/key)
        items = [(folder/n, raw, 0, 0o600) for n, raw in files.items()]
        if not (folder/"ready").exists():
            for item in items:
                publish(HOME, [item])
            check()
            publish(HOME, [(folder/"ready", key.encode(), 0, 0o600)])
        require(load(folder, step, regular, batch, node) == files, "different approval")
        check()
        if regular:
            register(batch, node, step, folder, bundle, files)
        print("relay" if regular else "ready")



def result(raw, step, bundle, nonce):
    import peer_policy_phase as phase
    from node_fleet_preflight import challenge
    require(len(raw) <= 2**20, "oversized public result")
    value = strict(raw)
    proposal = bundle["rotation.json"]
    m = strict(proposal)
    if step == INSPECT:
        cert = "previous-node-cert.pem" if value["certificateDER_SHA256"] == m["currentNodeCertificateSHA256"] else "node-cert.pem"
        phase.verify_floor(value, bundle[cert], m, nonce=challenge(nonce, digest(proposal)))
    elif step == "install":
        body = dict(schemaVersion=phase.SCHEMA, rotationId=m["rotationId"], proposalDigest=digest(proposal),
                    targetChannelVersion=m["targetChannelVersion"], nodeId=m["nodeId"],
                    installedNodeCertificateSHA256=m["nextNodeCertificateSHA256"], installedAt=value["installedAt"],
                    restartObserved=True, prePeerFloor=value["prePeerFloor"], postPeerFloor=value["postPeerFloor"],
                    **phase.binding(m))
        require(phase.signed_shape(value, body, "nodeSignature"), "installation result differs")
        x509.load_pem_x509_certificate(bundle["node-cert.pem"]).public_key().verify(
            bytes.fromhex(value["nodeSignature"]), phase.canonical(body)+b"\n")
    elif step == "finalize":
        expected = dict(finalized=True, channelVersion=m["targetChannelVersion"])
        if "archiveSHA256" in value:
            require(HEX.fullmatch(value["archiveSHA256"]), "invalid archive")
            expected.update(archiveSHA256=value["archiveSHA256"])
        else:
            expected.update(rotationId=m["rotationId"], finalPeerPolicyVersion=m["finalPeerPolicyVersion"],
                            finalPeerPolicySHA256=m["finalPeerPolicySHA256"])
        require(value == expected, "finalization differs")
    else:
        from fixed_worker_leaf_rotation import verify_finalized_attestation
        verify_finalized_attestation(value, proposal, {k:bundle[k] for k in PROPOSAL})
    return canonical(value)


def first_result(root, bundle, batch, node, generation):
    """Recover a committed first result without requesting or consuming a new permit."""
    from node_finalization_release import validate_scope
    from node_fixed_runtime import exclusive
    proposal = bundle["rotation.json"]
    m = strict(proposal)
    require(re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", m["rotationId"]), "invalid rotation id")
    with exclusive(ROOT/"leaf-rotation.lock", existing_only=True):
        marker = strict(secure(ROOT/"first-fixed-finalized.json").read_bytes())
        archive = secure(ROOT/"leaf-rotation-finalized"/(m["rotationId"]+".json")).read_bytes()
        proof = strict(archive)
        journal = secure(ROOT/"leaf-rotation.json").read_bytes()
        require(marker == dict(node=node, tenant=m["tenantId"], epoch=m["recoveryEpoch"],
                               version=m["targetChannelVersion"], proposal=digest(proposal), result=digest(archive))
                and proof["rotationManifest"].encode() == proposal and proof["journalRaw"].encode() == journal
                and proof["journal"] == strict(journal) and proof["journal"]["phase"] == "finalized"
                and proof["journal"]["proposalDigest"] == digest(proposal)
                and proof["files"] == {k:bundle[k].decode() for k in PROPOSAL}, "archive differs")
        history = secure(ROOT/"release-history")
        for folder in secure(root/"finalize").iterdir():
            if not HEX.fullmatch(folder.name) or not (folder/"ready").exists():
                continue
            files = load(folder, "finalize", False, batch, node)
            grant = strict(files["first-release.json"])
            scope = dict(operation=grant["operation"], batch=batch, node=node, generation=int(generation),
                         tenant=m["tenantId"], epoch=m["recoveryEpoch"])
            validate_scope(scope)
            slot = digest(canonical(scope))
            done = history/(slot+".done")
            if not done.exists():
                continue
            request = dict(scope=slot, permit=digest(files["first-release.json"]+files["first-release.sig"]),
                           commit=digest(files["commit-receipt.json"]))
            if strict(secure(done).read_bytes()) != dict(request, result=digest(archive)):
                continue
            require(all(grant[k] == v for k,v in scope.items())
                    and str(UUID(grant["nonce"])) == grant["nonce"]
                    and strict(secure(history/(grant["nonce"]+".use")).read_bytes()) == request
                    and proof["commitReceipt"].encode() == files["commit-receipt.json"], "release differs")
            return canonical(dict(finalized=True, channelVersion=marker["version"], archiveSHA256=marker["result"]))
    raise ValueError("no matching finalization")


def execute(step, batch, node, generation, key, nonce):
    require(HEX.fullmatch(batch) and NODE.fullmatch(node) and step in (*STEPS, *EXPORTS, "attest-finalized")
            and (HEX.fullmatch(nonce) if step == INSPECT else nonce == "-"), "bad worker request")
    root = secure(HOME/"rounds"/batch)
    bundle = load(root/INSPECT, INSPECT, False, batch, node)
    if (step == "export-finalize" and
            strict(secure(ROOT/"first-fixed-finalized.json").read_bytes())["proposal"] == digest(bundle["rotation.json"])):
        raw = first_result(root, bundle, batch, node, generation)
        step = "finalize"
    elif step in EXPORTS:
        step = step.removeprefix("export-")
        base = relay_base(batch, step)
        scope = strict(secure(base/"scope.json").read_bytes())
        require(scope["batch"] == batch and scope["publication"] == step
                and secure(base/"completed").read_bytes() == scope["attempt"].encode(), "not completed")
        folder = secure(base/"delivering").read_text("ascii")
        require(re.fullmatch("tmp[a-z0-9_]{8}", folder), "invalid receipt location")
        raw = secure(base/folder/"receipt").read_bytes()
    else:
        args = [sys.executable, "-B", WORKER, step, "--worker-root", str(ROOT), "--bundle", str(root/INSPECT)]
        if step == INSPECT:
            require(key == fingerprint(bundle), "wrong bundle")
            args += ["--nonce", nonce]
        elif step in ("install", "finalize"):
            require(HEX.fullmatch(key) and not os.path.lexists(ROOT/"first-fixed-finalized.json"), "use relay")
            folder = root/step/key
            files = load(folder, step, False, batch, node)
            require(fingerprint(files) == key, "permit changed")
            permit(files, bundle, batch, node, int(generation), step)
            if step == "install":
                args.extend(["--fleet-check", str(folder/"fleet-check.json")])
            else:
                args.extend(["--commit-receipt", str(folder/"commit-receipt.json"),
                             "--first-operation", strict(files["first-release.json"])["operation"],
                             "--first-batch-manifest", str(root/INSPECT/"batch.json"),
                             "--first-release", str(folder/"first-release.json"),
                             "--first-release-signature", str(folder/"first-release.sig")])
        raw = subprocess.run(args, stdin=subprocess.DEVNULL, check=True, capture_output=True).stdout
    sys.stdout.buffer.write(result(raw, step, bundle, nonce))


def export(target, data, protect):
    import tempfile
    if not os.path.lexists(target):
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as out:
            temp = Path(out.name)
            try:
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
            except BaseException:
                out.close()
                temp.unlink(missing_ok=True)
                raise
        try:
            require(protect(temp).read_bytes() == data, "export changed")
            if os.name == "nt":
                os.rename(temp, target)  # Windows refuses an existing destination.
            else:
                import ctypes
                require(ctypes.CDLL(None).renameat2(-100, os.fsencode(temp), -100, os.fsencode(target), 1) == 0,
                        "cannot publish result exclusively")
                fd = os.open(target.parent, os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
        finally:
            temp.unlink(missing_ok=True)
    require(protect(target).read_bytes() == data, "different result already exists")


def run(cfg, home, args):
    from renewal_relay import protected
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=(*STEPS, *EXPORTS, "attest-finalized"))
    parser.add_argument("batch")
    parser.add_argument("--nonce", default="-")
    opts = parser.parse_args(args)
    step, batch, nonce = opts.step, opts.batch, opts.nonce
    require(HEX.fullmatch(batch) and (HEX.fullmatch(nonce) if step == INSPECT else nonce == "-"), "invalid round")
    root = protected(home/"renewal-node5"/batch)
    node = cfg["nodes"]["node5"]
    values = [step, batch, node, str(cfg["generation"])]
    key = "-"
    if step in STEPS:
        started = time.monotonic()
        source = protected(root/step)
        files = collect(source, names(step, (source/"scope.json").exists()), protected)
        key = validate(files, batch, node, step)
        cmd = [*manager(cfg, setup=True, source=source), PREFIX+"renew-import", *values, key]
        answer = subprocess.run(cmd, stdin=subprocess.DEVNULL, check=True, timeout=45, capture_output=True).stdout
        print("PC5 import seconds %.3f" % (time.monotonic()-started), file=sys.stderr)
        require(answer in (b"ready\n", b"relay\n"), "missing completion")
        if answer == b"relay\n":
            print("PC5 ready for renewal relay", step, batch)
            return
    cmd = [*manager(cfg, setup=step in EXPORTS), PREFIX+"renew-worker", *values, key, nonce]
    data = subprocess.run(cmd, stdin=subprocess.DEVNULL, check=True, capture_output=True).stdout
    require(len(data) <= 2**20 and canonical(strict(data)) == data, "invalid export")
    out = root/"results"
    out.mkdir(mode=0o700, exist_ok=True)
    name = step.removeprefix("export-") + ("-"+nonce if step == INSPECT else "") + ".json"
    target = protected(out)/name
    export(target, data, protected)
    print("PC5 result", name)
