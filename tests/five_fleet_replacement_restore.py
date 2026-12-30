"""Recover all eleven encrypted objects before exercising a fresh clear and a real CPU task."""
from datetime import datetime, timedelta, timezone
import io
import os
from pathlib import Path
import subprocess
import fleet_child
import tarfile
import tempfile

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from inv.tooling import NodePrincipal
from node_transition_approval import TRUST,digest
from node_departure_receipt import canonical
from node_withdrawal_release import BACKUP,RESTORE,record_verified_restore
from five_fleet_containment import vote_gate
from five_fleet_survivor_probe import record
from five_fleet_workload_setup import provision
from five_fleet_workload import database
from five_fleet_assignment import run
from five_fleet_renew_stage import publish_control_view


def signing_key(kind):
    path=TRUST/("withdrawal-"+kind)
    path.mkdir(mode=0o700)
    secret=Ed25519PrivateKey.generate()
    pub=secret.public_key()
    fmt=serialization.PublicFormat.SubjectPublicKeyInfo
    (path/"operator.pub").write_bytes(pub.public_bytes(serialization.Encoding.PEM,fmt))
    (path/"operator.spki-sha256").write_text(digest(pub.public_bytes(serialization.Encoding.DER,fmt)))
    return secret


def restore(request,s,folder,identity):
    pg=["docker","exec","-i","-e","PGPASSWORD","sv5h-"+request["runId"]+"-pg"]
    env=dict(os.environ,PGPASSWORD=conninfo_to_dict(s.dsn)["password"])
    def run_pg(cmd,db,data=None,*options):
        return fleet_child.output("backup" if cmd == "pg_dump" else "restore", [*pg,cmd,"-U","postgres",*options,db],input=data,env=env,
                                       stderr=subprocess.DEVNULL,timeout=150)
    recipient=fleet_child.output("recipient", ["age-keygen","-y",identity]).decode().strip()
    inventory={}
    def roundtrip(name,data):
        raw=fleet_child.output("encrypt", ["age","-r",recipient],input=data,timeout=90)
        path=folder/name
        path.write_bytes(raw)
        path.chmod(0o600)
        inventory[name]=digest(raw)
        actual=fleet_child.output("decrypt", ["age","-d","-i",identity,path],timeout=90)
        assert actual==data
        return actual
    dump=roundtrip("control-db.dump.age",run_pg("pg_dump","postgres",None,"-Fc"))
    run_pg("createdb","replacement_restore")
    run_pg("pg_restore","replacement_restore",dump,"--exit-on-error","-d")
    with psycopg.connect(make_conninfo(s.dsn,dbname="replacement_restore")) as restored:
        assert restored.execute("SELECT node_id FROM inv.node_channels WHERE tenant_id=%s AND enabled ORDER BY node_id",
                                (s.tenant,)).fetchall()==sorted((d["nodeId"],) for d in request["nodes"].values())
        assert restored.execute("SELECT count(*) FROM sv_transition.replacement_readiness").fetchone()==(1,)
    for n in request["nodes"].values():
        for role in ("config","state"):
            base=Path(n[role])
            with io.BytesIO() as out:
                with tarfile.open(fileobj=out,mode="w") as archive:
                    for entry in sorted(base.rglob("*")):
                        if role=="config" and entry.relative_to(base).parts[0]=="state":
                            continue
                        assert not entry.is_symlink()
                        if entry.is_file():
                            archive.add(entry,arcname=entry.relative_to(base),recursive=False)
                content=roundtrip(n["nodeId"]+"-"+role+".tar.age",out.getvalue())
                with tarfile.open(fileobj=io.BytesIO(content)) as restored:
                    assert restored.getmembers()
                    for entry in restored.getmembers():
                        assert entry.isfile() and restored.extractfile(entry).read()==(base/entry.name).read_bytes()
    return inventory


def open_and_execute(request,cycle,s,withdrawal,observer):
    publish_control_view(s.home,s.work)
    provision(request)
    runtime=database(request)
    directory=s.home/"replacement/backups"
    directory.mkdir(mode=0o700)
    identity=s.home/"recovery/age-identity"
    def refresh():
        for d in request["nodes"].values():
            observer.poll_resources(NodePrincipal(s.tenant,d["nodeId"]))
    refresh()
    inventory=restore(request,s,directory,identity)
    assert len(inventory)==11
    with psycopg.connect(s.dsn) as conn:
        conn.execute("SELECT set_config('inv.tenant_id',%s,true)",(s.tenant,))
        gate,=conn.execute("SELECT version FROM inv.tenant_controls WHERE tenant_id=%s AND kill_switch",(s.tenant,)).fetchone()
        rows=conn.execute("""SELECT c.node_id,c.version,c.certificate_sha256,
                  coalesce(cs.operation,e.grant_id)::text,coalesce(cs.evidence_digest,r.floor_sha)
               FROM inv.node_channels c
               LEFT JOIN sv_transition.closed_node_steps cs ON cs.node_id=c.node_id AND cs.channel_version=c.version
               LEFT JOIN sv_transition.replacement_enrollments e ON e.node_id=c.node_id
               LEFT JOIN sv_transition.replacement_readiness r ON r.grant_id=e.grant_id
               WHERE c.tenant_id=%s AND c.enabled ORDER BY c.node_id""",(s.tenant,)).fetchall()
        assert len(rows)==5 and s.identity not in {r[0] for r in rows}
        members=[dict(nodeId=n,channelVersion=v,certificate=c,operation=o,closeEvidence=h) for n,v,c,o,h in rows]
        expiry=(datetime.now(timezone.utc)+timedelta(minutes=5)).isoformat()
        origin=withdrawal["originalCommitSha256"]
        tip=withdrawal["receiptSha256"]
        backup=canonical(dict(purpose=BACKUP,tenant=s.tenant,epoch=request["epoch"],expires=expiry,
            originalCommitSha256=origin,gateVersion=gate,members=members,backups=inventory,receiptSha256=tip))
        report=canonical(dict(purpose=RESTORE,expires=expiry,backupSha256=digest(backup),restored=inventory,receiptSha256=tip))
        record_verified_restore(conn,tenant=s.tenant,epoch=request["epoch"],original_commit_sha256=origin,
             directory=directory,recovery_identity=identity,backup_raw=backup,
             backup_signature=signing_key("backup").sign(BACKUP.encode()+bytes(1)+backup),
             restore_raw=report,restore_signature=signing_key("restore").sign(RESTORE.encode()+bytes(1)+report))
    refresh()
    from uuid import uuid4
    from inv.approvals import Principal
    from inv.containment import Containment
    from inv.containment_approvals import ControlApprovals
    from inv.errors import DomainError
    owner=Principal(s.tenant,"fixture-gate-requester")
    body=dict(expectedVersion=gate,reasonCode="maintenance")
    pending=ControlApprovals(runtime).propose(owner,dict(body,operation="clear",nodeId=None),str(uuid4()))
    try:
        Containment(runtime).change(owner,"clear",dict(body,approvalId=pending["approvalId"]),str(uuid4()))
    except DomainError as exc:
        assert exc.code=="AUTH-0063"
    else:
        raise AssertionError("assignment opened without new votes")
    with runtime.transaction(s.tenant) as db:
        assert db.execute("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s",
                          (s.tenant,)).fetchone()["kill_switch"] is True
    record("missing-fresh-clear-quorum-refused")
    try:
        vote_gate(runtime,s.tenant,"clear")
    except Exception as exc:
        from transition_failure_location import report_refusal
        report_refusal(exc, "clear")
        raise
    result=run(dict(request,command="assignment-job",extra={"nodeSlot":"node2"}))
    assert result["status"]=="PASS"
    record("restored-and-short-job-succeeded")
