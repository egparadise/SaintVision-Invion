"""Real-time, disposable five-host interrupted-departure exercise. No clock substitution."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import fleet_child
import sys
import time
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from cryptography.hazmat.primitives import serialization

from fixed_overlap_publication import signed_attempt, voters
from fixed_renewal_interruptions import Scenario, inspect
from five_fleet_regular_cycle import publish_json
from five_fleet_survivor_probe import quarantine, record
from first_release_two_hosts import issuance_hosts, issue_for_node
from node_transition_approval import TRUST, digest
from node_requester_identity import request_message
from node_overlap_attempt import admit
from node_departure_receipt import INTERRUPTED_PURPOSE, canonical
import node_device_withdrawal as departure
from inv.observation import NodeObservation
from inv.tooling import NodePrincipal
from inv.node_transport import NodeTLSClient
from inv.db import Database
from inv.errors import DomainError


def signed(raw,person,keys):
    domain = json.loads(raw)["purpose"].encode()+bytes(1)
    return {"requester":keys[person].sign(request_message(json.loads(raw)["purpose"],raw)).hex(),
            "approvals":{p:k.sign(domain+raw).hex() for p,k in keys.items() if p!=person}}


def withdraw(request, device, origin, versions, grant, person, keys, first, last, heartbeat):
    tenant,epoch = device.tenant,request["epoch"]
    fleet = {s:n["nodeId"] for s,n in request["nodes"].items()}
    node = device.identity
    stop = dict(attemptId=json.loads(grant)["attemptId"],grantSha256=digest(grant),
                stoppedInterval="after-container-stop-without-floor")
    with psycopg.connect(device.dsn) as db:
        db.execute("SELECT set_config('inv.tenant_id',%s,true)",(tenant,))
        version,cert = db.execute("""SELECT version,certificate_sha256 FROM inv.node_channels
            WHERE tenant_id=%s AND node_id=%s AND NOT enabled""",(tenant,node)).fetchone()
        payload = dict(tenant=tenant,epoch=epoch,node=node,certificate=cert,channelVersion=version)
        records = {k:canonical(dict(payload,utc=t.isoformat(),result="no-authenticated-response"))
                   for k,t in (("firstProbe",first),("secondProbe",last))}
        records["onsiteEvidence"] = canonical(dict(payload,utc=last.isoformat(),overlapTermination=stop,
            result="isolated-interrupted-publication",hostBoot="inactive-disabled",physicalOrNetworkIsolationConfirmed=True,
            author=next(p for p in keys if p!=person)))
        receipt = dict(tenant=tenant,epoch=epoch,generation=1,previousReceiptSha256=None,
                       originalCommitSha256=origin,removedNodeId=node,removedSlot="node2",
                       remaining=[dict(slot=s,nodeId=n,channelVersion=versions[n])
                                  for s,n in sorted(fleet.items()) if n!=node])
        doc = dict(purpose=INTERRUPTED_PURPOSE,authorization=str(uuid4()),tenant=tenant,epoch=epoch,
                   requester=person,clockAnchor=departure.clock_anchor(db),receipt=receipt,
                   expires=(last+timedelta(minutes=8)).isoformat(),certificate=cert,channelVersion=version,
                   lastHeartbeat=heartbeat.isoformat(),isolatedAt=first.isoformat(),original=fleet,
                   previouslyRemoved={},overlapTermination=stop,
                   workDigest=digest(canonical(departure.snapshot(db,tenant,node))),
                   **{k:digest(v) for k,v in records.items()})
        raw = canonical(doc)
        return departure.apply(db,raw,signed(raw,person,keys),tenant=tenant,epoch=epoch,
                               original_commit_sha256=origin,original_members=fleet,records=records)


def run(request, cycle, commits):
    assert os.environ.get("GITHUB_ACTIONS")=="true" and os.geteuid()==0
    root = Path(request["workspace"])
    assert root.resolve().is_relative_to("/var/lib") and len(cycle.workers)==5
    s = Scenario(request,"node2",cycle.bundle,cycle.output)
    person,keys = voters()
    for who in keys.keys()-{person}:
        shutil.copytree(TRUST/"overlap-approvers"/who, TRUST/"withdrawal-approvers"/who)
    issuer = serialization.load_pem_private_key((s.home/"offline/approval.key").read_bytes(),
                                                (s.home/"offline/approval.password").read_bytes().strip())
    batch = (cycle.bundle/"batch.json").read_bytes()
    epoch = request["epoch"]
    origin = digest(canonical(dict(purpose="saintvision/committed-fleet/v1",tenant=s.tenant,epoch=epoch,
                    batchSha256=digest(batch),commits=[dict(nodeId=n,receiptSha256=digest((commits/(n+".json")).read_bytes()))
                                                      for n in sorted(cycle.workers)])))
    versions={r["nodeId"]:r["targetChannelVersion"] for r in json.loads(batch)["nodes"]}
    assert len(versions)==5
    old = NodePrincipal(s.tenant,s.identity)
    transport = NodeTLSClient(ca_file=cycle.state/"ca.pem",certificate_file=cycle.state/"control-cert.pem",
                              key_file=root/"control/current/key.pem",timeout=5)
    password=secrets.token_hex(20)
    with psycopg.connect(s.dsn) as db:
        oid = db.execute("SELECT oid FROM pg_database WHERE datname=current_database()").fetchone()[0]
        login = "sv_overlap_operator_"+str(oid)
        db.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(login),sql.Literal(password)))
        db.execute(sql.SQL("CREATE ROLE sv_test_observer LOGIN IN ROLE inv_kernel PASSWORD {}").format(sql.Literal(password)))
    observer=NodeObservation(Database(make_conninfo(s.dsn,user="sv_test_observer",password=password),
                                        recovery_epoch=epoch),transport)
    end=datetime.fromisoformat(json.loads((s.bundle/"rotation.json").read_bytes())["overlapExpiresAt"])
    assert timedelta(0) < end-datetime.now(timezone.utc) < timedelta(seconds=960)
    # The still-installed overlap policy stops accepting traffic at its deadline.
    # Record a genuine heartbeat while the two control certificates are accepted.
    peer=Scenario(request,"node1",cycle.bundle,cycle.output)
    healthy=NodePrincipal(peer.tenant,peer.identity)
    def challenge(device,principal,stage,*,expired=False):
        authority=observer.channels.snapshot(principal,observation_only=True)
        policy=(device.state/"peer-policy.json").read_bytes()
        manifest=json.loads((device.bundle/"rotation.json").read_bytes())
        current=json.loads(policy)
        cp=x509.load_pem_x509_certificate((cycle.state/"control-cert.pem").read_bytes())
        assert cp.fingerprint(hashes.SHA256()).hex() in current["clientFingerprints"]
        assert cp.not_valid_after_utc>datetime.now(timezone.utc)
        assert authority.certificate_sha256==manifest["nextNodeCertificateSHA256"]
        assert inspect(device.name)["State"]["Running"]
        expiry=datetime.fromisoformat(current["expiresAt"])
        assert (expiry<=datetime.now(timezone.utc))==expired
        if stage!="after-final":
            assert expiry==end
        else:
            assert digest(policy)==manifest["finalPeerPolicySHA256"]
        try:
            observer.poll(principal)
        except DomainError as exc:
            if exc.code in ("NODE-0030","NODE-0032","NODE-0033","NODE-0050"):
                record(stage+"-"+exc.code)
            if not expired or exc.code!="NODE-0030":
                raise
        else:
            assert not expired
            record(stage+"-authenticated")
        return authority,policy
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    original=challenge(s,old,"node2-before")
    other=challenge(peer,healthy,"node1-before")
    time.sleep(max(0,(end-datetime.now(timezone.utc)).total_seconds())+0.2)
    assert challenge(s,old,"node2-expired",expired=True)==original
    assert challenge(peer,healthy,"node1-expired",expired=True)==other
    with psycopg.connect(s.dsn) as db:
        heartbeat,=db.execute("SELECT heartbeat_at FROM inv.nodes WHERE tenant_id=%s AND node_id=%s",
                              (s.tenant,s.identity)).fetchone()
    receipts=[]
    with issuance_hosts(request,cycle,commits) as hosts:
        for slot in ("node2","node1","node3","node4","node5"):
            target=Scenario(request,slot,cycle.bundle,cycle.output)
            node=target.identity
            # Complete backup verification before starting the recovery clock.
            permit = issue_for_node(hosts,cycle,slot,isolated_receipt=receipt_id) if slot=="node5" else []
            grant,sig=signed_attempt(target,issuer,person,keys,origin,commits,ttl=90)
            flags=["--commit-receipt",commits/(node+".json"),"--recovery-grant",grant,"--recovery-signature",sig]
            raw=grant.read_bytes()
            with psycopg.connect(make_conninfo(s.dsn,user=login,password=password)) as ledger:
                ledger.execute("SELECT set_config('inv.tenant_id',%s,true)", (s.tenant,))
                admit(ledger,raw,sig.read_bytes(),TRUST,node=node,tenant=s.tenant,epoch=epoch,origin=origin,
                      tip=None,members=versions,observed_state=json.loads(raw)["approvalStateSha256"])
                target.worker_call("recover-final-publication",*flags,"--fence-only")
            if slot=="node2":
                target.worker_call("recover-final-publication",*flags,case="stopped")
                assert not inspect(s.name)["State"]["Running"]
                target.worker_call("recover-final-publication",*flags,reject=True)
                stopped=raw
                late=list(flags)
                receipt_id=quarantine(s,epoch,revoked=False)
                cycle.cp("revoke-node-certificate","--node-id",node,"--reason","cessation-of-operation")
                def isolated():
                    assert not inspect(s.name)["State"]["Running"]
                    try:
                        observer.poll(old)
                    except DomainError as error:
                        assert error.code=="NODE-0033"
                    else:
                        raise AssertionError("withdrawn device was accepted")
                    return datetime.now(timezone.utc)
                first=isolated()
                record("quarantine-then-revoke")
                continue
            flags.extend(permit)
            target.worker_call("recover-final-publication",*flags,coordinates=(slot=="node5"))
            from fleet_settlement import settle_on_new_connection
            doc=json.loads(raw)
            def observed(nonce):
                return target.worker_call("inspect-recovery-settlement","--attempt-id",doc["attemptId"],
                                          "--grant-sha256",digest(raw),"--nonce",nonce)
            with psycopg.connect(make_conninfo(s.dsn,user=login,password=password)) as ledger:
                settle_on_new_connection(ledger,doc,raw,sig.read_bytes(),json.loads((target.bundle/"rotation.json").read_bytes()),
                                  {"node-cert.pem":(target.bundle/"node-cert.pem").read_bytes()},observed)
            proof=target.worker_call("attest-finalized")
            path=cycle.output/"settled"/(node+".json")
            publish_json(path,proof)
            receipts.extend(["--finalized-receipt",path])
            target.verify_preserved()
            after,_=challenge(target,NodePrincipal(s.tenant,node),"after-final")
            if slot=="node1":
                assert after==other[0]
                record("same-channel-final-policy-authenticated")
            record(slot+"-signed-recovery")
    if request["extra"].get("expiryProbe"):
        assert len(receipts)==8 and not inspect(s.name)["State"]["Running"]
        record("expiry-probe-only-four-peers-complete")
        return
    time.sleep(max(0,(first+timedelta(hours=1)-datetime.now(timezone.utc)).total_seconds())+0.2)
    last=isolated()
    s.worker_call("recover-final-publication",*late,reject=True)
    withdrawal=withdraw(request,s,origin,versions,stopped,person,keys,first,last,heartbeat)
    args=["retire-leaf-rotation-batch","--bundle",cycle.bundle,*receipts]
    before=(cycle.state/"leaf-rotation-batch.json").read_bytes()
    denied=fleet_child.run("retire-leaf-rotation-batch", [sys.executable,cycle.pilot,"--state",cycle.state,*args],expected=1,capture_output=True,timeout=90)
    assert denied.returncode!=0 and (cycle.state/"leaf-rotation-batch.json").read_bytes()==before
    cycle.cp(*args,"--interrupted-commit-directory",commits)
    archive=cycle.state/"leaf-rotation-finalized"/(json.loads(batch)["batchId"]+".json")
    assert json.loads(archive.read_bytes())["interruptedWithdrawal"]["withdrawalReceiptSha256"]==withdrawal["receiptSha256"]
    record("four-plus-one-retired")
    if request["extra"].get("legacyRenewal"):
        renew_remaining(request, cycle, s, archive)
        return
    from five_fleet_replacement_boot import replace
    replace(request,cycle,s,archive,withdrawal,keys,person,observer)


def renew_remaining(request, prior, stopped, archive):
    from five_fleet_regular_cycle import RegularCycle
    from renewal_continuity import prepare, read, archive as final_archive

    home = prior.state.parent
    before = archive.read_bytes()
    survivors = {n: root for n, root in prior.workers.items() if n != stopped.identity}
    assert len(survivors) == 4 and set(read(archive)["nodeFinalizations"]) == set(survivors)
    csrs = {entry["nodeId"]: home / "initial-delivery" / slot / "request.pem"
            for slot, entry in request["nodes"].items() if entry["nodeId"] in survivors}
    authority = {key: home / "authority" / name for key, name in (
        ("ca-key", "issuer.key"), ("ca-key-password-file", "issuer.password"),
        ("ca-chain", "ca.pem"), ("revocations", "revocations.json"))}
    cycle = RegularCycle(pilot=prior.pilot, worker=prior.worker, state=prior.state,
                         output=home / "rounds/legacy-next", bundle=home / "batches/legacy-next",
                         worker_roots=survivors)
    cycle.previous_bundle = prior.bundle
    prepare(cycle, csrs, authority, 3600)
    record("legacy-four-prepared")
    cycle.settle(dict(request, command="five-rerenew", extra={}))
    proofs = read(final_archive(cycle))["nodeFinalizations"]
    assert set(proofs) == set(survivors) and archive.read_bytes() == before
    for node, proof in proofs.items():
        assert proof.encode() == (cycle.output / "settled" / (node + ".json")).read_bytes()
        assert json.loads(proof)["schemaVersion"] == "saintvision-node-finalized-attestation:4"
    assert not inspect(stopped.name)["State"]["Running"]
    record("legacy-four-renewed")
