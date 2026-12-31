"""Prepare, approve, issue, apply or resume one fixed-device post-overlap grant."""
import argparse
from contextlib import ExitStack, contextmanager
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
# The release bundle keeps the reviewed CP pilot under tools and its worker
# protocol under deploy/lan. Use only siblings of this installed script.
_here = Path(__file__).resolve().parent
if _here.name == "lan" and _here.parent.name == "deploy":
    sys.path.insert(0,str(_here.parent.parent/"tools"))
elif _here.name == "tools":
    sys.path.append(str(_here.parent/"deploy"/"lan"))
import peer_policy_phase as phase
from node_first_release_cli import REVIEWED_PILOT, private_file, signing_key
from node_overlap_attempt import database_time, admit, require_unfinished, resume_live
from node_overlap_authorization import host_state_sha256, attempt_record_sha256, verify_votes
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
        # Only competing recovery commands take this lease. A revocation
        # writer uses the short-lived rotation link, never this anchor.
        @contextmanager
        def rotation():
            require(os.path.samestat(info, anchor.lstat()), "CP lock anchor replaced")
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
        yield rotation
    finally:
        os.close(fd)


def require_idle(conn, tenant, epoch, node):
    # Recheck the same gate and approval after every network round trip.
    require(not conn.autocommit, "idle proof requires a live transaction")
    proof = conn.execute("SELECT * FROM sv_transition.overlap_require_idle(%s,%s,%s)",
                         (tenant,epoch,node)).fetchall()
    require(len(proof)==1 and all(proof[0]), "approved closed gate and idle device required")
    return proof[0]


def idle_proof(conn, raw, key_path):
    from cryptography.hazmat.primitives.serialization import load_pem_private_key
    from node_overlap_authorization import IDLE_DOMAIN
    grant = phase.strict(raw)
    version, approval = require_idle(conn,grant["tenant"],grant["epoch"],grant["nodeId"])
    key = load_pem_private_key(read(key_path),password=None)
    now = database_time(conn)
    check_time(grant,utc(grant["certificateNotAfter"]),now)
    body = dict(grant=digest(raw), gateVersion=version, approval=str(approval),
                nonce=secrets.token_hex(32), issuedAt=now.isoformat())
    return dict(body=body, signature=key.sign(IDLE_DOMAIN+canonical(body)).hex())


def measure(conn, cfg, node, *, settling=False):
    import lan_pilot as pilot
    require(digest(read(pilot.__file__)) == REVIEWED_PILOT, "unreviewed CP pilot")
    state_dir = secure(Path(cfg["state"]))
    state = pilot.load(state_dir)
    batch_dir = secure(Path(cfg["batch"]))
    batch_raw, batch, bundles = pilot._batch_material(batch_dir)
    journal = pilot._load_batch_journal(state_dir)
    pilot._assert_batch_journal(journal, manifest_raw=batch_raw, manifest=batch, bundle=batch_dir)
    require(journal["phase"] == "switched" and set(journal["stagedNodeIds"]) <= set(bundles),
            "original commit is not complete")
    tenant, epoch = state["tenantId"], state["epoch"]
    require((tenant, epoch) == (batch["tenantId"], batch["recoveryEpoch"]) and NODE.fullmatch(node),
            "CP scope mismatch")
    conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
    idle = None if settling else require_idle(conn,tenant,epoch,node)
    control = read(state_dir/"control-cert.pem")
    commits = {n:read(Path(cfg["commits"])/(n+".json")) for n in bundles}
    origin, versions = committed_fleet(batch_raw, bundles, commits, control)
    remaining, tip = remaining_fleet(conn, tenant, epoch, origin, versions, recovery_login=True)
    ancestors = ()
    if remaining == versions and set(versions) != {n["nodeId"] for n in pilot.active_configured_nodes(state)}:
        from node_renewal_survivors import recovery_members
        # Only the fully verified projection can advance this membership.
        ancestors = (tip,)
        remaining, tip = recovery_members(conn, pilot, state, origin, batch_raw, bundles, journal, versions)
    require(set(remaining) <= set(journal["stagedNodeIds"]) and
            (set(journal["stagedNodeIds"]) == set(bundles) or tip is not None),
            "incomplete staged recovery fleet")
    require(node in remaining, "target has departed")
    active = conn.execute("""SELECT node_id,version FROM sv_transition.overlap_lock_fleet(%s,%s)
        ORDER BY node_id""",(tenant,epoch)).fetchall()
    require(active == sorted(remaining.items()), "active recovery fleet changed")
    for n, version in remaining.items():
        _, proposal, _ = bundles[n]
        row = conn.execute("""SELECT version,certificate_sha256,certificate_not_after FROM sv_transition.overlap_lock_fleet(%s,%s)
            WHERE node_id=%s""", (tenant,epoch,n)).fetchone()
        require(row == (version, proposal["nextNodeCertificateSHA256"], utc(proposal["certificateNotAfter"])),
                "survivor channel changed")
    raw, manifest, files = bundles[node]
    require(read(pilot.node_policy_path(state_dir,state,pilot.node_by_id(state,node))) == files["peer-policy-final.json"],
            "CP did not publish this final policy")
    phase.validate_policy(files["peer-policy-final.json"], manifest, "final", before_write=not settling)
    if not settling:
        require_unfinished(conn,tenant,epoch,node,remaining[node],manifest["nextNodeCertificateSHA256"])
    # Do not retain or print the underlying private state in diagnostics.
    stamp = (idle, digest(canonical(journal)), digest(canonical(pilot.configured_nodes(state))),
             digest(batch_raw), {n:digest(value) for n,value in commits.items()}, ancestors)
    return origin, tip, raw, manifest, files, commits[node], control, remaining, stamp


class MissingServingFloor(ValueError):
    """Safe operator guidance for two fail-closed worker states."""


def _exchange(argv, payload, *, timeout=120):
    return subprocess.run(argv, input=canonical(payload), stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, timeout=timeout, check=False)


def pinned_command(site, node, command):
    require(command in ("overlap-fixed", "overlap-confirm", "contribution-fixed"), "unsupported receiver")
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.:-]*",site["host"])
            and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*",site["user"])
            and type(site["port"]) is int and 1 <= site["port"] <= 65535, "invalid pinned target")
    alias = "overlap-" + node
    known = secure(Path(site["knownHosts"]))
    lines = known.read_text("ascii").splitlines()
    require(len(lines) == 1 and lines[0].split()[:2] == [alias,"ssh-ed25519"], "expected one pinned node host key")
    return ["/usr/bin/ssh","-F","/dev/null","-T","-o","BatchMode=yes","-o","IdentitiesOnly=yes",
        "-o","IdentityAgent=none","-o","ClearAllForwardings=yes","-o","StrictHostKeyChecking=yes",
        "-o","UpdateHostKeys=no","-o","GlobalKnownHostsFile=/dev/null","-o","ConnectTimeout=10",
        "-o","HostKeyAlias="+alias,"-o","UserKnownHostsFile="+str(known),"-i",str(private_file(Path(site["identity"]))),
        "-p",str(site["port"]),site["user"]+"@"+site["host"],command]


def remote(cfg, node, payload, *, command="overlap-fixed"):
    result = _exchange(pinned_command(cfg["hosts"][node], node, command), payload)
    if result.returncode == 44:
        from node_overlap_authorization import OverlapGrantExpired
        raise OverlapGrantExpired("recovery authorization expired")
    if result.returncode in (42,43):
        point = "after final policy replacement" if result.returncode == 42 else "after container stop"
        raise MissingServingFloor(f"No signed device floor {point}. Keep assignment closed, isolate the device, "
                                  "and use signed withdrawal and re-enrollment after expiry.")
    result.check_returncode()
    require(len(result.stdout) <= LIMIT, "oversized node response")
    return phase.strict(result.stdout)


def floor_at_node(cfg, node, manifest, files):
    nonce = secrets.token_hex(32)
    answer = remote(cfg,node,dict(action="observe",nonce=nonce))
    require(set(answer) == {"journal","floor"}, "invalid observation frame")
    phase.verify_floor(answer["floor"],files["node-cert.pem"],manifest,nonce=nonce)
    return answer


def lock_parent(conn, attempt, node, origin, tip, tenant, epoch, ancestors=()):
    row = conn.execute("""SELECT grant_bytes,signatures,archive_sha,superseded_by
        FROM sv_transition.overlap_attempts WHERE attempt_id=%s AND tenant=%s AND epoch=%s
        AND node_id=%s AND original_commit=%s AND array_position(%s::text[],tip) IS NOT NULL AND predecessor IS NULL AND NOT EXISTS (SELECT FROM sv_transition.overlap_withdrawal_closures c WHERE c.attempt_id=overlap_attempts.attempt_id) FOR UPDATE NOWAIT""",
        (attempt,tenant,epoch,node,origin,[tip,*ancestors])).fetchone()
    require(row and row[2:] == (None,None), "parent missing, settled or already superseded")
    raw, sig = bytes(row[0]), bytes(row[1])
    prior,_ = authorized(raw,sig,TRUST)
    require(database_time(conn) >= utc(prior["expiresAt"]), "parent still valid")
    return attempt_record_sha256(raw,sig)


def settled(cfg, conn, grant, raw, sig, m, files, node, exchange):
    def inspect_attempt(nonce):
        return exchange(lambda: remote(cfg,node,dict(action="settle",attemptId=grant["attemptId"],grantSha256=digest(raw),nonce=nonce)))
    return record_settlement(conn, grant, raw, sig, m, files, inspect_attempt)


def record_settlement(conn, grant, raw, sig, m, files, inspect_attempt):
    key = grant["attemptId"]
    def current():
        return conn.execute("""SELECT grant_bytes,signatures,archive_sha FROM sv_transition.overlap_attempts
        WHERE attempt_id=%s AND superseded_by IS NULL AND NOT EXISTS (SELECT FROM sv_transition.overlap_withdrawal_closures c WHERE c.attempt_id=overlap_attempts.attempt_id) FOR UPDATE NOWAIT""",(key,)).fetchone()
    row = current()
    require(row and bytes(row[0])==raw and bytes(row[1])==sig,"settlement input differs")
    nonce = secrets.token_hex(32)
    result = inspect_attempt(nonce)
    require(current() == row, "settlement attempt changed during inspection")
    require(result.get("attemptId")==key and result.get("grantSha256")==digest(raw)
            and HEX.fullmatch(result.get("archiveSHA256","")), "no matching host completion")
    journal=result["journal"]
    require(journal["phase"]=="finalized" and journal["proposalDigest"]==grant["proposalSha256"]
            and digest(phase.canonical(journal["receipt"]))==grant["installationSha256"]
            and digest(phase.canonical(journal["targetContext"]))==grant["hostContextSha256"],"settled journal differs")
    proof=result["floor"]
    phase.verify_floor(proof,files["node-cert.pem"],m,nonce=nonce)
    phase.match_floor(proof,m,"final")
    require(proof["servingPID"] == 1 and proof["journalUID"] == 1000, "settled process or custody differs")
    for field in ("journalIdentitySHA256","servingExecutableSHA256"):
        require(proof[field]==grant["approvalFloor"][field],"settled device differs")
    archive=result["archiveSHA256"]
    if row[2] is None:
        conn.execute("UPDATE sv_transition.overlap_attempts SET archive_sha=%s WHERE attempt_id=%s",(archive,key))
    else:
        require(row[2]==archive,"different completed archive")
    return dict(attemptId=key,archiveSHA256=archive)


def cp_command(args):
    import lan_pilot as pilot
    cfg = phase.strict(read(TRUST/"overlap-cp.json"))
    require(digest(read(pilot.__file__)) == REVIEWED_PILOT, "unreviewed CP pilot")
    state = secure(Path(cfg["state"]))
    with cp_lock(state) as rotation, psycopg.connect(cfg["recoveryDSN"]) as conn, ExitStack() as locks:
        if args.command=="confirm":
            require(os.environ.get("SSH_ORIGINAL_COMMAND")=="overlap-confirm","restricted issuer query required")
            req=sys.stdin.buffer.read(LIMIT+1)
            require(len(req)<=LIMIT,"oversized confirmation")
            request=phase.strict(req)
            grant_raw=bytes.fromhex(request["grant"])
            grant=phase.strict(grant_raw)
            require(HEX.fullmatch(request["nonce"]) and grant["purpose"]==PURPOSE,"invalid confirmation")
            node=grant["nodeId"]
        else:
            node=args.node
        def acquire():
            locks.enter_context(rotation())
            conn.execute("SET LOCAL lock_timeout='2s'")
            require(conn.execute("""SELECT session_user=current_user AND
                current_user='sv_overlap_operator_'||d.oid::text AND NOT r.rolsuper
                AND NOT r.rolbypassrls AND NOT r.rolinherit AND NOT r.rolcreaterole
                AND NOT EXISTS(SELECT FROM pg_auth_members m WHERE m.member=r.oid)
                FROM pg_roles r, pg_database d WHERE r.rolname=current_user AND d.datname=current_database()""")
                .fetchone() == (True,), "dedicated recovery login required")
            require(phase.strict(read(TRUST/"overlap-cp.json")) == cfg, "CP configuration changed")

        acquire()
        read_only = args.command == "settle"
        if args.command in ("apply", "resume", "settle"):
            grant_raw, sig = read(args.grant), read(args.signature)
            grant,_ = authorized(grant_raw,sig,TRUST)
            if args.command == "resume" and database_time(conn) >= utc(grant["expiresAt"]):
                read_only = True
        def snapshot():
            return measure(conn,cfg,node,settling=read_only)

        baseline = snapshot()
        origin, tip, raw, m, files, commit, cp, members, stamp = baseline
        ancestors = stamp[-1]

        def exchange(call):
            # End even SELECT transactions: the fleet and idle proofs take
            # transaction locks. No pending write may leak into this wait.
            conn.rollback()
            locks.close()
            answer = call()
            acquire()
            require(snapshot() == baseline, "recovery scope changed during SSH")
            if args.command in ("apply", "resume", "settle"):
                require((read(args.grant), read(args.signature)) == (grant_raw, sig),
                        "recovery inputs changed during SSH")
                authorized(grant_raw, sig, TRUST)
            return answer

        def observe():
            return exchange(lambda: floor_at_node(cfg,node,m,files))

        if args.command=="confirm":
            require((origin,tip,digest(raw),digest(commit))==(grant["originalCommitSha256"],grant["withdrawalTip"],
                    grant["proposalSha256"],grant["commitSha256"]), "CP state changed since approval")
            obs=observe()
            require(digest(phase.canonical(obs["journal"]["receipt"]))==grant["installationSha256"],
                    "installation changed since approval")
            from node_overlap_authorization import verify_observation
            require((grant["tenant"], grant["epoch"], grant["nodeId"]) == (m["tenantId"], m["recoveryEpoch"], node),
                    "confirmation scope differs")
            verify_observation(grant, set(), manifest_raw=raw, commit_raw=commit, journal=obs["journal"],
                               floor=obs["floor"], node_certificate=files["node-cert.pem"], control_certificate=cp)
            if grant["supersedes"]:
                prior=grant["supersedes"]
                require(lock_parent(conn,prior["attemptId"],node,origin,tip,m["tenantId"],m["recoveryEpoch"],ancestors)==prior["recordSha256"]
                        and host_state_sha256(obs["journal"],obs["floor"])==prior["hostStateSha256"],"superseded state changed")
            else:
                require(obs["journal"]["phase"]=="restarted","target no longer unfinalized")
                phase.match_floor(obs["floor"],m,"overlap")
            print(json.dumps(dict(nonce=request["nonce"],grantSha256=digest(grant_raw))))
            return
        if args.command == "prepare":
            obs = observe()
            predecessor=None
            if args.supersedes:
                uuid_text(args.supersedes)
                parent_hash=lock_parent(conn,args.supersedes,node,origin,tip,m["tenantId"],m["recoveryEpoch"],ancestors)
                require(obs["journal"]["phase"] in ("restarted","finalizing"),"settle completed work first")
                observed_phase="overlap" if obs["floor"]["peerPolicyVersion"]==m["overlapPeerPolicyVersion"] else "final"
                phase.match_floor(obs["floor"],m,observed_phase)
                predecessor=dict(attemptId=args.supersedes,recordSha256=parent_hash,
                                 hostStateSha256=host_state_sha256(obs["journal"],obs["floor"]))
            else:
                require(obs["journal"]["phase"] == "restarted", "expected one unfinalized installed target")
                phase.match_floor(obs["floor"],m,"overlap")
            end = recovery_window(m,files["node-cert.pem"])
            now = database_time(conn)
            expiry = min(now + MAX_AGE, end-timedelta(seconds=630))
            require(now < expiry and uuid_text(args.requester), "no usable recovery window")
            grant = dict(purpose=PURPOSE,attemptId=str(uuid4()),supersedes=predecessor,tenant=m["tenantId"],
                    epoch=m["recoveryEpoch"],nodeId=node,requester=args.requester,originalCommitSha256=origin,
                    withdrawalTip=tip,proposalSha256=digest(raw),commitSha256=digest(commit),
                    installationSha256=digest(phase.canonical(obs["journal"]["receipt"])),
                    finalPolicySha256=m["finalPeerPolicySHA256"],channelVersion=m["targetChannelVersion"],
                    certificateSha256=m["nextNodeCertificateSHA256"],certificateNotAfter=m["certificateNotAfter"],
                    hostContextSha256=digest(phase.canonical(obs["journal"]["targetContext"])),
                    approvalStateSha256=host_state_sha256(obs["journal"],obs["floor"]),
                    issuedAt=now.isoformat(),expiresAt=expiry.isoformat(),approvalFloor=obs["floor"])
            publish(args.out,canonical(grant))
            return
        require((grant["nodeId"],grant["originalCommitSha256"]) == (node,origin)
                and (grant["withdrawalTip"] == tip or
                     (args.command in ("settle", "resume") and grant["withdrawalTip"] in ancestors)),
                "target or current withdrawal lineage differs")
        if read_only:
            result = settled(cfg,conn,grant,grant_raw,sig,m,files,node,exchange)
            conn.commit()
            print(json.dumps(result))
            return
        def check():
            obs = observe()
            verify_host(grant_raw,sig,manifest_raw=raw,commit_raw=commit,journal=obs["journal"],
                floor=obs["floor"],node_certificate=files["node-cert.pem"],control_certificate=cp)
            return obs
        key = grant["attemptId"]
        if args.command == "apply":
            obs=check()
            def admission():
                admit(conn,grant_raw,sig,TRUST,node=node,tenant=m["tenantId"],epoch=m["recoveryEpoch"],
                      origin=origin,tip=tip,members=members,ancestors=ancestors,observed_state=host_state_sha256(obs["journal"],obs["floor"]))

            # Validate the entire admission first. exchange rolls this trial
            # transaction back. Fence is idempotent for the exact signed grant.
            admission()
            ack = exchange(lambda: remote(cfg,node,dict(action="fence",grant=grant_raw.hex(),signature=sig.hex())))
            require(ack == dict(attemptId=key,grantSha256=digest(grant_raw)), "worker fence differs")
            admission()
            conn.commit()  # Keep the durable gate closed before issuing an idle proof.
            conn.execute("SET LOCAL lock_timeout='2s'")
        require(snapshot() == baseline, "lineage changed")
        resume_live(conn,grant,grant_raw,sig)
        check()
        resume_live(conn,grant,grant_raw,sig)
        proof = idle_proof(conn,grant_raw,state/"control-key.pem")
        result = exchange(lambda: remote(cfg,node,dict(action=args.command,grant=grant_raw.hex(),signature=sig.hex(),idle=proof)))
        resume_live(conn,grant,grant_raw,sig)
        require(result.get("attemptId")==key and HEX.fullmatch(result.get("archiveSHA256","")),
                "host has not settled the exact attempt")
        proof = settled(cfg,conn,grant,grant_raw,sig,m,files,node,exchange)
        require(proof["archiveSHA256"] == result["archiveSHA256"], "reobserved archive differs")
        conn.commit()
        print(json.dumps(proof))


from node_requester_identity import request_message, verify_request


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest="command",required=True)
    p=sub.add_parser("prepare")
    p.add_argument("--node",required=True)
    p.add_argument("--requester",required=True)
    p.add_argument("--supersedes")
    sub.add_parser("confirm")
    p.add_argument("--out",required=True,type=Path)
    for cmd in ("request","approve","issue"):
        p=sub.add_parser(cmd)
        p.add_argument("--grant",required=True,type=Path)
        p.add_argument("--key",required=True,type=Path)
        p.add_argument("--password-file",type=Path)
        p.add_argument("--out",required=True,type=Path)
        if cmd=="approve": p.add_argument("--person",required=True)
        if cmd in ("approve", "issue"):
            p.add_argument("--request-signature", required=True, type=Path)
        if cmd == "issue":
            p.add_argument("--votes",required=True,nargs=2,type=Path)
    for cmd in ("apply","resume","settle"):
        p=sub.add_parser(cmd)
        p.add_argument("--node",required=True)
        p.add_argument("--grant",required=True,type=Path)
        p.add_argument("--signature",required=True,type=Path)
    args=parser.parse_args()
    if args.command not in ("request","approve","issue"):
        return cp_command(args)
    raw=read(args.grant)
    grant=phase.strict(raw)
    require(raw==canonical(grant) and grant["purpose"]==PURPOSE,"wrong signing purpose")
    check_time(grant,utc(grant["certificateNotAfter"]),datetime.now(timezone.utc))
    key=signing_key(args.key,args.password_file)
    if args.command == "request":
        signature = key.sign(request_message(PURPOSE, raw)).hex()
        verify_request(TRUST, PURPOSE, raw, grant["requester"], signature)
        publish(args.out, canonical({"requester": signature}))
        return
    request = phase.strict(read(args.request_signature))
    require(set(request) == {"requester"}, "one requester signature required")
    verify_request(TRUST, PURPOSE, raw, grant["requester"], request["requester"])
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
        verify_votes(grant,raw,votes,TRUST)
        nonce=secrets.token_hex(32)
        confirmation=remote(phase.strict(read(TRUST/"overlap-issuer.json")),"control",
                            dict(nonce=nonce,grant=raw.hex()),command="overlap-confirm")
        require(confirmation==dict(nonce=nonce,grantSha256=digest(raw)), "independent CP confirmation required")
        check_time(grant,utc(grant["certificateNotAfter"]),datetime.now(timezone.utc))
        sig=canonical(dict(requester=request["requester"],issuer=key.sign(PURPOSE.encode()+b"\0"+raw).hex(),approvals=votes))
        authorized(raw,sig,TRUST)
        publish(args.out,sig)


if __name__=="__main__":
    try:
        main()
    except MissingServingFloor as exc:
        sys.exit(str(exc))
    except Exception as exc:
        sys.exit("Overlap recovery failed ("+type(exc).__name__+").")
