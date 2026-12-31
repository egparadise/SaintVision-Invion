"""Registration of one newly keyed machine in a verified interrupted withdrawal slot."""
if __name__ == "__main__":
    raise SystemExit("Replacing a withdrawn device is not supported in this release. "
                       "Keep the slot vacant and continue operating with the remaining nodes. "
                       "Replacement is planned for the next release. Nothing was changed.")

from datetime import timedelta
import json
from pathlib import Path
from uuid import UUID

import psycopg
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import ExtendedKeyUsageOID
from psycopg.types.json import Jsonb

from lan_pki import fingerprint
from node_departure_receipt import INTERRUPTED_PURPOSE, canonical, read_withdrawals, stamp, verify_custodians
from node_replacement_key import archived_certificates, verify_keys
from node_transition_approval import TRUST, digest, require, secure, unique
from node_withdrawal_membership import replacement
from node_preserved_registration import check_inventory,effective_members

PURPOSE = "saintvision/interrupted-slot-replacement/v1"


def approved(raw, signatures, trust=TRUST):
    grant = json.loads(raw, object_pairs_hook=unique)
    require(len(raw)<=32768 and set(grant)=={"purpose","id","tenant","epoch","requester","expires",
            "slot","added","nonce","certificate","csr","previousArchive","disposition","uncheckedFingerprints"}
            and grant["purpose"]==PURPOSE and type(grant["uncheckedFingerprints"]) is int
            and grant["uncheckedFingerprints"]>=0, "replacement scope differs")
    for field in ("id","tenant","epoch","requester"):
        require(str(UUID(grant[field]))==grant[field],"invalid registration identifier")
    require(UUID(grant["id"]).version==4,"fresh registration identifier required")
    verify_custodians(trust,PURPOSE,raw,grant["requester"],signatures)
    return grant


def validate_slot(conn, pilot, root, state, grant, enrolled):
    tenant, epoch = grant["tenant"], grant["epoch"]
    require((tenant,epoch)==(state["tenantId"],state["epoch"]), "registration scope differs")
    conn.execute("SELECT set_config('inv.tenant_id',%s,true)",(tenant,))
    require(conn.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",
                         (tenant+"/"+epoch,)).fetchone()==(True,), "fleet busy")
    require(conn.execute("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s FOR UPDATE",
                         (tenant,)).fetchone()==(True,), "close assignments before registration")
    journal = pilot._load_batch_journal(root)
    require(journal["phase"]=="finalized", "complete survivor retirement before registration")
    batch_raw, batch, bundles = pilot._batch_material(secure(Path(journal["bundlePath"])))
    archive = pilot._verify_batch_archive(root,state,journal,batch_raw,batch,bundles,conn)
    body = json.loads(archive,object_pairs_hook=unique)
    disposition = body["interruptedWithdrawal"]
    require(digest(archive)==grant["previousArchive"] and canonical(disposition)==canonical(grant["disposition"]),
            "signed predecessor or withdrawal differs")
    row = conn.execute("""SELECT authorization_id::text,removed_slot,receipt FROM sv_transition.membership_withdrawals
        WHERE tenant=%s AND epoch=%s AND original_commit=%s AND removed_node=%s""",
        (tenant,epoch,disposition["originalCommitSha256"],disposition["removedNodeId"])).fetchone()
    require(row and grant["slot"]==row[1] and row[2]["receiptSha256"]==disposition["withdrawalReceiptSha256"],
            "wrong replacement slot")
    survivors = {item["slot"]:item["nodeId"] for item in row[2]["remaining"]}
    require(len(survivors)==4 and sorted(survivors.values())==sorted(disposition["finalized"]),
            "complete survivor registry required")
    registered = {r[0] for r in conn.execute("SELECT node_id FROM inv.nodes WHERE tenant_id=%s FOR SHARE",(tenant,))}
    preserved = check_inventory(conn,tenant,epoch)
    require(grant["added"] not in preserved,"preserved identity cannot be registered")
    registered = set(effective_members(registered,preserved))
    require(registered==set(survivors.values()) | {disposition["removedNodeId"]} |
            ({grant["added"]} if enrolled else set()), "registered roster differs")
    replacement(survivors,grant["slot"],grant["added"],registered - ({grant["added"]} if enrolled else set()))
    return row[0], bundles


def register(args, pilot, raw, signature):
    signatures = json.loads(signature,object_pairs_hook=unique)
    doc = approved(raw,signatures)
    require(args.slot==doc["slot"] and (args.until=="handed-over")==bool(args.floor),
            "replacement enrollment scope required")
    root = secure(args.state)
    with pilot.exclusive_file(root/"leaf-rotation.lock"):
        state = pilot.load(root)
        with psycopg.connect(state["adminDSN"]) as conn:
            conn.execute("SET LOCAL lock_timeout='5s'")
            tenant, epoch, node = doc["tenant"], doc["epoch"],doc["added"]
            old = doc["disposition"]["removedNodeId"]
            conn.execute("SELECT set_config('inv.tenant_id',%s,true)",(tenant,))
            previous = conn.execute("""SELECT approval, signatures, retired_config, policy, registered_at
                FROM sv_transition.replacement_enrollments WHERE grant_id=%s""",(doc["id"],)).fetchone()
            require(bool(previous)==args.resume and (not previous or
                    (bytes(previous[0])==raw and previous[1]==signatures)), "registration replay differs")
            current = state
            if previous and node in {n["nodeId"] for n in state["nodes"]}:
                state = replace_config(pilot,state,node,previous[2])
            withdrawal,bundles = validate_slot(conn,pilot,root,state,doc,bool(previous))
            retired, = [n for n in pilot.configured_nodes(state) if n["nodeId"]==old]
            require((not previous or previous[2]==retired) and retired.get("credentialRevoked") is True,"retired certificate must be revoked")
            csr = secure(args.csr).read_bytes()
            cert_raw = secure(args.leaf).read_bytes()
            proof = secure(args.possession).read_bytes()
            principal = pilot.NodePrincipal(tenant,node)
            now = conn.execute("SELECT sv_transition.withdrawal_now()").fetchone()[0]
            require((previous or now < stamp(doc["expires"]) <= now+timedelta(minutes=15)) and digest(csr)==doc["csr"],"registration expired or CSR differs")
            issuer = x509.load_pem_x509_certificate(secure(root/"ca.pem").read_bytes())
            cert = pilot.worker_rotation._leaf(cert_raw, intermediate=issuer, uri=pilot.node_uri(principal,epoch),
                   usage=ExtendedKeyUsageOID.SERVER_AUTH, address=retired["nodeIP"], now=now)
            require(fingerprint(cert)==doc["certificate"] and cert.not_valid_after_utc<=issuer.not_valid_after_utc
                    and (cert.not_valid_after_utc-cert.not_valid_before_utc).total_seconds()<=72*3600,
                    "replacement leaf differs or exceeds authority")
            history = {row[0] for row in conn.execute(
                "SELECT DISTINCT certificate_sha256 FROM inv.node_channel_audit WHERE tenant_id=%s",(tenant,))}
            if previous:
                require(history.issuperset({doc["certificate"]}) and conn.execute(
                    """SELECT version,enabled,certificate_sha256,recovery_epoch::text FROM inv.node_channels
                       WHERE tenant_id=%s AND node_id=%s FOR UPDATE""",(tenant,node)).fetchone()
                    ==(1,True,doc["certificate"],epoch),"replacement channel changed")
                history.remove(doc["certificate"])
            original = [x509.load_pem_x509_certificate(files["node-cert.pem"]) for _,_,files in bundles.values()]
            missing = verify_keys(node,doc["nonce"],csr,proof,cert,original,history,
                                  archived_certificates(root/"historical-certificates",history))
            require(missing==doc["uncheckedFingerprints"],"historical certificate coverage changed")
            fresh = dict(nodeId=node,nodeIP=retired["nodeIP"],nodePort=retired["nodePort"],provisioned=True)
            updated = replace_config(pilot,state,old,fresh)
            require(current in (state,updated),"private inventory changed during registration")
            control = x509.load_pem_x509_certificate(secure(root/"control-cert.pem").read_bytes())
            policy = bytes(previous[3]) if previous else canonical(dict(
                tenantId=tenant,nodeId=node,recoveryEpoch=epoch,version=1,
                clientFingerprints=[fingerprint(control)],expiresAt=min(now+timedelta(days=6),
                cert.not_valid_after_utc,control.not_valid_after_utc).isoformat()))
            pilot.peer_phase.current_policy(policy,version_number=1,scope=updated | {"nodeId":node},
                                            control_fingerprint=fingerprint(control),now=now)
            if not previous:
                require(args.until=="enrolled", "enroll the replacement first")
                conn.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch) VALUES(%s,%s,'offline',%s)",
                             (tenant,node,epoch))
                endpoint = f'https://{retired["nodeIP"]}:{retired["nodePort"]}'
                channel = pilot.provision_channel(conn,principal,epoch=epoch,endpoint=endpoint,
                            certificate_der=cert.public_bytes(serialization.Encoding.DER),expected_version=0)
                require(channel==1,"replacement channel already registered")
                conn.execute("""INSERT INTO sv_transition.replacement_enrollments
                    (withdrawal_id,grant_id,nonce,node_id,certificate,approval,signatures,unchecked,registered_at,retired_config,policy)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,sv_transition.withdrawal_now(),%s,%s)""",
                    (withdrawal,doc["id"],doc["nonce"],node,doc["certificate"],raw,Jsonb(signatures),missing,Jsonb(retired),policy))
                require(conn.execute("SELECT sv_transition.withdrawal_now()").fetchone()[0] < stamp(doc["expires"]),
                        "expired during registration")
                conn.execute("UPDATE inv.tenant_controls SET version=version+1 WHERE tenant_id=%s",(tenant,))
            else:
                require(not conn.execute("SELECT FROM sv_transition.replacement_readiness WHERE grant_id=%s",
                                         (doc["id"],)).fetchone(),"registration already handed over")
            if args.floor:
                require(current==updated,"finish delivery before handover")
                ready(conn,pilot,root,updated,fresh,doc,previous[4],policy,cert_raw,args.floor,now)
        if not args.floor:
            deliver(pilot,root,current,updated,fresh,doc,cert_raw,policy,args.delivery)
    return dict(grantId=doc["id"],nodeId=node,slot=doc["slot"],certificate=doc["certificate"],
                uncheckedFingerprints=missing,approvalSha256=digest(raw),channelVersion=1,phase=args.until)

def replace_config(pilot, state, removed, fresh):
    nodes = pilot.configured_nodes(state)
    slot, = [i for i,n in enumerate(nodes) if n["nodeId"]==removed]
    nodes[slot] = fresh
    return pilot.normalized_state(dict(state,nodes=nodes,nodeId=nodes[0]["nodeId"]))


def retain(pilot, path, raw):
    secure(path.parent)
    if path.exists() or path.is_symlink():
        require(secure(path).read_bytes()==raw,"replacement material differs")
    else:
        pilot.worker_rotation._atomic(path,raw)


def deliver(pilot,root,current,updated,fresh,doc,cert,policy,delivery):
    """Publish only public material. The private key stays on the replacement device."""
    require(secure(root/"private-state.json") and pilot.load(root)==current,"inventory changed")
    secure(delivery.parent)
    delivery.mkdir(mode=0o700,exist_ok=True)
    secure(delivery)
    files = {"ca.pem":secure(root/"ca.pem").read_bytes(),"node-cert.pem":cert,"peer-policy.json":policy}
    require({p.name for p in delivery.iterdir()}<=set(files),"delivery contains unrelated material")
    for name,data in files.items():
        retain(pilot,delivery/name,data)
    retain(pilot,pilot.node_public_directory(root,fresh)/"node-cert.pem",cert)
    path = pilot.node_policy_path(root,updated,fresh)
    if path==root/"peer-policy.json" and secure(path).read_bytes()!=policy:
        # Only the legacy first slot shares a policy path with its predecessor.
        old = doc["disposition"]["removedNodeId"]
        previous = secure(path).read_bytes()
        require(current["nodeId"]==old and pilot.peer_phase.strict(previous)["nodeId"]==old,
                "unexpected legacy policy identity")
        retain(pilot,pilot.node_state_directory(root,{"nodeId":old})/"peer-policy.json",previous)
        pilot.worker_rotation._atomic(path,policy)
    retain(pilot,path,policy)
    if current!=updated:
        pilot.worker_rotation._atomic(root/"private-state.json",canonical(updated))


def ready(conn,pilot,root,state,node,doc,registered,policy,cert,observation,now):
    require(secure(pilot.node_policy_path(root,state,node)).read_bytes()==policy and
            secure(pilot.node_certificate_path(root,state,node)).read_bytes()==cert,"delivery changed")
    raw = secure(observation).read_bytes()
    floor = json.loads(raw,object_pairs_hook=unique)
    pilot.peer_phase.verify_floor(floor,cert,dict(state,nodeId=node["nodeId"]),nonce=doc["nonce"],now=now)
    require(floor["peerPolicyVersion"]==1 and floor["peerPolicySHA256"]==digest(policy)
            and floor["observedAt"]>=registered.timestamp(),"replacement floor predates enrollment or differs")
    row = conn.execute("""SELECT n.heartbeat_at FROM inv.nodes n
          JOIN inv.node_resource_snapshots s USING(tenant_id,node_id)
          WHERE n.tenant_id=%s AND n.node_id=%s AND n.status='online' AND abs(n.clock_skew_seconds)<=5
            AND n.recovery_epoch=%s AND s.recovery_epoch=n.recovery_epoch AND s.channel_version=1
            AND n.heartbeat_at>%s AND s.received_at>%s
            AND n.heartbeat_at BETWEEN clock_timestamp()-interval '15 seconds' AND clock_timestamp()
            AND s.received_at BETWEEN clock_timestamp()-interval '15 seconds' AND clock_timestamp()
          FOR SHARE OF n,s""",(doc["tenant"],doc["added"],doc["epoch"],registered,registered)).fetchone()
    require(row,"fresh authenticated replacement heartbeat required")
    conn.execute("""INSERT INTO sv_transition.replacement_readiness
        (grant_id,signed_floor,floor_sha,authenticated_at) VALUES (%s,%s,%s,%s)""",
        (doc["id"],raw,digest(raw),row[0]))
    conn.execute("UPDATE inv.tenant_controls SET version=version+1 WHERE tenant_id=%s",(doc["tenant"],))


def _enrollment(conn, state):
    """Return the only replacement of this recovery epoch, or None when no slot was replaced."""
    require(not conn.autocommit, "replacement verification requires the caller's transaction")
    tenant, epoch = state["tenantId"], state["epoch"]
    conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
    rows = conn.execute("""SELECT e.withdrawal_id::text,e.grant_id::text,e.nonce,e.node_id,e.certificate,e.approval,
            e.signatures,e.unchecked,e.retired_config,e.policy,e.registered_at
        FROM sv_transition.replacement_enrollments e
        JOIN sv_transition.membership_withdrawals w ON w.authorization_id=e.withdrawal_id
        WHERE w.tenant=%s AND w.epoch=%s""", (tenant, epoch)).fetchall()
    require(len(rows) <= 1, "one replacement per recovery epoch is supported")
    if not rows:
        return None
    names = ("withdrawal", "grant", "nonce", "node", "certificate", "approval", "signatures", "unchecked",
             "retired", "policy", "registered")
    return dict(zip(names, rows[0], strict=True))


def replacement_archive(conn, state, root):
    """Locate the archive named by the signed registration. The caller still authenticates it."""
    entry = _enrollment(conn, state)
    if entry is None:
        return None
    expected = json.loads(bytes(entry["approval"]), object_pairs_hook=unique)["previousArchive"]
    found = []
    for path in sorted(secure(root/"leaf-rotation-finalized").glob("*.json")):
        with secure(path).open("rb") as stream:
            raw = stream.read(1024*1024+1)
        if len(raw) <= 1024*1024 and digest(raw) == expected:
            found.append((path, raw))
    require(len(found) == 1, "signed predecessor archive missing or ambiguous")
    return found[0]


def verify_registered_replacement(conn, state, *, predecessor_archive, certificate_pem, first_renewal=True, departed=None):
    """Re-verify a handed-over replacement from its signatures and the current ledger. Never writes.

    The caller authenticates the archive's CP signature and finalizations, and compares its current
    roster with ``registeredMembers``. ``certificate_pem`` is the leaf registered for the new device.
    With ``first_renewal`` false the live channel may have advanced. The caller then binds the
    returned version and certificate to its last finalized batch. ``departed`` is the revoked version
    and certificate of the closed departure of the new device itself, when it failed later.
    """
    import peer_policy_phase as peer
    entry = _enrollment(conn, state)
    require(entry is not None, "registered replacement missing")
    tenant, epoch = state["tenantId"], state["epoch"]
    require(conn.execute("SELECT epoch::text FROM inv.control_epoch WHERE singleton FOR SHARE").fetchone()
            == (epoch,), "current epoch required")
    raw = bytes(entry["approval"])
    doc = approved(raw, entry["signatures"])
    require((doc["tenant"], doc["epoch"], doc["id"], doc["nonce"], doc["added"], doc["certificate"],
             doc["uncheckedFingerprints"]) == (tenant, epoch, entry["grant"], entry["nonce"], entry["node"],
             entry["certificate"], entry["unchecked"]), "replacement record differs from its signed approval")
    require(entry["registered"] < stamp(doc["expires"]) <= entry["registered"]+timedelta(minutes=15),
            "replacement was registered outside its approval")

    archive = json.loads(predecessor_archive, object_pairs_hook=unique)
    disposition = doc["disposition"]
    require(digest(predecessor_archive) == doc["previousArchive"]
            and canonical(archive.get("interruptedWithdrawal")) == canonical(disposition),
            "signed predecessor or withdrawal differs")
    # Signatures, observation records and the approved work of every withdrawal are checked again here.
    chain = read_withdrawals(conn, tenant=tenant, epoch=epoch)
    segment = [row for row in chain if row["originalCommitSha256"] == disposition["originalCommitSha256"]]
    require(len(segment) == 1, "exactly one withdrawal must precede this replacement")
    receipt, removed = segment[0], disposition["removedNodeId"]
    require((receipt["receiptSha256"], receipt["approvalSha256"], receipt["removedNodeId"], receipt["removedSlot"])
            == (disposition["withdrawalReceiptSha256"], disposition["withdrawalApprovalSha256"], removed, doc["slot"]),
            "withdrawal receipt differs from the replacement approval")
    survivors = {row["slot"]: row["nodeId"] for row in receipt["remaining"]}
    require(len(survivors) == 4 and sorted(survivors.values()) == sorted(disposition["finalized"]),
            "complete survivor registry required")
    members = replacement(survivors, doc["slot"], doc["added"], {*survivors.values(), removed})

    stop = conn.execute("""SELECT w.approval,c.attempt_id::text,c.grant_sha,c.channel_before,c.channel_after,
            c.channel_certificate FROM sv_transition.membership_withdrawals w
        JOIN sv_transition.overlap_withdrawal_closures c ON c.withdrawal_id=w.authorization_id
        WHERE w.authorization_id=%s AND w.tenant=%s AND w.removed_node=%s""",
        (entry["withdrawal"], tenant, removed)).fetchone()
    require(stop is not None and digest(bytes(stop[0])) == receipt["approvalSha256"],
            "interrupted-attempt withdrawal closure required")
    failure, ended = json.loads(bytes(stop[0]), object_pairs_hook=unique), disposition["termination"]
    before, pin = failure["channelVersion"], failure["certificate"]
    require(failure["purpose"] == INTERRUPTED_PURPOSE and failure["overlapTermination"] == ended
            and stop[1:3] == (ended["attemptId"], ended["grantSha256"]) and stop[3:] == (before, before+1, pin),
            "interrupted withdrawal evidence differs")

    def channel(node):
        return conn.execute("""SELECT n.status,c.enabled,c.version,c.certificate_sha256,
                c.certificate_not_after>clock_timestamp()
            FROM inv.nodes n JOIN inv.node_channels c USING(tenant_id,node_id)
            WHERE n.tenant_id=%s AND n.node_id=%s AND n.recovery_epoch=%s AND c.recovery_epoch=n.recovery_epoch
            FOR SHARE OF n,c""", (tenant, node, epoch)).fetchone()
    old = channel(removed)
    require(old is not None and old[:4] == ("quarantined", False, before+1, pin),
            "withdrawn device isolation or revoked credential differs")
    require(entry["retired"].get("nodeId") == removed and entry["retired"].get("credentialRevoked") is True,
            "retired configuration differs")

    policy = peer.strict(bytes(entry["policy"]))
    require((policy["tenantId"], policy["nodeId"], policy["recoveryEpoch"], policy["version"])
            == (tenant, doc["added"], epoch, 1), "registered peer policy differs")
    ready = conn.execute("""SELECT signed_floor,floor_sha,authenticated_at
        FROM sv_transition.replacement_readiness WHERE grant_id=%s""", (doc["id"],)).fetchone()
    require(ready is not None and digest(bytes(ready[0])) == ready[1] and ready[2] > entry["registered"],
            "replacement handover is incomplete")
    require(fingerprint(x509.load_pem_x509_certificate(certificate_pem)) == doc["certificate"],
            "registered replacement certificate required")
    floor = json.loads(bytes(ready[0]), object_pairs_hook=unique)
    peer.verify_floor(floor, certificate_pem, dict(tenantId=tenant, nodeId=doc["added"], epoch=epoch),
                      nonce=doc["nonce"], fresh=False)
    require(floor["peerPolicyVersion"] == 1 and floor["peerPolicySHA256"] == digest(bytes(entry["policy"]))
            and floor["observedAt"] >= entry["registered"].timestamp(),
            "replacement floor predates enrollment or differs")

    history = conn.execute("""SELECT version,action,certificate_sha256 FROM inv.node_channel_audit
        WHERE tenant_id=%s AND node_id=%s ORDER BY version""", (tenant, doc["added"])).fetchall()
    live = channel(doc["added"])
    actions = ["provision"]*len(history)
    if departed is not None:
        actions[-1:] = ["revoke"]
    require(history and history[0] == (1, "provision", doc["certificate"])
            and all(row[:2] == item for item, row in zip(enumerate(actions, 1), history, strict=True)),
            "replacement channel history differs")
    if departed is None:
        require(live is not None and live[0] != "quarantined" and live[1] is True and live[4] is True
                and live[2:4] == (history[-1][0], history[-1][2]), "replacement channel is not current")
    else:
        # A recorded withdrawal of this device adds one more version without a new audit entry.
        require(live is not None and live[:2] == ("quarantined", False) and not first_renewal
                and (history[-1][0], history[-1][2]) == tuple(departed) and live[3] == departed[1]
                and live[2] in (departed[0], departed[0]+1), "departed replacement differs from its closed departure")
    require(not first_renewal or live[2:4] == (1, doc["certificate"]), "replacement channel changed before renewal")
    return dict(grantId=doc["id"], approvalSha256=digest(raw), slot=doc["slot"], removedNodeId=removed,
                addedNodeId=doc["added"], registeredCertificate=doc["certificate"], certificate=live[3],
                channelVersion=live[2], registeredMembers=members, withdrawalReceiptSha256=receipt["receiptSha256"])
