"""Issue a first-finalization permit on the backup custodian using a locked CP measurement."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import tempfile

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import node_finalization_release as release
from node_fixed_backup import CONFIRM, PURPOSE as BACKUP, signed_document, retained_backups
from node_signed_layout import PURPOSE as LAYOUT
from node_transition_approval import TRUST, digest, require, secure, unique

REVIEWED_PILOT = "9fb0fc1f1b705612d75b993cca42b374cb1a971e3e3d0665310c8ffbd4dd6a56"
HISTORY = TRUST / "first-release-history"
LIMIT = 65536


def read_frame(stream):
    raw = stream.readline(LIMIT + 1)
    require(raw.endswith(b"\n") and len(raw) <= LIMIT, "invalid measurement frame")
    return json.loads(raw, object_pairs_hook=unique)


def send_frame(stream, frame):
    raw = release.canonical(frame) + b"\n"
    require(len(raw) <= LIMIT, "oversized measurement")
    stream.write(raw)
    stream.flush()


def measure(pilot, conn, args, scope):
    secure(args.batch)
    secure(args.commits)
    state = pilot.load(args.state)
    raw, batch, bundles = pilot._batch_material(args.batch)
    require((batch["tenantId"], batch["recoveryEpoch"], digest(raw)) ==
            (scope["tenant"], scope["epoch"], scope["batch"]), "unexpected batch scope")
    require((state["tenantId"], state["epoch"]) == (scope["tenant"], scope["epoch"]), "CP scope differs")
    from node_first_release_lineage import lineage
    control = secure(args.state / "control-cert.pem").read_bytes()
    def verify_closure(archive):
        from node_transition_closure import DOMAIN
        body = dict(archive)
        signature = bytes.fromhex(body.pop("controlSignature"))
        x509.load_pem_x509_certificate(control).public_key().verify(signature, DOMAIN+pilot._canonical_json(body))
    previous, recovery_nodes, history = lineage(conn,scope,sorted(bundles),verify_closure)
    journal = pilot._load_batch_journal(args.state)
    pilot._assert_batch_journal(journal, manifest_raw=raw, manifest=batch, bundle=args.batch)
    members = sorted(bundles)
    require(journal["phase"] == "switched" and sorted(journal["stagedNodeIds"]) == members and
            sorted(n["nodeId"] for n in pilot.active_configured_nodes(state)) == members, "incomplete CP commit")
    channels = {}
    for node_id in members:
        node = pilot.node_by_id(state, node_id)
        _, proposal, files = bundles[node_id]
        row = conn.execute(
            "SELECT version,certificate_sha256,enabled,recovery_epoch::text,endpoint,certificate_not_after "
            "FROM inv.node_channels WHERE tenant_id=%s AND node_id=%s FOR SHARE",
            (scope["tenant"], node_id)).fetchone()
        require(row and row[:4] == (proposal["targetChannelVersion"], proposal["nextNodeCertificateSHA256"],
                                     True, scope["epoch"]), "channel stage differs")
        require(control == files["control-cert.pem"] and
                secure(pilot.node_certificate_path(args.state,state,node)).read_bytes() == files["node-cert.pem"] and
                secure(pilot.node_policy_path(args.state,state,node)).read_bytes() == files["peer-policy-final.json"],
                "published certificates or policy differ")
        channels[node_id] = [*row[:5], row[5].isoformat(), digest(files["peer-policy-final.json"])]
    proposal_raw, proposal, _ = bundles[scope["node"]]
    expected = dict(schemaVersion=proposal["schemaVersion"], rotationId=proposal["rotationId"],
                    proposalDigest=digest(proposal_raw), nodeId=scope["node"], channelVersion=proposal["targetChannelVersion"],
                    certificateSHA256=proposal["nextNodeCertificateSHA256"], committed=True)
    commit = secure(args.commits / (scope["node"] + ".json")).read_bytes()
    receipt = json.loads(commit, object_pairs_hook=unique)
    sig = bytes.fromhex(receipt.pop("controlSignature"))
    require(receipt == expected, "control receipt differs")
    cert = x509.load_pem_x509_certificate(control)
    cert.public_key().verify(sig, pilot._canonical_json(expected))
    now = datetime.now(timezone.utc)
    require(cert.not_valid_before_utc <= now < cert.not_valid_after_utc, "CP certificate expired")
    checkpoint = digest(release.canonical([scope, history, journal, channels, digest(control), digest(commit)]))
    return dict(checkpoint=checkpoint, previous=previous, members=recovery_nodes, certificate=control.hex(),
                commit=commit.hex(), expected=expected)


def serve(args):
    packaged_tools=Path(__file__).resolve().parents[2]/"tools"
    if Path(__file__).resolve().parent.name=="lan":
        sys.path.insert(0,str(secure(packaged_tools)))
    import lan_pilot as pilot
    import psycopg
    import select
    incoming = sys.stdin.buffer.raw
    scope = read_frame(incoming)
    release.validate_scope(scope)
    state = secure(args.state)
    pilot_path=secure(Path(pilot.__file__).resolve())
    require(digest(pilot_path.read_bytes())==REVIEWED_PILOT,
            "unreviewed CP pilot")
    def next_command(timeout):
        require(select.select([incoming],[],[],timeout)[0],"measurement request deadline exceeded")
        return read_frame(incoming)
    while True:
        command=next_command(3600)
        if command=="close":
            return
        require(command in ("measure","final"),"unexpected measurement request")
        # No filesystem writer lock is created. An already active publisher,
        # or a journal change across the observed interval, invalidates the read.
        with psycopg.connect(pilot.load(state)["adminDSN"]) as conn:
            conn.execute("SET LOCAL lock_timeout='750ms'")
            conn.execute("SET LOCAL statement_timeout='3s'")
            conn.execute("SET LOCAL idle_in_transaction_session_timeout='4s'")
            conn.execute("SELECT set_config('inv.tenant_id',%s,true)",(scope["tenant"],))
            require(not (state/"leaf-rotation.lock").exists(),"active CP writer")
            journal=secure(pilot._batch_journal_path(state)).read_bytes()
            result=measure(pilot,conn,args,scope)
            require(not (state/"leaf-rotation.lock").exists() and journal==secure(pilot._batch_journal_path(state)).read_bytes(),
                    "CP journal changed during measurement")
            if command=="final":
                send_frame(sys.stdout.buffer,result)
                require(next_command(2)=="close","final publication deadline exceeded")
                return
        send_frame(sys.stdout.buffer,result)


def private_file(path):
    st = secure(path).lstat()
    require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and stat.S_IMODE(st.st_mode) in (0o400, 0o600),
            "private key requires private regular file")
    return path


@contextmanager
def observer(args, scope):
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.:-]*", args.cp_host) and
            re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", args.cp_user) and
            1 <= args.cp_port <= 65535, "invalid CP endpoint")
    known = secure(TRUST / "release-cp.known_hosts")
    lines = known.read_text("ascii").splitlines()
    require(len(lines) == 1 and lines[0].split()[:2] == ["release-control", "ssh-ed25519"],
            "one independently pinned CP host key required")
    command = ["/usr/bin/ssh","-F","/dev/null","-T","-o","BatchMode=yes","-o","StrictHostKeyChecking=yes",
               "-o","HostKeyAlias=release-control","-o","GlobalKnownHostsFile=/dev/null","-o","UpdateHostKeys=no",
               "-o","IdentitiesOnly=yes","-o","IdentityAgent=none","-o","ClearAllForwardings=yes",
               "-o","ConnectTimeout=10","-o","ServerAliveInterval=15","-o","ServerAliveCountMax=2",
               "-o","UserKnownHostsFile=" + str(known),"-i",str(private_file(TRUST / "release-cp.identity")),
               "-p",str(args.cp_port),"-l",args.cp_user,args.cp_host,"measure-first-release"]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,bufsize=0) as peer:
        try:
            send_frame(peer.stdin, scope)
            def sample(command="measure"):
                import select
                send_frame(peer.stdin, command)
                require(select.select([peer.stdout],[],[],15)[0],"CP response deadline exceeded")
                return read_frame(peer.stdout)
            yield sample
            send_frame(peer.stdin, "close")
            require(peer.wait(timeout=15) == 0, "measurement session did not close")
        finally:
            if peer.poll() is None:
                peer.kill()


def signing_key(key_path, password_path):
    password = private_file(password_path).read_bytes().rstrip(b"\r\n") if password_path else None
    require(password is None or 0 < len(password) <= 1024, "invalid private passphrase file")
    key = serialization.load_pem_private_key(private_file(key_path).read_bytes(),password)
    require(isinstance(key,Ed25519PrivateKey), "offline signing key required")
    return key


def private_dir(path):
    secure(path.parent)
    path.mkdir(mode=0o700, exist_ok=True)
    require(stat.S_ISDIR(secure(path).stat().st_mode) and stat.S_IMODE(path.stat().st_mode) == 0o700,
            "private output directory required")
    return path


def publish(path, raw):
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as file:
        tmp = Path(file.name)
        try:
            file.write(raw)
            file.flush()
            os.fsync(file.fileno())
        except BaseException:
            tmp.unlink()
            raise
    try:
        os.replace(tmp,path)
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        tmp.unlink(missing_ok=True)


def retained(path, raw, sig):
    """The caller owns the issuance lock. Keep a single unexpired permit per device and batch."""
    grant = json.loads(raw)
    if path.exists():
        old = json.loads(secure(path).read_bytes(), object_pairs_hook=unique)
        prev, signature = bytes.fromhex(old["permit"]), bytes.fromhex(old["signature"])
        original = json.loads(prev)
        fields = release.SCOPE | {"checkpoint","inventory","controlCommit","restoreEvidence"}
        require(all(original[k] == grant[k] for k in fields), "previous release evidence differs")
        if datetime.fromisoformat(original["expires"]) > datetime.now(timezone.utc):
            return prev, signature
    publish(path,release.canonical(dict(permit=raw.hex(),signature=sig.hex())))
    return raw,sig


def issue(args):
    import fcntl
    require(args.confirm == CONFIRM, "explicit finalization confirmation required")
    def approved(path, sig, purpose):
        return signed_document(secure(path).read_bytes(), secure(sig).read_bytes(), purpose, TRUST)
    layout = approved(args.layout,args.layout_signature,LAYOUT)
    inventory_raw = secure(args.inventory).read_bytes()
    inventory_sig = secure(args.inventory_signature).read_bytes()
    inv = signed_document(inventory_raw,inventory_sig,BACKUP,TRUST)
    scope = dict(operation=args.operation,node=args.node,batch=args.batch_digest,
                 tenant=layout["tenant"],epoch=layout["epoch"],generation=layout["generation"])
    release.validate_scope(scope)
    require(scope["node"] == layout["node"], "signed layout is for another node")
    inventory_pin = secure(TRUST / "first-release-inventories" / (scope["operation"] + ".sha256"))
    require(inventory_pin.read_text("ascii").strip() == digest(inventory_raw), "wrong backup inventory")
    require(args.operator_key_password_file is not None,"encrypted approval key required")
    home = private_dir(HISTORY)
    slot = digest(release.canonical([scope["operation"],scope["node"]]))
    with (home / (slot + ".lock")).open("a+b") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        with observer(args,scope) as sample, retained_backups(args.backup_directory,inv["backups"]) as custody:
            first = sample()
            def checkpoint():
                require(sample() == first, "CP measurement changed")
                return first["checkpoint"]
            commit = bytes.fromhex(first["commit"])
            backup = dict(raw=inventory_raw,signature=inventory_sig,directory=args.backup_directory,
                          operation=scope["operation"],tenant=scope["tenant"],epoch=scope["epoch"],
                          nodes=first["members"],previous_batch=first["previous"])
            values = dict(scope=scope,commit=commit,expected_commit=first["expected"],
                          control_certificate=bytes.fromhex(first["certificate"]))
            class Signer:
                def sign(self,payload):
                    return signing_key(args.operator_key,args.operator_key_password_file).sign(payload)
            release.distinct_authorities(values["control_certificate"])
            raw,sig = release.issue(scope,confirmation=args.confirm,backup=backup,recovery_identity=args.age_identity,
                                    checkpoint=checkpoint,expected_checkpoint=first["checkpoint"],commit=commit,
                                    restore_evidence=None,signer=Signer(),before_sign=lambda:custody(contents=True),
                                    deadline=datetime.fromisoformat(layout["expires"].replace("Z","+00:00")))
            release.verify_node(raw,sig,**values)
            require(approved(args.layout,args.layout_signature,LAYOUT) == layout, "signed layout changed")
            require(secure(args.inventory).read_bytes() == inventory_raw and
                    secure(args.inventory_signature).read_bytes() == inventory_sig and
                    inventory_pin.read_text("ascii").strip() == digest(inventory_raw), "backup inventory changed")
            signed_document(inventory_raw,inventory_sig,BACKUP,TRUST)
            custody()
            require(sample("final")==first,"final CP state changed")
            custody()
            raw,sig = retained(home / (slot + ".json"),raw,sig)
            grant = release.verify_node(raw,sig,**values)
            dest = private_dir(private_dir(args.output_root) / grant["nonce"])
            publish(dest / "permit.json", raw)
            publish(dest / "permit.sig", sig)
    print(json.dumps(dict(permit=str(dest / "permit.json"),signature=str(dest / "permit.sig"))))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command",required=True)
    cp = sub.add_parser("serve")
    for name in ("state","batch","commits"):
        cp.add_argument("--"+name,type=Path,required=True)
    custodian = sub.add_parser("issue")
    for name in ("layout","layout-signature","inventory","inventory-signature","backup-directory",
                 "age-identity","operator-key","output-root"):
        custodian.add_argument("--"+name,type=Path,required=True)
    for name in ("cp-host","cp-user","operation","node","confirm","batch-digest"):
        custodian.add_argument("--"+name,required=True)
    custodian.add_argument("--operator-key-password-file", type=Path)
    custodian.add_argument("--cp-port",type=int,default=22)
    args = parser.parse_args()
    try:
        (serve if args.command == "serve" else issue)(args)
    except Exception:
        print("First finalization release refused; check installed trust, custody and committed stage.",file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
