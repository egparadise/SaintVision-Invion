"""Run one fixed hosted CPU probe against live, database-backed synthetic leases."""
from contextlib import contextmanager
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from five_fleet_cpu import append_event, client, docker, fixture_signer, verify_profile
from five_fleet_measurements import measure
from five_fleet_regular_cycle import publish_json
from inv.approvals import digest
from inv.db import Database
from inv.leases import Allocation, LeaseStore
from inv.node_execution import seal_permit
from inv.observation import NodeObservation
from inv.runs import RunStore
from inv.tooling import ClaimResult, NodePrincipal
from lan_execution import permit, verify_result


@contextmanager
def runtime_database(request):
    # Only the disposable setup creates logins. Product calls authenticate as a
    # non-owner with the same group and RLS restrictions as the deployed kernel.
    dsn = request["database"]["dsn"]
    role = "fixture_cpu_" + uuid4().hex
    password = uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE ROLE {} LOGIN IN ROLE inv_kernel PASSWORD {}").format(
            sql.Identifier(role), sql.Literal(password)))
    try:
        yield Database(make_conninfo(dsn, user=role, password=password), recovery_epoch=request["epoch"])
    finally:
        with psycopg.connect(dsn, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


def run(request, action):
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.getuid() != 0:
        raise ValueError("isolated hosted CPU fixture required")
    if action == "send":
        return run_cpu(request, action, None)
    if action not in ("cpu-busy-start", "cpu-busy-resolve"):
        raise ValueError("unknown CPU fixture action")
    with runtime_database(request) as db:
        return run_cpu(request, action, db)


def run_cpu(request, action, db):
    root = Path(request["workspace"])
    slot = request["extra"]["nodeSlot"]
    ordinary = request["command"] == "assignment-job"
    if slot not in {f"node{i}" for i in range(1, 6)} or (not ordinary and slot != "node2"):
        raise ValueError("unexpected CPU job target")
    node = request["nodes"][slot]
    tenant = request["tenant"]
    origin = root/"cpu"/("assignment-" + slot if ordinary else "busy")
    proof = origin/"proof.jsonl" if ordinary else root/"cpu"/"busy-proof.jsonl"
    if (os.environ.get("GITHUB_ACTIONS") != "true" or os.getuid() != 0
            or (not ordinary and Path(request["extra"]["proofPath"]) != proof)):
        raise ValueError("isolated busy probe scope differs")
    state = dict(tenantId=tenant,epoch=request["epoch"],nodeId=node["nodeId"])
    if action == "cpu-busy-start":
        signer = fixture_signer(root/"policy-signing"/"cpu-policy-key.pem",node)
        image = request["execution"]["imageDigest"]
        args = json.loads(docker("inspect","--format","{{json .Config.Cmd}}",node["container"]))
        verify_profile(request["execution"],request,args,docker("image","inspect","--format","{{.Id}}",image))
        draft, allocations = permit(state,image,"renewal-continuity")
        launch = dict(draft.launch,timeoutSeconds=30)
        claim = dict(draft.claim,planDigest=digest(launch),notAfter=(datetime.now(timezone.utc)+timedelta(seconds=50)).isoformat())
        work = claim["commandId"]
        principal = NodePrincipal(tenant,node["nodeId"])
        NodeObservation(db,client(root)).poll(principal)
        # Seed only the synthetic workload definition. The product reserves and
        # later releases the real leases, after verifying the stopped execution.
        with db.transaction(tenant) as conn:
            conn.execute("INSERT INTO inv.tenant_controls(tenant_id) VALUES(%s) ON CONFLICT DO NOTHING",(tenant,))
            conn.execute("INSERT INTO inv.projects(tenant_id,project_id) VALUES(%s,%s)",(tenant,claim["projectId"]))
            for item in allocations:
                lease = item["lease"]
                conn.execute("INSERT INTO inv.resources(tenant_id,resource_id,node_id,kind,capacity,offered) "
                             "VALUES(%s,%s,%s,%s,%s,%s)",(tenant,lease["resourceId"],principal.node_id,
                             item["kind"],lease["amount"],lease["amount"]))
        runs = RunStore(db)
        record = runs.create(tenant, claim["projectId"], run_id=claim["runId"])
        for state_name in ("validated", "planned"):
            record = runs.transition(tenant, claim["runId"], state_name, expected_version=record["version"])
        values = LeaseStore(db).reserve(tenant,claim["projectId"],claim["runId"],
                               [Allocation(a["lease"]["resourceId"],a["lease"]["amount"]) for a in allocations],
                               key=work,ttl_seconds=90)
        by_id = {v["resourceId"]:v for v in values}
        for item in allocations:
            item["lease"] = by_id[item["lease"]["resourceId"]]
        msg = seal_permit(ClaimResult(True,claim,launch),allocations,signer)
        publish_json(origin/"envelope.json",msg)
        publish_json(origin/"admission.json",dict(command=work, leases=values))
        subprocess.Popen([sys.executable,__file__,"send"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                         stdin=subprocess.DEVNULL,start_new_session=True)
        deadline = time.monotonic()+12
        while time.monotonic()<deadline:
            ids = docker("ps","--no-trunc","--filter","label=ai.saintvision.command="+work,"--format","{{.ID}}").splitlines()
            if len(ids)==1:
                break
            if ids:
                raise ValueError("duplicate CPU job")
            time.sleep(.15)
        else:
            raise ValueError("no live CPU job")
        publish_json(origin/"container.json",ids[0])
        append_event(proof,dict(jobId=work,attempt=1,event="started"),new=True)
        return dict(schemaVersion="node-five-fleet-cpu-output:1",status="STARTED",jobId=work,proofPath=str(proof))

    envelope=json.loads((origin/"envelope.json").read_bytes())
    channel=measure(request)[0][slot]
    if action=="send":
        publish_json(origin/"result.json",client(root).exchange(channel,envelope))
        return
    saved=json.loads((origin/"admission.json").read_bytes())
    if action!="cpu-busy-resolve" or (not ordinary and request["extra"]["jobId"]!=saved["command"]):
        raise ValueError("unexpected busy resolution")
    deadline=time.monotonic()+45
    while not (origin/"result.json").is_file() and time.monotonic()<deadline:
        time.sleep(.2)
    first=json.loads((origin/"result.json").read_bytes())
    again=client(root).exchange(channel,envelope,observation_only=True)
    checked=verify_result(state,envelope,again)
    receipt=checked["receipt"]
    if (first["receipt"]!=receipt or receipt["exitCode"]!=0 or checked["stdout"]!="renewal-continuity-complete\n"
            or receipt["containerId"]!=json.loads((origin/"container.json").read_bytes())):
        raise ValueError("physical CPU result differs")
    for lease in saved["leases"]:
        LeaseStore(db).release(tenant,lease["leaseId"],lease["fencingToken"],authenticated_node_id=channel.node_id,
                      stop_receipt=receipt["receiptId"])
    append_event(proof,dict(jobId=saved["command"],attempt=1,event="completed",
                            resultSha256=hashlib.sha256(checked["stdout"].encode()).hexdigest()))
    return dict(schemaVersion="node-five-fleet-cpu-output:1",status="PASS",jobId=saved["command"])


if __name__=="__main__":
    request=json.loads(Path(os.environ["NODE_FIVE_FLEET_INPUT"]).read_bytes())
    action=sys.argv[1]
    if action!="send" and action!=request["command"]:
        raise ValueError("busy command differs from input")
    result=run(request,action)
    if result is not None:
        publish_json(Path(os.environ["NODE_FIVE_FLEET_OUTPUT"]),result)
