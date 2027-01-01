"""Bind the fixed-layout renewal worker to the installed host and daemon-local paths."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import subprocess
import stat

from node_fixed_backup import signed_document
from node_fixed_files import NAMES, read, publish, directory, PublicationPending, stable_read
from node_fixed_host import PURPOSE, check_binding, inspect_target, observe
from node_signed_layout import PURPOSE as LAYOUT
from node_transition_approval import TRUST, digest, require, secure, unique

_root = None


def activate(root):
    global _root
    require(_root is None or _root == root, "one fixed target per invocation")
    inspect_target(root)
    _root = root


def credential(path):
    return path.parent == _root and path.name in NAMES


def read_active(path):
    binding, _ = inspect_target(_root)
    return read(binding, path.name)


def write_active(path, raw):
    binding, _ = inspect_target(_root)
    publish(binding, path.name, raw)
    require(inspect_target(_root)[0] == binding, "fixed host changed during publication")


def context(root):
    binding, _ = inspect_target(root)
    location = Path(binding["configSource"]) / "transition-layout"
    value = {}
    for label, parent, prefix in (("host",root,"fixed-host"),("layout",location,"layout")):
        value[label] = secure(parent/(prefix+".json")).read_bytes().decode()
        value[label+"Signature"] = secure(parent/(prefix+".sig")).read_bytes().hex()
    require(json.loads(value["host"],object_pairs_hook=unique) == binding, "host binding changed")
    verify_context(value, binding["node"], binding["tenant"], binding["epoch"], datetime.now(timezone.utc))
    return value


def verify_context(value,node,tenant,epoch,at):
    require(isinstance(value,dict) and set(value)=={"host","hostSignature","layout","layoutSignature"},
            "signed fixed context required")
    host = signed_document(value["host"].encode(),bytes.fromhex(value["hostSignature"]),PURPOSE,TRUST,at=at)
    layout = signed_document(value["layout"].encode(),bytes.fromhex(value["layoutSignature"]),LAYOUT,TRUST,at=at)
    check_binding(host)
    require(host["layout"]==digest(value["layout"].encode()) and
            all(doc["node"]==node and doc["tenant"]==tenant and doc["epoch"]==epoch for doc in (host,layout))
            and all(host[k]==layout[k] for k in ("generation","configSource","stateSource")),
            "signed fixed host and node binding differ")
    return host,layout


def prepare_storage(target, manifest, files):
    """Use only the verified fixed target and validated renewal bundle, under leaf-rotation.lock."""
    layout = json.loads(target["layout"], object_pairs_hook=unique)
    if "storage" not in layout:
        return
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from node_fixed_files import publish_storage_policy
    host = json.loads(target["host"], object_pairs_hook=unique)
    fingerprint = x509.load_pem_x509_certificate(files["node-cert.pem"]).fingerprint(hashes.SHA256()).hex()
    require((manifest["tenantId"], manifest["nodeId"], manifest["recoveryEpoch"]) ==
            (layout["tenant"], layout["node"], layout["epoch"])
            and fingerprint == manifest["nextNodeCertificateSHA256"]
            and fingerprint != manifest["currentNodeCertificateSHA256"]
            and manifest["targetChannelVersion"] == manifest["currentChannelVersion"] + 1,
            "storage channel renewal differs")
    publish_storage_policy(host, layout, manifest["targetChannelVersion"], fingerprint)


def stable_context(value):
    # Only for comparing already verified archived and live authorities. A fresh
    # independent signature may extend the validity of the same device layout.
    host=json.loads(value["host"],object_pairs_hook=unique)
    layout=json.loads(value["layout"],object_pairs_hook=unique)
    return ({k:v for k,v in host.items() if k not in {"expires","layout"}},
            {k:v for k,v in layout.items() if k!="expires"})


_stop_scope = None
_challenge = None

def prepare_stop(args,worker):
    global _stop_scope
    import peer_policy_phase as phase
    from node_renewal_stop import binding
    host,_=inspect_target(args.worker_root)
    batch_raw=worker._regular(args.renewal_batch)
    batch=phase.strict(batch_raw)
    proposal=worker._regular(args.bundle/"rotation.json")
    rows=[r for r in batch["nodes"] if r["nodeId"]==host["node"]]
    require(len(rows)==1 and rows[0]["proposalDigest"]==digest(proposal)
            and batch["batchId"]==phase.strict(proposal)["rotationId"],"stop batch differs")
    _stop_scope=(phase.strict(proposal),binding(args.renewal_attempt,host["tenant"],host["node"],host["epoch"],
            digest(batch_raw),args.command,host["container"],digest(proposal)), args.stop_exchange)

def prior_observation(root, action, manifest, files, proposal):
    """Only an exact, unfinished publication can diverge from its running process."""
    import base64
    import fixed_worker_plain_rotation as rotation
    import peer_policy_phase as phase
    record = rotation._record(root)
    if not record or record["rotationId"] != manifest["rotationId"]:
        return None
    install = action == "install"
    if record["phase"] not in (("installing", "installed") if install else ("finalizing",)):
        return None
    require(record["proposalDigest"] == proposal and record["publicationIntent"] is True
            and record["peerSchemaVersion"] == 4 and record["restartRequired"] is True
            and record["peerPhaseBinding"] == phase.binding(manifest)
            and stable_context(context(root)) == stable_context(record["targetContext"]),
            "interrupted publication differs")
    previous = files["previous-node-cert.pem" if install else "node-cert.pem"]
    policy = files["previous-peer-policy.json" if install else "peer-policy-overlap.json"]
    target = files["node-cert.pem"]
    target_policy = files["peer-policy-overlap.json" if install else "peer-policy-final.json"]
    binding, _ = inspect_target(root)
    cert, published = read(binding, "node-cert.pem"), read(binding, "peer-policy.json")
    allowed = [(target, target_policy)]
    if record["phase"] != "installed":
        allowed.extend(((previous, policy), (target, policy)))
    require((cert, published) in allowed, "unexpected partial publication")
    if (cert, published) == (previous, policy):
        return None
    proof = record["prePeerFloor"] if install else record["receipt"]["postPeerFloor"]
    phase.verify_floor(proof, previous, manifest, fresh=False)
    phase.match_floor(proof, manifest, "current" if install else "overlap")
    require("servingInstanceSHA256" in proof and journal_floor(binding) == expected_floor(policy),
            "publication already restarted or durable floor differs")
    return previous, dict(Certificate=base64.b64encode(previous).decode(), DiskCertificate=digest(cert),
                          DiskPolicy=digest(published), Nonce=proof["nonce"], ObservedAt=proof["observedAt"],
                          Policy=base64.b64encode(policy).decode(), Signature=proof["nodeSignature"])


def floor(root,manifest,files):
    global _challenge
    binding,_=inspect_target(root)
    require((binding["node"],binding["tenant"],binding["epoch"]) ==
            (manifest["nodeId"],manifest["tenantId"],manifest["recoveryEpoch"]),"fixed proposal identity differs")
    if _stop_scope and _challenge is None:
        from cryptography import x509
        from node_renewal_stop import Challenge
        expected,scope,folder=_stop_scope
        require(manifest==expected,"stop proposal changed")
        require(scope["container"]==binding["container"],"stop target changed")
        require_idle_adoption(root)
        prior = prior_observation(root, scope["publication"], manifest, files, scope["proposal"])
        challenge=Challenge(scope,lambda nonce:observe(root,nonce,prior=prior))
        challenge.exchange(folder,x509.load_pem_x509_certificate(files["control-cert.pem"]).public_key())
        _challenge=challenge
        return challenge.request["floor"]
    return observe(root,secrets.token_hex(32))


def docker_action(action,cid):
    require(action in ("stop","start"), "invalid fixed container operation")
    result = subprocess.run(["/usr/bin/docker","--host","unix:///var/run/docker.sock",action,cid],
                            stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                            env={"PATH":"/usr/bin:/bin","HOME":"/nonexistent"},timeout=75)
    require(result.returncode==0,"fixed container action uncertain; inspect and resume")


class MissingJournalFloor(FileNotFoundError):
    """Only the final file inside an already verified journal was absent."""


def journal_floor(binding, *, with_identity=False):
    from node_fixed_files import checked_file, floor_identity
    with directory(binding, "state") as state:
        journal = os.open("journal", os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW, dir_fd=state)
        try:
            owner = os.fstat(journal)
            if "journalObject" in binding:
                from node_fixed_files import verify_directory
                verify_directory(journal,binding,"journal")
            require(owner.st_uid == 1000 and stat.S_IMODE(owner.st_mode) == 0o700, "unsafe serving journal")
            try:
                raw, info = checked_file(journal, ".peer-policy")
            except FileNotFoundError:
                require(os.path.samestat(owner, os.stat("journal", dir_fd=state, follow_symlinks=False)),
                        "journal was replaced")
                raise MissingJournalFloor("journal floor missing") from None
            require(info.st_uid == 1000 and stat.S_IMODE(info.st_mode) == 0o600, "unsafe serving floor")
            return (raw, floor_identity(info)) if with_identity else raw
        finally:
            os.close(journal)


def expected_floor(policy):
    return json.dumps({"Version": json.loads(policy)["version"], "Hash": digest(policy)},
                      separators=(",", ":")).encode()


def wait_for_published_floor(binding, previous, expected):
    from node_fixed_files import DisplacedFloor, floor_check
    target = None

    def sample():
        nonlocal target
        try:
            actual, observed = journal_floor(binding, with_identity=True)
        except DisplacedFloor as change:
            floor_check(target is None, "repeat")
            floor_check(previous is not None and change.prior == previous, "prior")
            floor_check(json.loads(previous)["Version"] < json.loads(expected)["Version"], "version")
            target = change.target
            raise PublicationPending("previous floor replaced during read") from None
        except MissingJournalFloor:
            if previous is not None or target is not None:
                raise
            raise PublicationPending("initial journal floor not yet published") from None
        if target is not None:
            floor_check(observed == target, "identity")
            floor_check(actual == expected, "target")
        elif actual != expected:
            require(actual == previous, "unexpected journal floor during restart")
            raise PublicationPending("replacement did not publish expected floor")
        target = observed
        return (observed, actual), actual

    stable_read(sample)


def require_idle_adoption(root):
    """Check the actual signed command and journal, without starting a second server."""
    binding, entry = inspect_target(root)
    args = list(entry["Args"])
    require(entry["running"] and not entry["restarting"] and entry["status"] == "running"
            and args.count("--serve")==1, "running signed service required")
    args[args.index("--serve")] = "--adoption-check"
    proc = subprocess.run(["/usr/bin/docker","--host","unix:///var/run/docker.sock",
                           "exec",binding["container"],"/inv-node",*args],
                          stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                          timeout=18,env={"PATH":"/usr/bin:/bin","HOME":"/nonexistent"})
    require(proc.returncode == 0, "adoption check refused")
    report = json.loads(proc.stdout,object_pairs_hook=unique)
    require(set(report)=={"BinarySHA256","LimitsSHA256","ConfigSHA256","Items","Ready"}
            and report["Ready"] is True and report["BinarySHA256"]==binding["executable"]
            and isinstance(report["Items"],list)
            and all(isinstance(row,dict) and row.get("Decision")=="complete"
                    and row.get("Reason")=="receipt_bound" for row in report["Items"])
            and (binding,entry)==inspect_target(root), "adoption is not idle or host changed")
    return report


def restart(root, *, check=None):
    binding,entry=inspect_target(root)
    require(entry["running"] and not entry["restarting"],"use resume-publication for a stopped target")
    if check is not None:
        check()
    regular = check is None and os.path.lexists(root/"first-fixed-finalized.json")
    if regular:
        require(_challenge is not None,"regular stop requires a fresh CP response")
        require_idle_adoption(root)
    from node_host_container import require_paused, start_paused
    require_paused(root)
    if regular:
        _challenge.before_stop(binding["container"])
    docker_action("stop",binding["container"])
    checked,stopped=inspect_target(root)
    require(checked==binding and stopped["status"]=="exited" and not stopped["running"],
            "fixed target did not stop")
    previous = journal_floor(binding)
    policy = read(binding, "peer-policy.json")
    expected = expected_floor(policy)
    if check is not None:
        check()
    start_paused(root, binding["container"], docker_action, check=check)
    checked,running=inspect_target(root)
    require(checked==binding and running["running"] and not running["restarting"],
            "fixed target failed to start")
    wait_for_published_floor(binding, previous, expected)


def stopped_entries(root,expected):
    return stable_read(lambda: _stopped_sample(root, expected), timeout=15)


def _stopped_sample(root,expected):
    import stat
    from node_fixed_files import checked_file
    binding,entry=inspect_target(root)
    require(not entry["running"] and entry["status"]=="exited" and not entry["restarting"]
            and stable_context(context(root))==stable_context(expected),"stopped fixed context differs")
    values={name:read(binding,name) for name in NAMES}
    flags=os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_RDONLY
    with directory(binding,"state") as state:
        journal=os.open("journal",flags,dir_fd=state)
        try:
            info=os.fstat(journal)
            require(info.st_uid==1000 and stat.S_IMODE(info.st_mode)==0o700,"invalid stopped journal owner")
            for name in ("identity.json",".peer-policy"):
                raw,info=checked_file(journal,name)
                require(info.st_uid==1000 and not info.st_mode & 0o077,"invalid stopped journal file")
                values["journal/"+name]=raw
        finally:
            os.close(journal)
    return (binding, entry, values), values


def credential_archive(root):
    def sample():
        binding,entry=inspect_target(root)
        values = {name:read(binding,name) for name in NAMES}
        return (binding, entry, values), values
    return None,stable_read(sample, timeout=15)
from contextlib import contextmanager

@contextmanager
def exclusive(path, *, existing_only=False):
    """Use a crash-released lock without taking over a legacy writer's intent."""
    import fcntl
    import stat
    require(not os.path.lexists(path),"unreconciled predecessor node lock")
    lock=path.with_name(path.name+".v4")
    access = os.O_RDONLY if existing_only else os.O_RDWR | os.O_CREAT
    fd=os.open(lock,access | os.O_NOFOLLOW | os.O_CLOEXEC,0o600)
    try:
        info=os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid==os.geteuid() and info.st_nlink==1
                and stat.S_IMODE(info.st_mode)==0o600,"unsafe fixed rotation lock")
        try:
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("another fixed node writer is active") from None
        require(os.path.samestat(info,lock.lstat()) and not os.path.lexists(path),"fixed rotation lock changed")
        yield
    finally:
        os.close(fd)
