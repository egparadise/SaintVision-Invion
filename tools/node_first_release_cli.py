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
from node_first_release_signing import RemoteSigner, SignatureTimeout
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


def isolated_peer(conn, scope, node, proposed, row, survivors, *, staged=True):
    tenant = scope["tenant"]
    device = node["nodeId"]
    require(node.get("credentialRevoked") is True and row[:4] == (
        proposed["targetChannelVersion" if staged else "currentChannelVersion"]+1,
        proposed["nextNodeCertificateSHA256" if staged else "currentNodeCertificateSHA256"], False, scope["epoch"]),
        "isolated channel differs from the committed device")
    require(conn.execute("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s FOR SHARE",
                         (tenant,)).fetchone() == (True,), "assignments must be closed")
    require(conn.execute("SELECT status,recovery_epoch::text FROM inv.nodes WHERE tenant_id=%s AND node_id=%s FOR SHARE",
                         (tenant,device)).fetchone() == ("quarantined",scope["epoch"]), "device is not quarantined")
    decision=conn.execute("""SELECT r.operation,r.response,a.content_digest,a.quarantine_evidence,r.request_id::text
        FROM inv.containment_requests r JOIN inv.containment_approvals a
          ON a.tenant_id=r.tenant_id AND a.consumed_request_id=r.request_id AND a.node_id=r.node_id
        WHERE r.tenant_id=%s AND r.node_id=%s AND r.operation IN ('resume','quarantine')
          AND r.response IS NOT NULL AND a.status='consumed' AND a.recovery_epoch=%s
        ORDER BY (r.response->'control'->>'version')::bigint DESC LIMIT 1""",
        (tenant,device,scope["epoch"])).fetchone()
    require(decision and decision[0]=="quarantine","operator quarantine receipt required")
    receipt=decision[1]["quarantineReceipt"]
    evidence=receipt["evidence"]
    require(evidence==decision[3] and receipt["approvalDigest"]==decision[2] and
            receipt["receiptId"]==decision[4] and receipt["nodeId"]==device and
            evidence["certificate"]==row[1], "signed quarantine differs")
    events=conn.execute("""SELECT version, action, certificate_sha256, recorded_at FROM inv.node_channel_audit
        WHERE tenant_id=%s AND node_id=%s ORDER BY version""",(tenant,device)).fetchall()
    require(events and len(events)==row[0] and all(v==i for i,(v,*_) in enumerate(events,1))
            and all(before[3]<after[3] for before,after in zip(events,events[1:]))
            and events[-1][:3]==(row[0],"revoke",row[1]), "revocation history is incomplete or superseded")
    revoked=events[-1][3].astimezone(timezone.utc)
    isolated=datetime.fromisoformat(receipt["recordedAt"])
    if evidence["mode"]=="already-revoked":
        require(evidence["channelVersion"]==row[0] and evidence["revokedAt"]==revoked.isoformat()
                and revoked<isolated,"historical revocation differs")
    else:
        require(evidence["mode"]=="quarantine-before-revoke" and evidence["channelVersion"]==row[0]-1
                and events[-2][1:3]==("provision",row[1]) and events[-2][3]<isolated<revoked,
                "later revocation differs from quarantine")
    return dict(device=device,reasonCode=receipt["reasonCode"],interval=evidence["stoppedInterval"],
                receiptId=receipt["receiptId"],recordedAt=receipt["recordedAt"],approvalDigest=decision[2],
                mode=evidence["mode"],certificate=row[1],revocationVersion=row[0],revokedAt=revoked.isoformat(),
                survivors=survivors)


def founding_departure(pilot, conn, path, state, journal, batch, bundles, active, scope):
    """Read the one applied, still-open departure under the same membership fence."""
    from node_renewal_survivors import history, validate_inventory
    removed, = set(bundles) - set(active)
    records = history(conn, state)
    require(set(records) == {removed} and
            validate_inventory(conn, pilot, path, state, records, pending=removed) == set(active),
            "approved founding departure required")
    from node_renewal_survivors import open_departure
    return open_departure(conn, pilot, state, journal, batch, bundles, active, scope["batch"],
                          removed, records[removed])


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
    previous, recovery_nodes, history = lineage(conn,scope,sorted(bundles),verify_closure,bundles)
    journal = pilot._load_batch_journal(args.state)
    pilot._assert_batch_journal(journal, manifest_raw=raw, manifest=batch, bundle=args.batch)
    members = sorted(bundles)
    require(journal["phase"] == "switched", "incomplete CP commit")
    active = sorted(n["nodeId"] for n in pilot.active_configured_nodes(state))
    isolated = None
    if active != members:
        require(len(members)==5 and len(active)==4 and set(active)<set(members) and scope["node"] in active,
                "incomplete CP survivor set")
    departure = None
    if active != members and state.get("origin") == "fleet-founding":
        departure, pin = founding_departure(pilot, conn, args.state, state, journal, batch, bundles, active, scope)
        history = [*history, pin]
    else:
        require(sorted(journal["stagedNodeIds"]) == members, "incomplete CP commit")
    configured = {n["nodeId"]: n for n in pilot.configured_nodes(state)} if active != members else None
    channels = {}
    for node_id in members:
        node = configured[node_id] if configured is not None else pilot.node_by_id(state, node_id)
        _, proposal, files = bundles[node_id]
        row = conn.execute(
            "SELECT version,certificate_sha256,enabled,recovery_epoch::text,endpoint,certificate_not_after "
            "FROM inv.node_channels WHERE tenant_id=%s AND node_id=%s FOR SHARE",
            (scope["tenant"], node_id)).fetchone()
        require(row, "missing committed device channel")
        if node_id in active:
            if configured is not None:
                require(conn.execute("""SELECT FROM inv.nodes WHERE tenant_id=%s AND node_id=%s
                    AND recovery_epoch=%s AND status <> 'quarantined' FOR SHARE""",
                    (scope["tenant"],node_id,scope["epoch"])).fetchone() is not None,
                    "surviving device is quarantined or absent")
            require(row[:4] == (proposal["targetChannelVersion"], proposal["nextNodeCertificateSHA256"],
                                True, scope["epoch"]), "channel stage differs")
        else:
            isolated = isolated_peer(conn,scope,node,proposal,row,active, staged=node_id in journal["stagedNodeIds"])
            release.validate_isolation(isolated,scope)
        require(control == files["control-cert.pem"], "control certificate differs")
        if departure and node_id not in active:
            require(isolated["receiptId"] == departure["quarantine"]["receipt"]["receiptId"]
                    and isolated["revocationVersion"] == departure["revokedVersion"]
                    and isolated["revokedAt"] == departure["revokedAt"], "departure isolation changed")
            channels[node_id] = [*row[:5], row[5].isoformat(), None]
            continue
        require(secure(pilot.node_certificate_path(args.state,state,node)).read_bytes() == files["node-cert.pem"] and
                secure(pilot.node_policy_path(args.state,state,node)).read_bytes() == files["peer-policy-final.json"],
                "published certificates or policy differ")
        channels[node_id] = [*row[:5], row[5].isoformat(), digest(files["peer-policy-final.json"])]
    proposal_raw, proposal, _ = bundles[scope["node"]]
    require(proposal["nodeId"] == scope["node"] and proposal["schemaVersion"] == pilot.peer_phase.SCHEMA,
            "unexpected first-finalization proposal")
    expected = pilot.peer_phase.commit_body(proposal, proposal_raw)
    commit = secure(args.commits / (scope["node"] + ".json")).read_bytes()
    receipt = json.loads(commit, object_pairs_hook=unique)
    sig = bytes.fromhex(receipt.pop("controlSignature"))
    require(receipt == expected, "control receipt differs")
    cert = x509.load_pem_x509_certificate(control)
    cert.public_key().verify(sig, pilot._canonical_json(expected))
    now = datetime.now(timezone.utc)
    require(cert.not_valid_before_utc <= now < cert.not_valid_after_utc, "CP certificate expired")
    checkpoint = digest(release.canonical([scope, history, journal, channels, digest(control), digest(commit)]))
    extra = {}
    if departure is not None:
        extra["departure"] = pin
    if isolated is not None:
        checkpoint = digest(release.canonical([checkpoint,isolated]))
        extra["isolation"] = isolated
    return dict(**extra,checkpoint=checkpoint, previous=previous, members=recovery_nodes, certificate=control.hex(),
                commit=commit.hex(), expected=expected)


def timed_command(incoming, timeout):
    import select
    import time
    deadline = time.monotonic() + timeout
    raw = bytearray()
    while len(raw) < LIMIT:
        left = deadline - time.monotonic()
        require(left > 0 and select.select([incoming], [], [], left)[0], "measurement request deadline exceeded")
        byte = incoming.read(1)
        require(byte and time.monotonic() < deadline, "incomplete measurement request")
        if byte == b"\n":
            return json.loads(raw, object_pairs_hook=unique)
        raw.extend(byte)
    raise ValueError("oversized measurement request")


def serve(args):
    packaged_tools=Path(__file__).resolve().parents[2]/"tools"
    if Path(__file__).resolve().parent.name=="lan":
        sys.path.insert(0,str(secure(packaged_tools)))
    import lan_pilot as pilot
    import psycopg
    from node_departure_session import publication_input, publication_session
    local = publication_input(args)
    incoming = sys.stdin.buffer.raw
    scope = read_frame(incoming)
    release.validate_scope(scope)
    state = secure(args.state)
    pilot_path=secure(Path(pilot.__file__).resolve())
    require(digest(pilot_path.read_bytes())==REVIEWED_PILOT,
            "unreviewed CP pilot")
    while True:
        command=timed_command(incoming, 3600)
        if command=="close":
            return
        require(command in ("measure","final"),"unexpected measurement request")
        # No filesystem writer lock is created. An already active publisher,
        # or a journal change across the observed interval, invalidates the read.
        current = pilot.load(state)
        if local is None:
            connection = psycopg.connect(current["adminDSN"])
        else:
            before = pilot._load_batch_journal(state)
            raw, manifest, members = pilot._batch_material(args.batch)
            pilot._assert_batch_journal(before, manifest_raw=raw, manifest=manifest, bundle=args.batch)
            require(digest(raw) == scope["batch"] and scope["node"] in set(members) - {local[0]},
                    "unexpected departure measurement")
            connection = publication_session(local, current, before, members, pilot, ("switched",))
        with connection as conn:
            conn.execute("SET LOCAL lock_timeout='750ms'")
            conn.execute("SET LOCAL statement_timeout='3s'")
            conn.execute("SET LOCAL idle_in_transaction_session_timeout='4s'")
            conn.execute("SELECT set_config('inv.tenant_id',%s,true)",(scope["tenant"],))
            require(not (state/"leaf-rotation.lock").exists(),"active CP writer")
            journal=secure(pilot._batch_journal_path(state)).read_bytes()
            if local is not None:
                require(pilot.load(state) == current and pilot._load_batch_journal(state) == before,
                        "publication changed before measurement")
            result=measure(pilot,conn,args,scope)
            if local is not None:
                require(result.get("departure") and pilot.load(state) == current,
                        "departure changed during measurement")
            require(not (state/"leaf-rotation.lock").exists() and journal==secure(pilot._batch_journal_path(state)).read_bytes(),
                    "CP journal changed during measurement")
            if command=="final":
                send_frame(sys.stdout.buffer,result)
                require(timed_command(incoming, 2)=="close","final publication deadline exceeded")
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


def retained(path, raw, sig, *, departure=None):
    """The caller owns the issuance lock. Keep a single unexpired permit per device and batch."""
    grant = json.loads(raw)
    if path.exists():
        old = json.loads(secure(path).read_bytes(), object_pairs_hook=unique)
        prev, signature = bytes.fromhex(old["permit"]), bytes.fromhex(old["signature"])
        original = json.loads(prev, object_pairs_hook=unique)
        fields = release.SCOPE | {"checkpoint","inventory","controlCommit","restoreEvidence"}
        if departure is not None and original.get("purpose") == release.PURPOSE:
            # Only a verified, expired ordinary permit can give way to the first
            # freshly measured isolated permit. Never move between departures.
            before = datetime.fromisoformat(original["verifiedAt"])
            end = datetime.fromisoformat(original["expires"])
            require(release.HEX.fullmatch(departure) and grant["purpose"] == release.ISOLATED_PURPOSE
                    and set(original) == release.FIELDS and before.tzinfo == end.tzinfo == timezone.utc
                    and before < end <= before + release.MAX_AGE
                    and end <= datetime.fromisoformat(grant["verifiedAt"]) <= datetime.now(timezone.utc)
                    and original["nonce"] != grant["nonce"] and original["checkpoint"] != grant["checkpoint"],
                    "previous ordinary release still active or inconsistent")
            signed_document(prev, signature, release.PURPOSE, TRUST, at=before)
            fields.remove("checkpoint")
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
    exchange = getattr(args,"sign_exchange",None)
    require(exchange is not None or args.operator_key_password_file is not None,"encrypted approval key required")
    home = private_dir(HISTORY)
    slot = digest(release.canonical([scope["operation"],scope["node"]]))
    with (home / (slot + ".lock")).open("a+b") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        with observer(args,scope) as sample, retained_backups(args.backup_directory,inv["backups"]) as custody:
            first = sample()
            isolation=first.get("isolation")
            require((isolation is None and getattr(args,"isolated_receipt",None) is None) or
                    (isolation is not None and args.isolated_receipt==isolation["receiptId"]),
                    "explicit approval of the measured operator quarantine receipt required")
            def checkpoint():
                require(sample() == first, "CP measurement changed")
                return first["checkpoint"]
            commit = bytes.fromhex(first["commit"])
            backup = dict(raw=inventory_raw,signature=inventory_sig,directory=args.backup_directory,
                          operation=scope["operation"],tenant=scope["tenant"],epoch=scope["epoch"],
                          nodes=first["members"],previous_batch=first["previous"])
            values = dict(scope=scope,commit=commit,expected_commit=first["expected"],
                          control_certificate=bytes.fromhex(first["certificate"]))
            if isolation is not None:
                values["batch_nodes"] = first["members"]
            class Signer:
                def sign(self,payload):
                    return signing_key(args.operator_key,args.operator_key_password_file).sign(payload)
            signer = Signer() if exchange is None else RemoteSigner(
                exchange,directory=private_dir,publish=publish,check=secure)
            release.distinct_authorities(values["control_certificate"])
            raw,sig = release.issue(scope,confirmation=args.confirm,backup=backup,recovery_identity=args.age_identity,
                                    checkpoint=checkpoint,expected_checkpoint=first["checkpoint"],commit=commit,
                                    restore_evidence=None,signer=signer,before_sign=lambda:custody(contents=True),
                                    isolation=isolation, deadline=datetime.fromisoformat(layout["expires"].replace("Z","+00:00")))
            release.verify_node(raw,sig,**values)
            require(approved(args.layout,args.layout_signature,LAYOUT) == layout, "signed layout changed")
            require(secure(args.inventory).read_bytes() == inventory_raw and
                    secure(args.inventory_signature).read_bytes() == inventory_sig and
                    inventory_pin.read_text("ascii").strip() == digest(inventory_raw), "backup inventory changed")
            signed_document(inventory_raw,inventory_sig,BACKUP,TRUST)
            custody()
            require(sample("final")==first,"final CP state changed")
            custody()
            raw,sig = retained(home / (slot + ".json"),raw,sig,departure=first.get("departure"))
            grant = release.verify_node(raw,sig,**values)
            dest = private_dir(private_dir(args.output_root) / grant["nonce"])
            publish(dest / "permit.json", raw)
            publish(dest / "permit.sig", sig)
    print(json.dumps(dict(permit=str(dest / "permit.json"),signature=str(dest / "permit.sig"))))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command",required=True)
    cp = sub.add_parser("serve", allow_abbrev=False)
    cp.add_argument("--installation-fd", type=int)
    cp.add_argument("--stopped-node")
    cp.add_argument("--departure-id")
    for name in ("state","batch","commits"):
        cp.add_argument("--"+name,type=Path,required=True)
    custodian = sub.add_parser("issue")
    for name in ("layout","layout-signature","inventory","inventory-signature","backup-directory",
                 "age-identity","output-root"):
        custodian.add_argument("--"+name,type=Path,required=True)
    for name in ("cp-host","cp-user","operation","node","confirm","batch-digest"):
        custodian.add_argument("--"+name,required=True)
    custodian.add_argument("--isolated-receipt", help="ID of the operator quarantine receipt reviewed for this release")
    signing = custodian.add_mutually_exclusive_group(required=True)
    signing.add_argument("--operator-key",type=Path)
    signing.add_argument("--sign-exchange",type=Path,
                         help="wait here for node_first_release_signing.py on the operator's PC")
    custodian.add_argument("--operator-key-password-file", type=Path)
    custodian.add_argument("--cp-port",type=int,default=22)
    args = parser.parse_args()
    try:
        (serve if args.command == "serve" else issue)(args)
    except SignatureTimeout:
        print("No operator signature arrived before the permit deadline. Nothing was issued; run issue again.",
              file=sys.stderr)
        return 1
    except Exception:
        print("First finalization release refused; check installed trust, custody and committed stage.",file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
