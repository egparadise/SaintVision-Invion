"""Start an already created, individually approved replacement without recreating it."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import stat
import secrets
from uuid import UUID

from node_fixed_backup import signed_document
from node_fixed_files import read
from node_fixed_host import inspect_target, observe
from node_fixed_relocation import preserved_after_start, snapshot
from node_fixed_runtime import docker_action, expected_floor, journal_floor, wait_for_published_floor
from node_signed_layout import inspect_projection
from node_transition_approval import HEX, TRUST, digest, require, secure

PURPOSE = "saintvision/fixed-created-start/v2"
MATERIAL = ("node-cert.pem", "ca.pem", "peer-policy.json", "signer.pub")


def record(path, raw):
    # Linking a fully synced file makes the claim immutable even if the process dies.
    import tempfile
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as handle:
        staged = Path(handle.name)
        try:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            staged.unlink(missing_ok=True)
            raise
    try:
        try:
            os.link(staged,path)
        except FileExistsError:
            require(secure(path).read_bytes()==raw,"another replacement owns this record")
        parent=os.open(path.parent,os.O_DIRECTORY|os.O_RDONLY|os.O_NOFOLLOW)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    finally:
        staged.unlink(missing_ok=True)


def verify_enrollment(root, grant, check):
    require(callable(check), "storage start requires live enrollment validation")
    from node_contribution_approval import verify_installed
    require(verify_installed(root, grant) is not False, "storage enrollment approval differs")
    require(check() is not False, "storage enrollment is no longer current")


def start_approved(root, grant, raw, sig, *, enrollment_check=None):
    from node_host_container import start_paused

    def revalidate():
        require(signed_document(raw, sig, PURPOSE, TRUST) == grant, "replacement approval changed")
        if "storagePolicySHA256" in grant.get("journal", {}):
            binding, entry = inspect_target(root)
            require(binding["container"] == grant["container"] and not entry["running"]
                    and digest(secure(root/"fixed-host.json").read_bytes()) == grant["host"],
                    "initial storage target changed")
            initial_storage_floor(binding, grant["journal"])
            verify_enrollment(root, grant, enrollment_check)
            if hasattr(enrollment_check, "before_start"):
                enrollment_check.before_start()

    start_paused(root, grant["container"], docker_action, check=revalidate)


def initial_storage_floor(binding, journal):
    """Derive the only new journal entry permitted by this signed first start."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from node_fixed_files import checked_file, directory, storage_floor, storage_policy
    from node_transition_approval import unique

    raw = secure(Path(binding["configSource"]) / "transition-layout" / "layout.json").read_bytes()
    require(digest(raw) == binding["layout"], "initial layout changed")
    layout = json.loads(raw, object_pairs_hook=unique)
    if "storage" not in layout:
        require("storagePolicySHA256" not in journal, "unexpected storage approval")
        return None
    fingerprint = x509.load_pem_x509_certificate(read(binding, "node-cert.pem")).fingerprint(hashes.SHA256()).hex()
    with directory(binding, "config") as config:
        fd = os.open("storage-by-cert", os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=config)
        try:
            info = os.fstat(fd)
            require((info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) == (0, 1000, 0o750),
                    "unsafe initial policy directory")
            policy, item = checked_file(fd, fingerprint + ".json")
        finally:
            os.close(fd)
    require(item.st_uid == 1000 and stat.S_IMODE(item.st_mode) == 0o400
            and digest(policy) == journal.get("storagePolicySHA256"), "initial storage policy differs")
    version = json.loads(policy, object_pairs_hook=unique)["channel"]["version"]
    require(policy == storage_policy(layout, version, fingerprint), "initial storage scope differs")
    return storage_floor(policy)


def start(root, approval, signature, *, revalidate=None):
    root = secure(root)
    from node_host_container import require_paused
    require_paused(root)
    lock=os.open(root/"created-start.lock",os.O_NOFOLLOW|os.O_RDWR|os.O_CREAT,0o600)
    try:
        info=os.fstat(lock)
        require(stat.S_ISREG(info.st_mode) and info.st_uid==0 and info.st_nlink==1 and
                stat.S_IMODE(info.st_mode)==0o600,"unsafe replacement lock")
        fcntl.flock(lock,fcntl.LOCK_EX)
        raw=secure(approval).read_bytes()
        sig=secure(signature).read_bytes()
        def measure():
            grant=signed_document(raw,sig,PURPOSE,TRUST)
            require(set(grant)=={"purpose","operation","tenant","epoch","node","generation","previous",
                    "container","host","material","expires","journal"},"invalid replacement approval")
            require(str(UUID(grant["operation"]))==grant["operation"] and HEX.fullmatch(grant["previous"])
                    and grant["previous"]!=grant["container"],"invalid replacement lineage")
            binding,target=inspect_target(root)
            require(all(binding[k]==grant[k] for k in ("tenant","epoch","node","generation","container"))
                    and digest(secure(root/"fixed-host.json").read_bytes())==grant["host"],
                    "replacement host differs from approval")
            from node_host_container import check_policy, stopped
            check_policy(binding["container"])
            stopped(grant["previous"])
            predecessor,_=inspect_projection(grant["previous"])
            require(predecessor["status"] in ("created","exited") and not predecessor["running"]
                    and not predecessor["restarting"],"previous container must remain stopped")
            state = Path(binding["stateSource"])
            sources = [m for m in predecessor["Mounts"] if m["Destination"] == "/state"]
            require(len(sources) == 1 and sources[0]["Type"] == "bind"
                    and sources[0]["Source"] == str(state) and sources[0]["RW"] is True,
                    "predecessor journal mount differs")
            journal = grant["journal"]
            storage = initial_storage_floor(binding, journal) if "--storage-policy" in target.get("Args", ()) else None
            if storage:
                verify_enrollment(root, grant, revalidate)
            if predecessor["status"] == "created":
                require(storage is None, "storage enrollment requires an existing linked journal")
                require(journal == {"new": True} and predecessor["started"].startswith("0001-"),
                        "new journal needs an unstarted predecessor")
                if target["status"] == "created":
                    info = (state/"journal").lstat()
                    require(stat.S_ISDIR(info.st_mode) and info.st_uid == 1000
                            and stat.S_IMODE(info.st_mode) == 0o700 and not any((state/"journal").iterdir()),
                            "new journal must be private and empty")
            else:
                expected = {"original", "preserved"} | ({"storagePolicySHA256"} if storage else set())
                require(set(journal) == expected, "missing predecessor journal")
                if storage and target["status"] == "created":
                    require(not os.path.lexists(state/"journal"/storage[0]), "storage floor already present")
                if target["running"] and target["status"] == "running":
                    policy = read(binding, "peer-policy.json")
                    floor = expected_floor(policy)
                    require(digest(policy) == grant["material"]["peer-policy.json"], "replacement policy differs")
                    preserved_after_start(state, journal["preserved"], floor, original=journal["original"], storage=storage)
                else:
                    require(snapshot(state, startup=True, storage=storage) == journal["preserved"],
                            "predecessor identity or job files differ")
                if target["status"] == "created":
                    require(snapshot(state) == journal["original"], "predecessor journal or floor differs")
            require({name:digest(read(binding,name)) for name in MATERIAL}==grant["material"],
                    "replacement public credentials differ")
            require(not target["restarting"] and target["restartCount"]==0,
                    "unexpected replacement restart")
            return grant,target
        grant,target=measure()
        claim=root/"initial-created-start.json"
        body=json.dumps({k:v for k,v in grant.items() if k!="expires"},sort_keys=True,separators=(",",":")).encode()
        if not claim.exists():
            require(target["status"]=="created" and target["running"] is False,
                    "replacement already started without durable intent")
        record(claim,body)
        grant,target=measure()
        if os.path.lexists(root / "leaf-rotation.json"):
            from node_contribution_history import admitted, decode, regular
            require("storagePolicySHA256" in grant["journal"] and callable(revalidate),
                    "rotation journal owns subsequent starts")
            admitted(root, decode(regular(root / "leaf-rotation.json")))
        if target["status"] in ("created", "exited") and target["running"] is False:
            binding, _ = inspect_target(root)
            previous = None if grant["journal"] == {"new": True} and target["status"] == "created" else journal_floor(binding)
            policy = read(binding, "peer-policy.json")
            start_approved(root, grant, raw, sig, enrollment_check=revalidate)
            wait_for_published_floor(binding, previous, expected_floor(policy))
        _,target=measure()
        require(target["status"]=="running" and target["running"] is True,"replacement start not confirmed")
        if grant["journal"] == {"new": True}:
            binding, _ = inspect_target(root)
            policy = read(binding, "peer-policy.json")
            require(digest(policy) == grant["material"]["peer-policy.json"], "replacement policy differs")
            wanted = expected_floor(policy)
            # A recovered response may arrive before first publication. A previously
            # completed start must still have its durable floor.
            previous = wanted if (root/"initial-created-start.done").exists() else None
            wait_for_published_floor(binding, previous, wanted)
        proof = observe(root, secrets.token_hex(32))
        binding, _ = inspect_target(root)
        policy = json.loads(read(binding, "peer-policy.json"))
        require(proof["peerPolicyVersion"] == policy["version"]
                and proof["peerPolicySHA256"] == digest(read(binding, "peer-policy.json")),
                "replacement serving floor differs")
        measure()
        record(root/"initial-created-start.done",body)
        return {"started":True,"container":grant["container"]}
    finally:
        os.close(lock)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("worker-root","approval","signature"):
        parser.add_argument("--"+name, type=Path,required=True)
    args=parser.parse_args()
    print(json.dumps(start(args.worker_root,args.approval,args.signature)))
