"""Prepare, approve, issue, apply or resume one fixed-device post-overlap grant."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
from uuid import uuid4

from cryptography import x509
import psycopg
import peer_policy_phase as phase
from node_first_release_cli import REVIEWED_PILOT, private_file, signing_key
from node_overlap_authorization import MAX_AGE, PURPOSE, VOTE, authorized, check_time, public_key, utc, uuid_text, verify_host
from node_overlap_recovery import canonical, committed_fleet, remaining_fleet, recovery_window
from node_transition_approval import HEX, NODE, TRUST, digest, require, secure

LIMIT = 1024 * 1024


def read(path):
    with secure(Path(path)).open("rb") as stream:
        raw = stream.read(LIMIT + 1)
    require(len(raw) <= LIMIT, "oversized operator input")
    return raw


def publish(path, raw):
    """Link an fsynced, complete sibling; never replace a prior record."""
    import tempfile
    parent = secure(path.parent)
    fd, tmp = tempfile.mkstemp(dir=parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(tmp, path)
        folder = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)
    finally:
        os.unlink(tmp)


@contextmanager
def cp_lock(state):
    """Kernel lease on our own inode; only reclaim an identical stale hard link."""
    import fcntl
    import stat
    anchor = state / "overlap-command.lock"
    fd = os.open(anchor, os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR | os.O_CLOEXEC, 0o600)
    target = state / "leaf-rotation.lock"
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and stat.S_IMODE(info.st_mode) == 0o600,
                "invalid CP lock anchor")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            os.link(anchor, target, follow_symlinks=False)
        except FileExistsError:
            require(os.path.samestat(info, target.lstat()), "another CP writer holds rotation lock")
        require(os.path.samestat(info, target.lstat()) and os.fstat(fd).st_nlink == 2, "CP lock identity differs")
        try:
            yield
        finally:
            require(os.path.samestat(info, target.lstat()), "CP lock replaced")
            target.unlink()
    finally:
        os.close(fd)


def measure(conn, cfg, node):
    import lan_pilot as pilot
    require(digest(read(pilot.__file__)) == REVIEWED_PILOT, "unreviewed CP pilot")
    state_dir = secure(Path(cfg["state"]))
    state = pilot.load(state_dir)
    batch_dir = secure(Path(cfg["batch"]))
    batch_raw, batch, bundles = pilot._batch_material(batch_dir)
    journal = pilot._load_batch_journal(state_dir)
    pilot._assert_batch_journal(journal, manifest_raw=batch_raw, manifest=batch, bundle=batch_dir)
    require(journal["phase"] == "switched" and sorted(journal["stagedNodeIds"]) == sorted(bundles),
            "original commit is not complete")
    tenant, epoch = state["tenantId"], state["epoch"]
    require((tenant, epoch) == (batch["tenantId"], batch["recoveryEpoch"]) and NODE.fullmatch(node),
            "CP scope mismatch")
    conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
    require(conn.execute("SELECT epoch::text FROM inv.control_epoch WHERE singleton FOR SHARE").fetchone() == (epoch,),
            "control epoch changed")
    control = read(state_dir/"control-cert.pem")
    commits = {n:read(Path(cfg["commits"])/(n+".json")) for n in bundles}
    origin, versions = committed_fleet(batch_raw, bundles, commits, control)
    remaining, tip = remaining_fleet(conn, tenant, epoch, origin, versions)
    require(node in remaining, "target has permanently departed")
    for n, version in remaining.items():
        _, proposal, _ = bundles[n]
        row = conn.execute("""SELECT version,certificate_sha256,certificate_not_after FROM inv.node_channels
            WHERE tenant_id=%s AND recovery_epoch=%s AND node_id=%s AND enabled FOR SHARE""", (tenant,epoch,n)).fetchone()
        require(row == (version, proposal["nextNodeCertificateSHA256"], utc(proposal["certificateNotAfter"])),
                "survivor channel changed")
    raw, manifest, files = bundles[node]
    require(read(pilot.node_policy_path(state_dir,state,pilot.node_by_id(state,node))) == files["peer-policy-final.json"],
            "CP did not publish this final policy")
    phase.validate_policy(files["peer-policy-final.json"], manifest, "final", before_write=True)
    require(not conn.execute("""SELECT 1 FROM sv_transition.closed_node_steps c
        JOIN sv_transition.operations o USING(operation) WHERE o.scope=%s AND c.node_id=%s
        AND c.channel_version=%s AND c.certificate_sha256=%s""",
        (tenant+"/"+epoch,node,remaining[node],manifest["nextNodeCertificateSHA256"])).fetchone(),
        "device already closed")
    return origin, tip, raw, manifest, files, commits[node], control


def remote(cfg, node, payload):
    site = cfg["hosts"][node]
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.:-]*",site["host"])
            and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*",site["user"])
            and type(site["port"]) is int and 1 <= site["port"] <= 65535, "invalid pinned target")
    alias = "overlap-" + node
    known = secure(Path(site["knownHosts"]))
    lines = known.read_text("ascii").splitlines()
    require(len(lines) == 1 and lines[0].split()[:2] == [alias,"ssh-ed25519"], "expected one pinned node host key")
    result = subprocess.run(["/usr/bin/ssh","-F","/dev/null","-T","-o","BatchMode=yes","-o","IdentitiesOnly=yes",
        "-o","IdentityAgent=none","-o","ClearAllForwardings=yes","-o","StrictHostKeyChecking=yes",
        "-o","UpdateHostKeys=no","-o","GlobalKnownHostsFile=/dev/null","-o","ConnectTimeout=10",
        "-o","HostKeyAlias="+alias,"-o","UserKnownHostsFile="+str(known),"-i",str(private_file(Path(site["identity"]))),
        "-p",str(site["port"]),site["user"]+"@"+site["host"],"overlap-fixed"],input=canonical(payload),
        stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=120,check=True)
    require(len(result.stdout) <= LIMIT, "oversized node response")
    return phase.strict(result.stdout)


def floor_at_node(cfg, node, manifest, files):
    nonce = secrets.token_hex(32)
    answer = remote(cfg,node,dict(action="observe",nonce=nonce))
    require(set(answer) == {"journal","floor"}, "invalid observation frame")
    phase.verify_floor(answer["floor"],files["node-cert.pem"],manifest,nonce=nonce)
    return answer


def cp_command(args):
    import lan_pilot as pilot
    cfg = phase.strict(read(TRUST/"overlap-cp.json"))
    require(digest(read(pilot.__file__)) == REVIEWED_PILOT, "unreviewed CP pilot")
    state = secure(Path(cfg["state"]))
    with cp_lock(state), psycopg.connect(pilot.load(state)["adminDSN"]) as conn:
        node = args.node
        conn.execute("SET LOCAL lock_timeout='2s'")
        origin, tip, raw, m, files, commit, cp = measure(conn,cfg,node)
        if args.command == "prepare":
            obs = floor_at_node(cfg,node,m,files)
            require(obs["journal"]["phase"] == "restarted", "expected one unfinalized installed target")
            phase.match_floor(obs["floor"],m,"overlap")
            end = recovery_window(m,files["node-cert.pem"])
            now = datetime.now(timezone.utc)
            expiry = min(now + MAX_AGE, end-timedelta(seconds=630))
            require(now < expiry and uuid_text(args.requester), "no usable recovery window")
            grant = dict(purpose=PURPOSE,attemptId=str(uuid4()),supersedes=None,tenant=m["tenantId"],
                    epoch=m["recoveryEpoch"],nodeId=node,requester=args.requester,originalCommitSha256=origin,
                    withdrawalTip=tip,proposalSha256=digest(raw),commitSha256=digest(commit),
                    installationSha256=digest(phase.canonical(obs["journal"]["receipt"])),
                    finalPolicySha256=m["finalPeerPolicySHA256"],channelVersion=m["targetChannelVersion"],
                    certificateSha256=m["nextNodeCertificateSHA256"],certificateNotAfter=m["certificateNotAfter"],
                    issuedAt=now.isoformat(),expiresAt=expiry.isoformat(),approvalFloor=obs["floor"])
            publish(args.out,canonical(grant))
            return
        grant_raw, sig = read(args.grant), read(args.signature)
        grant,_ = authorized(grant_raw,sig,TRUST)
        require((grant["nodeId"],grant["originalCommitSha256"],grant["withdrawalTip"]) == (node,origin,tip),
                "target or current withdrawal lineage differs")
        def check():
            obs = floor_at_node(cfg,node,m,files)
            verify_host(grant_raw,sig,manifest_raw=raw,commit_raw=commit,journal=obs["journal"],
                floor=obs["floor"],node_certificate=files["node-cert.pem"],control_certificate=cp)
        key = grant["attemptId"]
        if args.command == "apply":
            check()
            conn.execute("""INSERT INTO sv_transition.overlap_attempts
                (attempt_id,tenant,epoch,node_id,original_commit,tip,grant_sha,grant_bytes,signatures)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (key,grant["tenant"],grant["epoch"],node,origin,tip,digest(grant_raw),grant_raw,sig))
            conn.commit()  # A lost SSH or CP session must leave the withdrawal fence installed.
        origin2,tip2,*_ = measure(conn,cfg,node)
        require((origin2,tip2)==(origin,tip),"lineage changed")
        record = conn.execute("""SELECT grant_bytes,signatures,archive_sha FROM sv_transition.overlap_attempts
            WHERE attempt_id=%s FOR UPDATE NOWAIT""",(key,)).fetchone()
        require(record and bytes(record[0])==grant_raw and bytes(record[1])==sig and record[2] is None,
                "no matching unfinished attempt")
        check_time(grant,utc(grant["certificateNotAfter"]),datetime.now(timezone.utc))
        # Resume may encounter the exact stopped container after an interrupted restart.
        # The fixed worker validates its retained floor and local target before any start.
        result = remote(cfg,node,dict(action=args.command,grant=grant_raw.hex(),signature=sig.hex()))
        require(result.get("attemptId")==key and HEX.fullmatch(result.get("archiveSHA256","")),
                "host has not settled the exact attempt")
        conn.execute("UPDATE sv_transition.overlap_attempts SET archive_sha=%s WHERE attempt_id=%s",
                     (result["archiveSHA256"],key))
        print(json.dumps({"attemptId":key,"archiveSHA256":result["archiveSHA256"]}))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest="command",required=True)
    p=sub.add_parser("prepare")
    p.add_argument("--node",required=True)
    p.add_argument("--requester",required=True)
    p.add_argument("--out",required=True,type=Path)
    for cmd in ("approve","issue"):
        p=sub.add_parser(cmd)
        p.add_argument("--grant",required=True,type=Path)
        p.add_argument("--key",required=True,type=Path)
        p.add_argument("--password-file",type=Path)
        p.add_argument("--out",required=True,type=Path)
        if cmd=="approve": p.add_argument("--person",required=True)
        else: p.add_argument("--votes",required=True,nargs=2,type=Path)
    for cmd in ("apply","resume"):
        p=sub.add_parser(cmd)
        p.add_argument("--node",required=True)
        p.add_argument("--grant",required=True,type=Path)
        p.add_argument("--signature",required=True,type=Path)
    args=parser.parse_args()
    if args.command not in ("approve","issue"):
        return cp_command(args)
    raw=read(args.grant)
    grant=phase.strict(raw)
    require(raw==canonical(grant) and grant["purpose"]==PURPOSE,"wrong signing purpose")
    check_time(grant,utc(grant["certificateNotAfter"]),datetime.now(timezone.utc))
    key=signing_key(args.key,args.password_file)
    if args.command=="approve":
        require(uuid_text(args.person)!=uuid_text(grant["requester"]),"requester cannot approve")
        vote=key.sign(VOTE.encode()+b"\0"+raw)
        pub,_=public_key(TRUST/"overlap-approvers"/args.person,"approver.pub","approver.spki-sha256")
        pub.verify(vote,VOTE.encode()+b"\0"+raw)
        publish(args.out,canonical({args.person:vote.hex()}))
    else:
        votes={}
        for path in args.votes:
            item=phase.strict(read(path))
            require(len(item)==1 and not votes.keys() & item.keys(),"repeated recovery voter")
            votes.update(item)
        sig=canonical(dict(issuer=key.sign(PURPOSE.encode()+b"\0"+raw).hex(),approvals=votes))
        authorized(raw,sig,TRUST)
        publish(args.out,sig)


if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        sys.exit("Overlap recovery failed ("+type(exc).__name__+").")
