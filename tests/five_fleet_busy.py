"""Run one fixed hosted CPU probe against live, database-backed synthetic leases."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from five_fleet_cpu import append_event, client, docker, fixture_signer, verify_profile
from five_fleet_workload import database, deliver, enqueue, observe, require_terminal
from five_fleet_regular_cycle import publish_json
from lan_execution import verify_result


def run(request, action):
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.getuid() != 0:
        raise ValueError("isolated hosted CPU fixture required")
    if action not in ("cpu-busy-start", "cpu-busy-resolve", "send"):
        raise ValueError("unknown CPU fixture action")
    return run_cpu(request, action, database(request))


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
        work, msg = enqueue(request, slot, db, client(root), signer, "short-restart")
        publish_json(origin/"envelope.json",msg)
        publish_json(origin/"admission.json",dict(command=work))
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
    saved=json.loads((origin/"admission.json").read_bytes())
    if action=="send":
        publish_json(origin/"result.json",dict(outcome=deliver(request,saved["command"],client(root))))
        return
    if action!="cpu-busy-resolve" or (not ordinary and request["extra"]["jobId"]!=saved["command"]):
        raise ValueError("unexpected busy resolution")
    deadline=time.monotonic()+45
    while not (origin/"result.json").is_file() and time.monotonic()<deadline:
        time.sleep(.2)
    first=json.loads((origin/"result.json").read_bytes())
    again=observe(request,slot,envelope,client(root))
    checked=verify_result(state,envelope,again)
    receipt=checked["receipt"]
    if (first["outcome"]!="stopped" or receipt["exitCode"]!=0 or checked["stdout"]!="short-restart-complete\n"
            or receipt["containerId"]!=json.loads((origin/"container.json").read_bytes())):
        raise ValueError("physical CPU result differs")
    require_terminal(request,saved["command"],receipt, "succeeded")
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
