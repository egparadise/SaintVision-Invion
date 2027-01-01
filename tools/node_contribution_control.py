"""PC3-only contribution controller. Never serialize argparse, environment or the archive."""
from contextlib import contextmanager
from dataclasses import asdict
import os
from pathlib import Path
import signal
import subprocess
import sys
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat, load_pem_private_key

import node_contribution_enrollment as host
import node_contribution_history as history
import node_contribution_wire as wire
from node_contribution_approval import STAGE, canonical, load, proposal
from node_fixed_runtime import stable_context
from node_transition_approval import HEX, NODE, TRUST, digest, require, secure


def record(path, data):
    from node_created_start import record as publish
    publish(path, data)


def credentials(site, raw):
    archive, batch, step, _, material, verified = history.retirement_record(site, raw)
    journal = verified["journal"]
    context = stable_context(journal["targetContext"])
    previous = context[0]
    require(batch["batchId"] == journal["rotationId"] and len(archive["nodeFinalizations"]) == 5
            and journal["phase"] == "finalized" and journal["restartRequired"] is False
            and journal["peerSchemaVersion"] == 4 and previous["workerRoot"] == site["previousRoot"]
            and all(previous[k] == site[k] for k in ("tenant","epoch","node")), "not a five-node closure")
    leaf = x509.load_pem_x509_certificate(material["node-cert.pem"])
    control = x509.load_pem_x509_certificate(material["control-cert.pem"])
    key_path = secure(Path(site["controlKey"]))
    require(key_path.stat().st_nlink == 1 and not key_path.stat().st_mode & 0o077, "unprotected control key")
    key = load_pem_private_key(key_path.read_bytes(), password=None)
    require(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw) == control.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw), "wrong control key")
    anchor = dict(previous=previous["container"], context=digest(canonical(context)),
                  journal=digest(verified["journalRaw"].encode()), attestation=digest(step),
                  retirement=digest(raw), rotation=journal["rotationId"],
                  evidence=digest(history.decode(step)["evidence"].encode()),
                  material={name:digest(material[prior]) for name,prior in (
                      ("ca.pem","ca.pem"), ("node-cert.pem","node-cert.pem"),
                      ("peer-policy.json","peer-policy-final.json"))})
    return archive, step, journal["targetChannelVersion"], anchor, leaf, key


def bootstrap(cur, site, archive, *, restoring=False):
    if restoring:
        # registration(restoring=True) locks the target and rejects its own
        # unfinished renewal. server_closure also pins its exact signed close.
        return
    # Each membership addition first publishes without a renewal scope. The
    # fifth device is covered by its own signed close, as are the four renewals.
    batch = digest(archive["batchManifest"].encode())
    steps = archive["nodeFinalizations"]
    require(len(steps) == 5, "missing initial member")
    for node, step in sorted(steps.items()):
        manifest = history.decode(history.decode(history.decode(step)["evidence"])["rotationManifest"])
        row = cur.execute("""SELECT s.channel_version, s.certificate_sha256, s.evidence_digest
            FROM sv_transition.closed_node_steps s JOIN sv_transition.operations o USING(operation)
            JOIN inv.node_channels c ON c.tenant_id=%s AND c.recovery_epoch=%s AND c.node_id=s.node_id
                AND c.version=s.channel_version AND c.certificate_sha256=s.certificate_sha256
            WHERE o.scope=%s AND o.phase='complete' AND s.node_id=%s AND c.enabled
                AND c.certificate_not_after>clock_timestamp()
            ORDER BY s.channel_version DESC LIMIT 1 FOR SHARE OF s,o,c""",
            (site["tenant"], site["epoch"], site["tenant"]+"/"+site["epoch"], node)).fetchone()
        require(row and tuple(row.values()) == (manifest["targetChannelVersion"],
                manifest["nextNodeCertificateSHA256"], digest(step.encode())), "different fleet closure")
    group = cur.execute("""SELECT m.before_nodes, m.added_node FROM sv_transition.membership_additions m
        JOIN sv_transition.successor_batches b ON b.kind='membership' AND b.authority_id=m.grant_id
        WHERE m.tenant=%s AND m.epoch=%s AND m.phase='handed-over' AND cardinality(m.after_nodes)=5
        AND b.phase='accepted' AND b.candidate_digest=%s FOR SHARE OF m,b""",
        (site["tenant"], site["epoch"], batch)).fetchone()
    require(group and len(set(group["before_nodes"])) == 4
            and set(group["before_nodes"]) | {group["added_node"]} == set(steps), "different initial group")
    row = cur.execute("""SELECT array_agg(DISTINCT s.node_id) AS members,
          max(f.ended_at) <= clock_timestamp() AND
          clock_timestamp() < max(f.ended_at) + interval '120 hours' AS fresh
        FROM inv.node_renewal_scopes s JOIN inv.node_renewal_fences f USING(attempt_id,tenant_id,node_id)
        WHERE s.tenant_id=%s AND s.epoch=%s AND s.batch_sha256=%s
        AND s.node_id=ANY(%s) AND s.publication='finalize' AND f.phase='verified'""",
        (site["tenant"],site["epoch"],batch,list(steps))).fetchone()
    require(set(row["members"] or ()) == set(group["before_nodes"])
            and row["fresh"] is True, "five-day enrollment window closed")
    require(not cur.execute("""SELECT 1 FROM inv.node_renewal_scopes s
        LEFT JOIN inv.node_renewal_fences f USING(attempt_id,tenant_id,node_id)
        JOIN inv.node_channels c USING(tenant_id,node_id)
        WHERE s.tenant_id=%s AND s.epoch=%s AND
        (s.channel_version>c.version OR f.phase IS DISTINCT FROM 'verified') LIMIT 1""",
        (site["tenant"],site["epoch"])).fetchone(), "renewal in progress")


def current(cur, site, credentials_, operation, *, checking=False, restoring=None):
    archive, step, version, anchor, leaf, _ = credentials_
    if restoring is None:
        row, proof, status = host.registration(cur, site, site["contribution"], checking=checking)
    else:
        proof = host.registration(cur, site, None, restoring=True)
        row, status = restoring["registration"], None
    gate = cur.execute("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s FOR SHARE",
                       (site["tenant"],)).fetchone()
    require(gate and gate["kill_switch"] is True, "close assignments first")
    require(row["registered_by_user_id"] == site["owner"] and proof.version == version
            and proof.certificate_sha256 == leaf.fingerprint(hashes.SHA256()).hex(), "owner or channel differs")
    history.server_closure(cur, site, asdict(proof), archive, step)
    bootstrap(cur, site, archive, restoring=restoring is not None)
    return dict(purpose=STAGE, operation=operation, scope=wire.scope(site),
                registration=row, channel=asdict(proof), closure=anchor), proof, status


def bundle(root, stage=False):
    prefix = "stage-" if stage else ""
    doc = proposal(root/("stage.json" if stage else "proposal.json"))
    return dict(proposal=doc, issuer=load(root/(prefix+"issuer.json")),
                votes=[load(root/(prefix+"vote"+str(n)+".json")) for n in (1,2)])


def command(site):
    if site["transport"] == "local":
        return [sys.executable, "-B", str(secure(Path(__file__).with_name("node_contribution_receiver.py")))]
    from node_overlap_command import pinned_command
    require(set(site["transport"]) == {"host","user","port","knownHosts","identity"}, "unexpected transport")
    return pinned_command(site["transport"], site["node"], "contribution-fixed")


@contextmanager
def connect(site):
    env = {"PATH":"/usr/bin:/bin", "HOME":"/nonexistent", "SSH_ORIGINAL_COMMAND":"contribution-fixed"}
    process = subprocess.Popen(command(site), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, env=env, close_fds=True)
    def timeout(*_):
        raise TimeoutError("device response missing")
    previous = signal.signal(signal.SIGALRM, timeout)
    signal.alarm(160)
    try:
        yield process.stdout, process.stdin
        process.stdin.close()
        require(process.wait(timeout=5) == 0 and not process.stdout.read(1), "unexpected device exit")
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)
        if process.poll() is None:
            process.kill()
        process.wait()
        process.stdout.close()
        process.stdin.close()


def exchange(source, sink, action, stage_bundle, approval, leaf, key, recheck, plan):
    hello = wire.receive(source)
    require(set(hello) == {"session"} and HEX.fullmatch(hello["session"]), "invalid greeting")
    session = hello["session"]
    stage = stage_bundle["proposal"]
    wire.send(sink, wire.signed(key, "command", dict(session=session, action=action,
                                                    stage=stage_bundle, bundle=approval)))
    reply = wire.receive(source)
    if "floor" in reply["body"]:
        query = wire.checked(leaf.public_key(), "query", reply)
        operation = {"prepare":"stop","install":"start","resume":"start",
                     "cancel":"restore","rollback":"restore"}[action]
        target = plan["host"]["container"] if operation == "start" else stage["closure"]["previous"]
        expected = wire.challenge_scope(stage, operation, target, digest(canonical(stage if action == "cancel" else plan or stage)), session)
        now = recheck()
        wire.send(sink, wire.issue(query, expected, key, now))
        reply = wire.receive(source)
    body = wire.checked(leaf.public_key(), "result", reply)
    require(body == dict(session=session, action=action, operation=stage["operation"], result=body["result"]),
            "unrelated device reply")
    return body["result"]


@contextmanager
def fleet(site, stage, action):
    """One pending node per bootstrap, even between two offline approvals."""
    name = digest(canonical([site["tenant"], site["epoch"]]))
    home = secure(TRUST) / ("contribution-" + name)
    home.mkdir(mode=0o700, exist_ok=True)
    with host.exclusive(home):
        pending = home / "pending.json"
        data = canonical(dict(node=site["node"], operation=stage["operation"]))
        if action == "prepare":
            def claim():
                require(stage["scope"] == wire.scope(site), "wrong pending scope")
                record(home / "owner.json", canonical(dict(owner=site["owner"], retirement=stage["closure"]["retirement"])))
                record(pending, data)
        else:
            require((action in ("check", "status", "activate") and not os.path.lexists(pending))
                    or history.regular(pending) == data, "another node is pending")
        def finish():
            if os.path.lexists(pending):
                require(history.regular(pending) == data, "different pending enrollment")
                pending.unlink()
                fd = os.open(home, os.O_DIRECTORY | os.O_RDONLY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
        yield (claim if action == "prepare" else finish)


def execute_control(conn, args):
    from psycopg.rows import dict_row
    site = history.decode(history.regular(args.site))
    require(set(site) == set(wire.FIELDS) | {"controlKey","transport"} and NODE.fullmatch(site["node"])
            and host.ID.fullmatch(site["contribution"]) and site["owner"], "bad control scope")
    root = secure(args.root)
    require(str(root) not in (site["workerRoot"],site["previousRoot"]), "separate control custody required")
    action = args.action
    if action in ("authorize","prepare"):
        require(str(args.previous_root) == site["previousRoot"] and args.contribution == site["contribution"]
                and args.retirement and not os.path.lexists(args.retirement.with_name(args.retirement.name+".next")),
                "wrong preparation")
        raw = history.regular(args.retirement)
    else:
        raw = history.regular(root/"retirement.json")
    material = credentials(site, raw)
    leaf, key = material[-2:]
    with host.exclusive(root):
        if action == "authorize":
            with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
                stage, _, _ = current(cur, site, material, str(uuid4()))
                record(root/"retirement.json", raw)
                record(root/"stage.json", canonical(stage))
            return dict(stage="authorization-required", sha256=digest(canonical(stage)))
        stage_bundle = bundle(root, True)
        stage = wire.votes(stage_bundle)
        plan = proposal(root/"proposal.json") if (root/"proposal.json").exists() else None
        if plan:
            wire.check_plan(plan, stage)
        if action not in ("prepare","cancel","status") or getattr(args,"confirm",None):
            require(plan and args.confirm == digest(canonical(plan)), "invalid confirmation")
        require(action != "prepare" or not plan, "already prepared")
        approval = bundle(root) if action in ("install","resume","rollback") else None
        if approval:
            require(wire.votes(approval) == plan, "different signatures")

        def transact(verb):
            checking = verb == "check"
            with conn.cursor(row_factory=dict_row) as cur:
                def check(*, recovery=verb in ("cancel", "rollback", "status")):
                    actual, proof, status = current(cur, site, material, stage["operation"], checking=checking,
                                                    restoring=stage if recovery else None)
                    require(actual == stage, "stale enrollment")
                    return proof, status

                # No DB locks during SSH setup or the initial device inspection.
                with conn.transaction():
                    proof, status = check()
                    if verb == "prepare":
                        claim_or_finish()
                from contextlib import ExitStack
                with ExitStack() as custody:
                    def recheck():
                        custody.enter_context(conn.transaction())
                        check()
                        return int(cur.execute("SELECT extract(epoch FROM clock_timestamp()) AS t").fetchone()["t"])

                    with connect(site) as (source, sink):
                        result = exchange(source, sink, verb, stage_bundle, approval, leaf, key, recheck, plan)
                with conn.transaction():
                    return reconcile(cur, result, check, proof, status, verb, checking)

        def reconcile(cur, result, check, proof, status, verb, checking):
            proof, status = check(recovery=verb in ("cancel", "rollback") or
                  (verb == "status" and result["stage"] != "awaiting-sample"))
            if result["stage"] in ("not-prepared", "interrupted"):
                require(verb == "status" and not plan, "invalid interruption")
                return dict(stage=result["stage"]), proof, status
            if result["stage"] in ("prepared","incomplete","restart-required","cancel-pending","rollback-pending"):
                require(verb in ("prepare","status"), "unexpected stage")
                wire.check_plan(result["proposal"],stage)
                record(root/"proposal.json",canonical(result["proposal"]))
                return dict(stage=result["stage"],sha256=digest(canonical(result["proposal"]))), proof, status
            if result["stage"] == "awaiting-sample":
                require(verb in ("install","status","resume","check") and plan
                        and wire.checked(leaf.public_key(),"installed",result["receipt"]) == wire.receipt(plan),
                        "missing signed completion")
                receipt = bundle(root)
                require(wire.votes(receipt) == plan, "different proposal")
                receipt.update(device=result["receipt"], stage=stage_bundle,
                               certificate=leaf.public_bytes(Encoding.PEM).decode("ascii"))
                old = plan["previousHost"]
                prior = proof.version, proof.certificate_sha256, plan["history"]["attestation"]
                require(history.resolve(cur, old["tenant"], old["node"], old["epoch"], prior,
                                        old["container"], publish=None if checking else receipt)
                        == plan["host"]["container"], "uncommitted replacement")
                record(root/"installed.json",canonical(receipt))
            else:
                require(verb in ("status", "rollback" if result["stage"] == "rolled-back" else "cancel")
                        and result["stage"] in ("cancelled", "rolled-back"),
                        "unexpected completion")
            return dict(stage=result["stage"]), proof, status

        if action in ("prepare", "install", "resume", "activate"):
            # Refuse before creating even a local pending-enrollment directory.
            # registration() checks again in the transaction covering each write.
            with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
                host.require_independent(cur, site["tenant"])
        with fleet(site, stage, action) as claim_or_finish:
            if action not in ("check","activate"):
                result = transact(action)[0]
                if result["stage"] in ("cancelled", "rolled-back"):
                    claim_or_finish()
                return result
            _, proof, _ = transact("check")
            host.sample(proof, plan, args)
            _, _, status = transact("check")
            if action == "activate" and status == "pending":
                host.activate_pending(conn, plan, args)
                _, _, status = transact("check")
                require(status == "active", "activation unconfirmed")
            if status == "active":
                claim_or_finish()
            return dict(stage="active" if status == "active" else "sample-confirmed-pending")
