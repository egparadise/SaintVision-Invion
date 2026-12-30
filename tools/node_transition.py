"""Operator-only, explicitly authorized successor to same-CA leaf recovery.

Install the ledger and registration guard separately. The trust directory, state
and input bundle must be protected from other writers throughout execution.
"""
import argparse
from contextlib import contextmanager
from functools import partial
import tempfile
import base64
import hashlib
import json
import os
from pathlib import Path
import stat
import secrets
from types import SimpleNamespace
from urllib.parse import urlsplit

import psycopg
from psycopg.types.json import Jsonb
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import ExtendedKeyUsageOID

import importlib.util
from contextvars import ContextVar
import sys

# Isolate the adapter's lock provider from other pilot callers in this interpreter.
pilot_spec = importlib.util.spec_from_file_location("_transition_lan_pilot", Path(__file__).with_name("lan_pilot.py"))
pilot = importlib.util.module_from_spec(pilot_spec)
sys.modules[pilot_spec.name] = pilot
pilot_spec.loader.exec_module(pilot)
original_lock = pilot.exclusive_file
bound_lock = ContextVar("transition_lock_provider", default=original_lock)
pilot.exclusive_file = lambda path: bound_lock.get()(path)


@contextmanager
def installed_lock(operation_id):
    token = bound_lock.set(partial(transition_lock, operation_id=operation_id))
    try:
        yield
    finally:
        bound_lock.reset(token)


def register_offline_pilot_node(conn, state):
    conn.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch) "
                 "VALUES(%s,%s,'offline',%s) ON CONFLICT DO NOTHING",
                 (state["tenantId"],state["nodeId"],state["epoch"]))

from node_transition_approval import TRUST, digest, read_approval, require, secure
from node_transition_ledger import operation, reserve
from node_transition_succession import checkpoint, transfer
from inv.node_channels import ChannelProof
from node_transition_material import check_material, installed_issuer, _leaf
from datetime import datetime, timezone


@contextmanager
def transition_lock(target, *, operation_id):
    """Coexist with the product O_EXCL lock and recover only our exact abandoned lock."""
    import fcntl
    marker=("node-transition/v1 "+operation_id+"\n").encode("ascii")
    descriptor,name=tempfile.mkstemp(dir=target.parent,prefix=".transition-lock-")
    try:
        with os.fdopen(descriptor,"wb") as pending:
            pending.write(marker)
            pending.flush()
            os.fsync(pending.fileno())
        try:
            os.link(name,target)
        except FileExistsError:
            pass
        with target.open("rb") as locked:
            fcntl.flock(locked,fcntl.LOCK_EX|fcntl.LOCK_NB)
            require(not target.is_symlink() and os.path.samestat(os.fstat(locked.fileno()),target.stat())
                    and locked.read(len(marker)+1)==marker,"another writer owns the state lock")
            try:
                yield
            finally:
                target.unlink()
    finally:
        os.unlink(name)


def inventory(state_dir, state):
    files = {"ca":state_dir/"ca.pem","cp":state_dir/"control-cert.pem",
             "journal":pilot._batch_journal_path(state_dir)}
    for node in pilot.active_configured_nodes(state):
        identity = node["nodeId"]
        files[identity+"-leaf"] = pilot.node_certificate_path(state_dir,state,node)
        files[identity+"-policy"] = pilot.node_policy_path(state_dir,state,node)
    return files


def snapshot(files):
    return {key:base64.b64encode(path.read_bytes()).decode() if path.exists() else None
            for key,path in files.items()}


def verify_baseline(conn, doc, state, files, bundles):
    now = datetime.now(timezone.utc)
    require(state.get("caMode")=="external-intermediate" and state["caBundleSHA256"]==doc["oldChain"],
            "CA state differs")
    require(pilot.fingerprint(x509.load_pem_x509_certificate(files["cp"].read_bytes()))==doc["oldControl"],
            "control preimage differs")
    require({n["nodeId"] for n in pilot.active_configured_nodes(state)}==set(bundles), "active nodes differ")
    for row in doc["nodes"].values():
        identity = row["id"]
        node = pilot.node_by_id(state,identity)
        _, proposal, _ = bundles[identity]
        require(proposal["nodeIP"]==node["nodeIP"],"node origin differs")
        current = pilot._channel_row(conn,state,node,lock=True)
        require((current[0],current[1],current[3],current[4]) ==
                (row["version"],row["before"],True,f'https://{node["nodeIP"]}:{node["nodePort"]}')
                and current[2] <= now, "live channel differs")
        cert = x509.load_pem_x509_certificate(files[identity+"-leaf"].read_bytes())
        next_cert=x509.load_pem_x509_certificate(bundles[identity][2]["node-cert.pem"])
        require(cert.public_key().public_bytes_raw()==next_cert.public_key().public_bytes_raw(),
                "node key continuity differs")
        policy = json.loads(files[identity+"-policy"].read_bytes())
        require(pilot.fingerprint(cert)==row["before"] and policy["version"]==row["floor"]
                and (policy["tenantId"],policy["nodeId"],policy["recoveryEpoch"]) ==
                    (doc["tenant"],identity,doc["epoch"]), "local preimage differs")


def check_idle_nodes(conn, doc):
    """At admission, check the three targets in the product scheduler's node-lock order."""
    identities = {item["id"]: item for item in doc["nodes"].values()}
    nodes = sorted(identities)
    for node in nodes:
        row = conn.execute(
            "SELECT n.recovery_epoch::text,n.status,c.certificate_not_after <= clock_timestamp(),"
            "c.certificate_sha256,c.version FROM inv.nodes n JOIN inv.node_channels c USING(tenant_id,node_id) "
            "WHERE n.tenant_id=%s AND n.node_id=%s AND c.recovery_epoch=n.recovery_epoch FOR UPDATE OF n,c",
            (doc["tenant"],node)).fetchone()
        prior = identities[node]
        require(row and row == (doc["epoch"], "offline", True, prior["before"], prior["nextVersion"]-1),
                "initial node is not offline with its approved expired channel")
    from node_work_preflight import check_pending_work
    check_pending_work(conn, doc["tenant"], nodes)



def enroll_reserved(conn, args, doc, issuer, state):
    row = doc["enrollments"][args.slot]
    require(row["csr"] is not None and row["leaf"] is not None, "enrollment awaits a signed credential binding")
    csr = args.csr.read_bytes()
    require(digest(csr)==row["csr"],"unapproved enrollment CSR")
    key = pilot.csr_public_key(csr,row["id"])
    spki = key.public_bytes(serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo)
    require(conn.execute("SELECT 1 FROM sv_transition.membership_cancellations c "
                             "JOIN sv_transition.membership_additions a USING(grant_id) WHERE a.tenant=%s "
                             "AND (a.added_node=%s OR a.leaf_digest=%s OR c.csr_spki=%s) LIMIT 1",
                             (doc["tenant"],row["id"],row["leaf"],digest(spki))).fetchone() is None,
            "cancelled identity, certificate or public key cannot enroll")
    endpoint = urlsplit(row["endpoint"])
    cert = _leaf(args.leaf.read_bytes(),intermediate=issuer,
                 uri=pilot.node_uri(pilot.NodePrincipal(doc["tenant"],row["id"]),doc["epoch"]),
                 usage=ExtendedKeyUsageOID.SERVER_AUTH,address=endpoint.hostname,now=datetime.now(timezone.utc))
    require(pilot.fingerprint(cert)==row["leaf"] and key.public_bytes_raw()==cert.public_key().public_bytes_raw(),
            "initial leaf or key differs")
    require((cert.not_valid_after_utc-cert.not_valid_before_utc).total_seconds()<=72*3600
            and cert.not_valid_after_utc<=issuer.not_valid_after_utc, "initial leaf exceeds authority")
    conn.execute("SELECT set_config('sv.transition_operation',%s,true)",(doc["operation"],))
    existing = conn.execute("SELECT version,certificate_sha256,recovery_epoch,enabled,endpoint FROM inv.node_channels "
                            "WHERE tenant_id=%s AND node_id=%s FOR UPDATE",(doc["tenant"],row["id"])).fetchone()
    if existing:
        require((existing[0],existing[1],str(existing[2]),existing[3],existing[4]) ==
                (1,row["leaf"],doc["epoch"],True,row["endpoint"]),"initial channel already differs")
    else:
        register_offline_pilot_node(conn,{"tenantId":doc["tenant"],"epoch":doc["epoch"],"nodeId":row["id"]})
        pilot.provision_channel(conn,pilot.NodePrincipal(doc["tenant"],row["id"]),epoch=doc["epoch"],
                                endpoint=row["endpoint"],certificate_der=cert.public_bytes(serialization.Encoding.DER),
                                expected_version=0)
    data = cert.public_bytes(serialization.Encoding.PEM) + issuer.public_bytes(serialization.Encoding.PEM)
    return data


def enroll_claimed(conn, args, doc, issuer, state):
    """Coordinate this enrollment with its separate signed change of normal membership."""
    from node_membership_approval import advance, verify
    raw = secure(args.membership).read_bytes()
    grant = verify(raw, secure(args.membership_signature).read_bytes(), TRUST)
    approved = doc["enrollments"][args.slot]
    require((grant["tenant"],grant["epoch"],grant["added"],grant["certificate"]) ==
            (doc["tenant"],doc["epoch"],approved["id"],approved["leaf"]), "enrollment membership binding differs")
    row = conn.execute("SELECT grant_digest,phase FROM sv_transition.membership_additions WHERE grant_id=%s "
                       "FOR UPDATE",(grant["id"],)).fetchone()
    require(row and row[0]==digest(raw) and row[1] in ("claimed","enrolled"),
            "matching claimed membership receipt required")
    conn.execute("LOCK TABLE inv.nodes IN SHARE ROW EXCLUSIVE MODE")
    from node_preserved_registration import check_inventory, effective_members
    registered = [r[0] for r in conn.execute("SELECT node_id FROM inv.nodes WHERE tenant_id=%s",(doc["tenant"],))]
    preserved = check_inventory(conn, doc["tenant"], doc["epoch"])
    require(set(grant["after"]).isdisjoint(preserved), "preserved identity cannot enter the fleet")
    actual = effective_members(registered, preserved)
    require(actual == grant["before" if row[1]=="claimed" else "after"], "membership differs before enrollment")
    leaf = enroll_reserved(conn, args, doc, issuer, state)
    if row[1] == "claimed":
        advance(conn,grant,"claimed","enrolled")
    return leaf


def publish_reserved(args,doc,data):
    row=doc["enrollments"][args.slot]
    endpoint=urlsplit(row["endpoint"])
    with transition_lock(args.state/"leaf-rotation.lock",operation_id=doc["operation"]):
        state=pilot.load(args.state)
        matching=[n for n in state["nodes"] if n["nodeId"]==row["id"]]
        if matching:
            node=matching[0]
            require((node["nodeIP"],node["nodePort"])==(endpoint.hostname,endpoint.port)
                    and not node.get("disabled") and not node.get("credentialRevoked"),"reserved node state differs")
        else:
            node=dict(nodeId=row["id"],nodeIP=endpoint.hostname,nodePort=endpoint.port,provisioned=True)
            state["nodes"].append(node)
        pilot.normalized_state(state)
        for target in (pilot.node_certificate_path(args.state,state,node),args.output):
            if target.exists():
                require(target.read_bytes()==data,"initial delivery differs")
            else:
                pilot.atomic_write(target,data)
        leaf=x509.load_pem_x509_certificate(data)
        control=x509.load_pem_x509_certificate((args.state/"control-cert.pem").read_bytes())
        expiry=min(leaf.not_valid_after_utc,control.not_valid_after_utc)
        require(expiry>datetime.now(timezone.utc),"initial peer policy would already be expired")
        policy=pilot._canonical_json(dict(tenantId=doc["tenant"],nodeId=row["id"],recoveryEpoch=doc["epoch"],
                                         version=1,expiresAt=pilot._utc_z(expiry),
                                         clientFingerprints=[pilot.fingerprint(control)]))
        for target in (pilot.node_policy_path(args.state,state,node), args.output.with_name(args.output.name+".policy.json")):
            if target.exists():
                require(target.read_bytes()==policy,"initial peer policy delivery differs")
            else:
                pilot.atomic_write(target,policy)
        pilot.save(args.state,state)


def verify_peer(client, doc, node_id, version, endpoint, pin):
    channel = ChannelProof(doc["tenant"],node_id,doc["epoch"],version,endpoint,pin)
    nonce = secrets.token_hex(32)
    reply = client.probe(channel,{"nonce":nonce})
    require((reply["tenantId"],reply["nodeId"],reply["recoveryEpoch"],reply["nonce"])==
            (doc["tenant"],node_id,doc["epoch"],nonce),"live TLS peer differs")


def verify_switched_approval(conn, doc, state, state_dir, files, old_ca, operator_pin, login_ca):
    """Authorize only onboarding against committed, signed, currently serving state."""
    bound = doc["succession"]["checkpoint"]
    now = datetime.now(timezone.utc)
    require(bound["phase"] == "switched" and doc["batch"] == bound["batch"]
            and state["caBundleSHA256"] == bound["stateChain"] == doc["newChain"]
            and digest(old_ca) == doc["oldChain"], "committed trust differs")
    issuer = installed_issuer(doc,files["ca"].read_bytes(),old_ca,(state_dir/"signer.pub").read_bytes(),
                              operator_pin,login_ca,now)
    control = files["cp"].read_bytes()
    require(digest(control)==bound["publicFiles"]["cp"],"signed current control certificate differs")
    principal=f'spiffe://saintvision.ai/tenant/{doc["tenant"]}/control-plane/epoch/{doc["epoch"]}'
    cert = _leaf(control,intermediate=issuer,uri=principal,usage=ExtendedKeyUsageOID.CLIENT_AUTH,now=now)
    require((cert.not_valid_after_utc-cert.not_valid_before_utc).total_seconds()<=518400
            and cert.not_valid_after_utc<=issuer.not_valid_after_utc,"current control validity")
    client=pilot.NodeTLSClient(**pilot.tls(state_dir))
    for role,slot in (doc["nodes"] | doc["enrollments"]).items():
        channel=bound["devices"][role]["channel"]
        if channel is None:
            require(role in doc["enrollments"],"missing committed channel")
            continue
        version,pin,endpoint,enabled,epoch=channel
        require(enabled and epoch==doc["epoch"] and version>=slot["nextVersion"],"invalid committed channel")
        actual=conn.execute("SELECT version,certificate_sha256,endpoint,enabled,recovery_epoch::text "
                            "FROM inv.node_channels WHERE tenant_id=%s AND node_id=%s FOR SHARE",
                            (doc["tenant"],slot["id"])).fetchone()
        require(actual and list(actual)==channel,"signed current channel differs")
        verify_peer(client,doc,slot["id"],version,endpoint,pin)
    return issuer


def execute(args):
    secure(TRUST/"operator.pub")
    pin = secure(TRUST/"operator.spki-sha256").read_text("ascii").strip()
    login_ca = secure(TRUST/"login-ca.pem").read_bytes()
    raw = secure(args.approval).read_bytes()
    if args.action == "checkpoint":
        # No operation authority is derived from this unsigned, read-only preview.
        proposal = json.loads(raw)
        state = pilot.load(args.state)
        with psycopg.connect(state["adminDSN"]) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            conn.execute("SELECT set_config('inv.tenant_id',%s,true)",(proposal["tenant"],))
            print(json.dumps(checkpoint(conn,proposal,args.predecessor,state,inventory(args.state,state),
                                        TRUST/"device-views"),sort_keys=True))
        return
    signature = secure(args.signature).read_bytes()
    doc = read_approval(raw,signature,trust=TRUST)
    from node_workspace_profile_digest import check_installed

    baseline = check_installed(TRUST, doc["tenant"], doc["epoch"], protect=secure)

    def verify_profile():
        current = check_installed(TRUST, doc["tenant"], doc["epoch"], protect=secure)
        require(current == baseline, "CP workspace profile changed during command; stop transition")
        return current

    try:
        return _execute_authorized(args, doc, raw, signature, pin, login_ca, verify_profile)
    finally:
        verify_profile()


def _execute_authorized(args, doc, raw, signature, pin, login_ca, verify_profile):
    for role, expected in doc["executables"].items():
        executable = secure(TRUST/"executables"/role)
        with executable.open("rb") as image:
            code = hashlib.sha256()
            for chunk in iter(lambda:image.read(1<<20),b""):
                code.update(chunk)
        require(code.hexdigest()==expected,"installed executable differs")
    state = pilot.load(args.state)
    require((state["tenantId"],state["epoch"])==(doc["tenant"],doc["epoch"]), "scope differs")
    bundle = args.bundle.resolve()
    for item in [bundle,*bundle.rglob("*")]:
        secure(item)
    batch_raw,batch,bundles = pilot._batch_material(bundle)
    require(digest(batch_raw)==doc["batch"],"supplied batch differs from signed digest")
    files = inventory(args.state,state)
    with psycopg.connect(state["adminDSN"],autocommit=True) as conn:
        from node_writer_window import approved_kill, check_window, load_window
        from node_work_preflight import before_regular_batch
        cohort = sorted(row["id"] for role in ("nodes", "enrollments") for row in doc[role].values())

        conn.execute("SELECT set_config('inv.tenant_id',%s,false)",(doc["tenant"],))
        admission = approved_kill(conn, doc["tenant"], doc["epoch"])

        def check_before_write():
            require(approved_kill(conn, doc["tenant"], doc["epoch"]) == admission,
                    "maintenance kill changed during command")
            check_window(conn, load_window(TRUST, doc["tenant"], doc["epoch"]))
            before_regular_batch(state, cohort, pending_enrollments=[row["id"] for row in doc["enrollments"].values()])
            return verify_profile()
        check_before_write()
        conn.execute("SET lock_timeout = '5s'")
        # Keep the scope fenced across the enrollment DB commit and file delivery.
        # PostgreSQL releases this session lock on connection loss, including a crash.
        scope = doc["tenant"] + "/" + doc["epoch"]
        require(conn.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",(scope,)).fetchone()[0],
                "another transition writer is active")
        state = pilot.load(args.state)
        require((state["tenantId"],state["epoch"])==(doc["tenant"],doc["epoch"]), "scope differs")
        files = inventory(args.state,state)
        check_before_write()
        if args.action == "supersede":
            require("succession" in doc, "new signed succession required")
            previous_id = doc["succession"]["operation"]
            with conn.transaction():
                conn.execute("SELECT set_config('inv.tenant_id',%s,true)",(doc["tenant"],))
                with transition_lock(args.state/"leaf-rotation.lock",operation_id=previous_id):
                    state = pilot.load(args.state)
                    if doc["succession"]["checkpoint"].get("phase") == "admitted":
                        from node_transition_succession import transfer_admission
                        check_material(doc,batch_raw,batch,bundles,files["ca"].read_bytes(),
                                       (args.state/"signer.pub").read_bytes(),pin,login_ca)
                        verify_baseline(conn,doc,state,files,bundles)
                        check_idle_nodes(conn,doc)
                        transfer_admission(conn,doc,raw,signature,state,files,TRUST/"device-views")
                        read_approval(raw,signature,trust=TRUST)
                        check_before_write()
                        return
                    transfer(conn,doc,raw,state,inventory(args.state,state),TRUST/"device-views")
                    from node_transition_ledger import bind_renewal_layouts
                    bind_renewal_layouts(conn,doc,raw)
                    previous = conn.execute("SELECT public_files FROM sv_transition.preimages WHERE operation=%s",
                                            (doc["operation"],)).fetchone()[0]
                    require(previous.get("maintenanceKill")==admission,"maintenance kill changed since preparation")
                    require(previous.get("workspaceProfile") == verify_profile(), "CP profile differs from original transition")
                    if doc["succession"]["checkpoint"]["phase"]=="switched":
                        verify_switched_approval(conn,doc,state,args.state,files,base64.b64decode(previous["ca"]),pin,login_ca)
                    else:
                        check_material(doc,batch_raw,batch,bundles,base64.b64decode(previous["ca"]),
                                   (args.state/"signer.pub").read_bytes(),pin,login_ca)
                    read_approval(raw,signature,trust=TRUST)
                    check_before_write()
            return
        def verify_admission():
            from node_transition_succession import admission_checkpoint
            conn.execute("LOCK TABLE sv_transition.operations, sv_transition.reservations IN SHARE ROW EXCLUSIVE MODE")
            conn.execute("LOCK TABLE inv.nodes, inv.node_channels IN SHARE ROW EXCLUSIVE MODE")
            bound = doc["succession"]
            require(admission_checkpoint(conn,doc,bound["operation"],state,files,TRUST/"device-views",
                                         successor=doc["operation"]) == bound, "signed first-record checkpoint differs")
            read_approval(raw,signature,trust=TRUST)

        with operation(conn,doc,raw,resume=args.action!="begin",verify_admission=verify_admission) as phase:
            conn.execute("SELECT set_config('inv.tenant_id',%s,true)",(doc["tenant"],))
            require(conn.execute("SELECT count(*) FROM pg_trigger WHERE tgrelid='inv.nodes'::regclass "
                                 "AND tgname='transition_guard_registration' AND tgenabled IN ('O','A')").fetchone()[0]==1,
                    "reservation guard unavailable")
            if args.action=="begin":
                previous = snapshot(files)
                previous["workspaceProfile"] = check_before_write()
                previous["maintenanceKill"] = admission
            else:
                previous = conn.execute("SELECT public_files FROM sv_transition.preimages WHERE operation=%s",
                                        (doc["operation"],)).fetchone()[0]
            require(previous.get("maintenanceKill")==admission,"maintenance kill changed since preparation")
            require(previous.get("workspaceProfile") == verify_profile(), "CP profile differs from original transition")
            late = phase=="switched" and doc.get("succession",{}).get("checkpoint",{}).get("phase")=="switched"
            if late and args.action in ("enroll","complete"):
                issuer = verify_switched_approval(conn,doc,state,args.state,files,base64.b64decode(previous["ca"]),pin,login_ca)
            else:
                issuer = check_material(doc,batch_raw,batch,bundles,base64.b64decode(previous["ca"]),
                                    (args.state/"signer.pub").read_bytes(),pin,login_ca)
            if args.action=="begin":
                verify_baseline(conn,doc,state,files,bundles)
                check_idle_nodes(conn,doc)
                check_before_write()
                from node_transition_ledger import bind_renewal_layouts
                bind_renewal_layouts(conn,doc,raw)
                reserve(conn,doc)
                conn.execute("INSERT INTO sv_transition.preimages VALUES(%s,%s)",(doc["operation"],Jsonb(previous)))
                return
            if args.action in ("stage","commit"):
                for identity,(_,_,material) in bundles.items():
                    for suffix,name in (("-policy","peer-policy-final.json"),("-leaf","node-cert.pem")):
                        current=files[identity+suffix].read_bytes()
                        old=base64.b64decode(previous[identity+suffix])
                        require(current==old or (args.action=="commit" and current==material[name]),
                                "local credential changed after preparation")
            shared = dict(state=args.state,bundle=bundle)
            if args.action=="adopt-batch":
                bound = doc["succession"]["checkpoint"]
                require(doc["batch"]!=bound["batch"],"replacement batch required")
                with transition_lock(args.state/"leaf-rotation.lock",operation_id=doc["operation"]):
                    journal = pilot._load_batch_journal(args.state)
                    if journal and journal["batchDigest"]==doc["batch"]:
                        pilot._assert_batch_journal(journal,manifest_raw=batch_raw,manifest=batch,bundle=bundle)
                    from node_transition_succession import file_pin
                    require((journal and journal["batchDigest"]==doc["batch"]) or file_pin(files["journal"])==bound["publicFiles"]["journal"],
                            "prior batch journal changed")
                    staged=[]
                    for role,row in doc["nodes"].items():
                        nid=row["id"]
                        node=pilot.node_by_id(state,nid)
                        current=pilot._channel_row(conn,state,node,lock=True)
                        require([current[0],current[1],current[4],current[3],doc["epoch"]]
                                ==bound["devices"][role]["channel"],"channel changed since succession")
                        if (current[0],current[1])==(row["nextVersion"],row["after"]):
                            source=bundle/"nodes"/nid
                            client=pilot.NodeTLSClient(ca_file=source/"ca.pem",certificate_file=source/"control-cert.pem",
                                                       key_file=args.state/"control-key.pem",timeout=5)
                            verify_peer(client,doc,nid,current[0],current[4],current[1])
                            staged.append(nid)
                        else:
                            require((current[0],current[1])==(row["version"],row["before"]),"unexpected channel")
                    status="staged" if len(staged)==3 else "staging" if staged else "prepared"
                    if phase=="switched":
                        require(len(staged)==3,"switched channels differ")
                        status="switched"
                    check_before_write()
                    pilot._write_batch_journal(args.state,manifest_raw=batch_raw,manifest=batch,bundle=bundle,
                                               phase=status,staged=staged)
                if status=="staged":
                    check_before_write()
                    conn.execute("UPDATE sv_transition.operations SET phase='staged' WHERE operation=%s",(doc["operation"],))
                return
            if args.action=="prepare":
                require(phase=="prepared","preparation phase closed")
                with transition_lock(args.state/"leaf-rotation.lock",operation_id=doc["operation"]):
                    journal = pilot._load_batch_journal(args.state)
                    if journal and journal["batchDigest"]==doc["batch"]:
                        pilot._assert_batch_journal(journal,manifest_raw=batch_raw,manifest=batch,bundle=bundle)
                        return
                    require(dict(snapshot(files), workspaceProfile=verify_profile(), maintenanceKill=admission) == previous,
                            "old files or workspace profile shifted since claim")
                    verify_baseline(conn,doc,state,files,bundles)
                    check_before_write()
                    pilot._write_batch_journal(args.state,manifest_raw=batch_raw,manifest=batch,bundle=bundle,
                                               phase="prepared",staged=[])
                return
            if args.action=="stage":
                require(phase in ("prepared","staged") and args.node_receipt, "stage requires a node receipt")
                envelope=json.loads(args.node_receipt.read_bytes())
                receipt=pilot._canonical_json(envelope["receipt"])
                node_id=envelope["receipt"]["nodeId"]
                role=next(k for k,v in doc["nodes"].items() if v["id"]==node_id)
                expected_binding=dict(purpose=doc["purpose"]+"/installation",operation=doc["operation"],
                                      approval=digest(raw),executable=doc["executables"][role],receipt=digest(receipt))
                require(envelope["binding"]==expected_binding,"installation proof differs")
                leaf=x509.load_pem_x509_certificate(bundles[node_id][2]["node-cert.pem"])
                leaf.public_key().verify(bytes.fromhex(envelope["signature"]),pilot._canonical_json(expected_binding))
                receipt_path=args.state/"transition-receipts"/doc["operation"]/(digest(receipt)+".json")
                _,proposal,_=bundles[node_id]
                node=pilot.node_by_id(state,node_id)
                source=bundle/"nodes"/node_id
                require(digest(files["ca"].read_bytes())==doc["oldChain"]
                        and pilot.fingerprint(x509.load_pem_x509_certificate(files["cp"].read_bytes()))==doc["oldControl"],
                        "shared control baseline changed during staging")
                candidate=pilot.NodeTLSClient(ca_file=source/"ca.pem",certificate_file=source/"control-cert.pem",
                                              key_file=args.state/"control-key.pem",timeout=5)
                verify_peer(candidate,doc,node_id,proposal["targetChannelVersion"],
                            f'https://{node["nodeIP"]}:{node["nodePort"]}',proposal["nextNodeCertificateSHA256"])
                pilot.atomic_write(receipt_path,receipt)
                with installed_lock(doc["operation"]):
                    check_before_write()
                    pilot.stage_leaf_rotation_batch(SimpleNamespace(**shared,node_receipt=receipt_path))
                if pilot._load_batch_journal(args.state)["phase"]=="staged":
                    phase="staged"
            elif args.action=="commit":
                require(phase in ("staged","switched") and args.output, "all nodes must stage first")
                require(digest(files["ca"].read_bytes()) in (doc["oldChain"],doc["newChain"]), "CA changed")
                with installed_lock(doc["operation"]):
                    check_before_write()
                    pilot.commit_leaf_rotation_batch(SimpleNamespace(**shared,output=args.output))
                pilot.atomic_write(files["ca"],next(iter(bundles.values()))[2]["ca.pem"])
                state["caBundleSHA256"]=doc["newChain"]
                pilot.save(args.state,state)
                phase="switched"
            elif args.action=="enroll":
                require(phase=="switched" and args.slot and args.csr and args.leaf and args.output,
                        "initial enrollment requires switched trust, CSR, leaf and delivery path")
                check_before_write()
                if getattr(args,"membership",None) is not None:
                    require(args.membership_signature, "missing signed membership proof")
                    delivery=enroll_claimed(conn,args,doc,issuer,state)
                else:
                    # A legacy R3-only scope can enroll under its original signed plan.
                    # As soon as the ordinary pilot enters closure, require both authorities,
                    # including after a succession changes the active operation identifier.
                    coordinated = conn.execute(
                        "SELECT EXISTS (SELECT FROM sv_transition.membership_additions WHERE tenant=%s AND epoch=%s) "
                        "OR EXISTS (SELECT FROM sv_transition.transition_closures c "
                        "JOIN sv_transition.operations o USING(operation) WHERE o.scope=%s)",
                        (doc["tenant"], doc["epoch"], scope)).fetchone()
                    require(coordinated == (False,), "signed membership proof required for this cohort")
                    delivery=enroll_reserved(conn,args,doc,issuer,state)
            elif args.action=="complete":
                require(phase=="switched" and digest(files["ca"].read_bytes())==doc["newChain"],"trust switch incomplete")
                expected = {r["id"]:(r["nextVersion"],r["after"]) for r in doc["nodes"].values()}
                expected.update({r["id"]:(1,r["leaf"]) for r in doc["enrollments"].values()})
                if late:
                    for device in doc["succession"]["checkpoint"]["devices"].values():
                        if device["channel"]:
                            expected[device["id"]]=tuple(device["channel"][:2])
                require({n["nodeId"] for n in pilot.active_configured_nodes(state)}==set(expected),"local enrollment publication incomplete")
                client = pilot.NodeTLSClient(**pilot.tls(args.state))
                for node_id,(version,pin) in expected.items():
                    result = conn.execute("SELECT endpoint,version,certificate_sha256,recovery_epoch,enabled "
                                          "FROM inv.node_channels WHERE tenant_id=%s AND node_id=%s FOR SHARE",
                                          (doc["tenant"],node_id)).fetchone()
                    require(result and (result[1],result[2],str(result[3]),result[4])==
                            (version,pin,doc["epoch"],True),"channel postimage differs")
                    verify_peer(client,doc,node_id,version,result[0],pin)
                phase="complete"
            check_before_write()
            conn.execute("UPDATE sv_transition.operations SET phase=%s WHERE operation=%s",(phase,doc["operation"]))
        if args.action=="enroll":
            check_before_write()
            publish_reserved(args,doc,delivery)
            check_before_write()





def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=["checkpoint","supersede","adopt-batch","begin","prepare","stage","commit","enroll","complete"])
    for name in ("state","bundle","approval","signature"):
        parser.add_argument("--"+name,type=Path,required=True)
    for name in ("node-receipt","csr","leaf","output","membership","membership-signature"):
        parser.add_argument("--"+name,type=Path)
    parser.add_argument("--predecessor")
    parser.add_argument("--slot",choices=["node1","node5"])
    execute(parser.parse_args())


if __name__=="__main__":
    main()
