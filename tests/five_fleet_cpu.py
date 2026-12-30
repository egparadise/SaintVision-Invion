"""Run the fixed synthetic CPU probe once and collect actual Docker and node receipts."""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import fleet_child
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"services/control-plane/src"))
sys.path.insert(0,str(ROOT/"tools"))
from cryptography.hazmat.primitives import serialization
from inv.node_transport import NodeTLSClient
from lan_execution import verify_result
from five_fleet_workload import database, deliver, enqueue, observe, require_terminal
from five_fleet_regular_cycle import publish_json


def docker(*args):
    cmd = ["/usr/bin/docker","--host=unix:///var/run/docker.sock",*args]
    proc = fleet_child.run("cpu", cmd,stdin=subprocess.DEVNULL,capture_output=True,timeout=12)
    if proc.returncode:
        raise ValueError("disposable Docker evidence unavailable")
    return proc.stdout.decode().strip()


def scoped(request, root):
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.getuid() != 0:
        raise ValueError("disposable hosted CPU fixture required")
    run = json.loads((root/"cpu"/"renewal-context.json").read_bytes())
    if run["runId"] != request["runId"] or Path(run["workspace"]).resolve() != root:
        raise ValueError("CPU fixture scope differs")
    node = run["nodes"]["node2"]
    if not node["container"].startswith("sv5h-"+run["runId"]+"-"):
        raise ValueError("container outside disposable fixture")
    return run,node


def append_event(proof, value, *, new=False):
    flags = os.O_WRONLY | os.O_NOFOLLOW | (os.O_CREAT | os.O_EXCL if new else os.O_APPEND)
    with os.fdopen(os.open(proof,flags,0o600),"a") as out:
        out.write(json.dumps(value,separators=(",",":"))+"\n")
        out.flush()
        os.fsync(out.fileno())


def client(root):
    folder=root/"control"/"current"
    return NodeTLSClient(ca_file=folder/"ca.pem",certificate_file=folder/"cert.pem",
                         key_file=folder/"key.pem",timeout=35)


def execute_once(request, root):
    run, _ = scoped(request, root)
    command = json.loads((root/"cpu"/"command.json").read_bytes())
    if run["scenario"] == "cpu-continuity":
        from five_fleet_renewable import complete
        outcome = complete(run, command, client(root))
    else:
        outcome = deliver(run, command, client(root))
    publish_json(root/"cpu"/"delivery.json", {"outcome": outcome})


def verify_profile(request, run, argv, image_id):
    expected = run.get("execution")
    if not isinstance(expected, dict) or set(expected) != {"profileVersion", "imageDigest", "executable"}:
        raise ValueError("missing signed CPU fixture execution arguments")
    if any(request.get(name) != value for name, value in expected.items()):
        raise ValueError("CPU stage input differs from fixture execution profile")
    if expected != {"profileVersion": "lan-test-v1", "imageDigest": image_id, "executable": "/probe"}:
        raise ValueError("unexpected CPU fixture execution profile")
    for name, key in (("--profile", "profileVersion"), ("--image", "imageDigest"), ("--executable", "executable")):
        matches = [i for i, value in enumerate(argv) if value.split("=", 1)[0].lstrip("-") == name[2:]]
        if len(matches) != 1 or argv[matches[0]:matches[0]+2] != [name, expected[key]]:
            raise ValueError("node CPU arguments differ from stage input")


def fixture_signer(keypath, node):
    directory_fd = os.open(keypath.parent, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        directory = os.fstat(directory_fd)
        if directory.st_uid != 0 or stat.S_IMODE(directory.st_mode) != 0o755:
            raise ValueError("synthetic CPU signing directory custody differs")
        key_fd = os.open(keypath.name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory_fd)
        with os.fdopen(key_fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_gid != 1000
                    or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o640):
                raise ValueError("synthetic CPU signing key custody differs")
            key = serialization.load_pem_private_key(stream.read(), None)
    finally:
        os.close(directory_fd)
    if key.public_key().public_bytes_raw()!=(Path(node["config"])/"launch-signer.pub").read_bytes():
        raise ValueError("policy signing key differs from node")
    return key


def start(request,root):
    run,node=scoped(request,root)
    if (request["schemaVersion"],request["nodeSlot"],request["nodeId"],request["container"],
        request["preflightCompleted"],request["renewalStage"]) != (
            "node-five-fleet-cpu-input:1","node2",node["nodeId"],node["container"],True,"five-rerenew"):
        raise ValueError("CPU start input differs from active renewal")
    proof=root/"cpu"/"restart-proof.jsonl"
    keypath=root/"policy-signing"/"cpu-policy-key.pem"
    if Path(request["policySigningKeyPath"])!=keypath or Path(request["proofPath"])!=proof:
        raise ValueError("unexpected CPU proof or policy key path")
    key = fixture_signer(keypath, node)
    argv=json.loads(docker("inspect","--format","{{json .Config.Cmd}}",node["container"]))
    image = run["execution"]["imageDigest"]
    verify_profile(request, run, argv, docker("image", "inspect", "--format", "{{.Id}}", image))
    mode = "short-restart" if run["scenario"] == "cpu-short-restart" else "renewal-continuity"
    job,envelope=enqueue(run,"node2",database(run),client(root),key,mode)
    publish_json(root/"cpu"/"command.json",job)
    publish_json(root/"cpu"/"permit.json",envelope)
    since=int(time.time())-1
    subprocess.Popen([sys.executable,str(Path(__file__).resolve()),"transmit-once"],stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
    deadline=time.monotonic()+12
    while time.monotonic()<deadline:
        ids=docker("ps","--no-trunc","--filter","label=ai.saintvision.command="+job,
                   "--filter","label=ai.saintvision.node="+node["nodeId"],"--format","{{.ID}}").splitlines()
        if len(ids)==1:
            break
        if ids:
            raise ValueError("duplicate CPU job containers")
        time.sleep(.15)
    else:
        raise ValueError("CPU job never observed running")
    node_id=docker("inspect","--format","{{.Id}}",node["container"])
    publish_json(root/"cpu"/"running.json",dict(job=job,cid=ids[0],node=node_id,since=since))
    append_event(proof,dict(jobId=job,attempt=1,event="started"),new=True)
    if run["scenario"]=="cpu-short-restart":
        # Explicit fault injection on the disposable host, outside the renewal command.
        docker("restart","--time","5",node_id)
        from inv.errors import DomainError
        deadline=time.monotonic()+22
        while time.monotonic()<deadline:
            try:
                result=observe(run,"node2",envelope,client(root))
                if (result.get("receipt") or {}).get("reason")=="cancelled":
                    deliver(run,job,client(root))
                    require_terminal(run,job,result["receipt"],"failed")
                    publish_json(root/"cpu"/"forced.json",result["receipt"])
                    break
            except (DomainError,ValueError,ConnectionError,TimeoutError):
                pass
            time.sleep(.3)
        else:
            raise ValueError("forced interruption not durably recorded")
    return dict(schemaVersion="node-five-fleet-cpu-output:1",status="STARTED",jobId=job,proofPath=str(proof))


def events(since,*filters):
    options=[]
    for item in filters:
        options.extend(("--filter",item))
    raw=docker("events","--since",str(since),"--until",str(int(time.time())),"--format","{{json .}}",*options)
    return [json.loads(line) for line in raw.splitlines()]


def verify(request,root):
    run,node=scoped(request,root)
    extra=request["extra"]
    ledger=json.loads((root/"cpu"/"running.json").read_bytes())
    job,cid=ledger["job"],ledger["cid"]
    if (extra["jobId"],extra["restartContainer"],extra["nodeSlot"],extra["preflightCompleted"],
        extra["renewalCompleted"])!=(job,node["container"],"node2",True,True):
        raise ValueError("CPU verification scope differs")
    envelope=json.loads((root/"cpu"/"permit.json").read_bytes())
    receiver=client(root)
    first=observe(run,"node2",envelope,receiver)
    second=observe(run,"node2",envelope,receiver)
    if first["receipt"]!=second["receipt"]:
        raise ValueError("observing the same CPU command did not return one durable receipt")
    state=dict(tenantId=run["tenant"],epoch=run["epoch"],nodeId=node["nodeId"])
    outcome=verify_result(state,envelope,second)
    receipt=outcome["receipt"]
    interrupted = run["scenario"] == "cpu-short-restart"
    if interrupted:
        if receipt!=json.loads((root/"cpu"/"forced.json").read_bytes()):
            raise ValueError("forced interruption receipt changed across renewal")
        if (receipt["containerId"] != cid or receipt["reason"] != "cancelled"
                or receipt["exitCode"] not in (137,143) or "output" in receipt):
            raise ValueError("active restart did not produce the expected cancelled physical receipt")
    else:
        from fleet_cpu_events import check_continuity
        check_continuity(outcome, cid)
        if first != second or second.get("stopCause") != "exited":
            raise ValueError("renewable stop reports differ or do not prove a normal exit")
        if json.loads((root/"cpu"/"delivery.json").read_bytes()) != {"outcome": "renewed-and-stopped"}:
            raise ValueError("renewal and durable delivery not confirmed")
    # A restart can close the first TLS connection before its reply arrives.
    # The queue allows only observation once the start reservation was consumed.
    until = time.monotonic() + 55
    while True:
        deliver(run, job, receiver)
        try:
            require_terminal(run, job, receipt, "failed" if interrupted else "succeeded")
            break
        except ValueError:
            if time.monotonic() >= until:
                raise
            time.sleep(1)
    if docker("inspect","--format","{{.Id}}",node["container"])!=ledger["node"]:
        raise ValueError("unexpected replacement of CPU node during ordinary rotation")
    live=json.loads((root/"cpu"/"live-events.json").read_bytes())
    job_events=[e for e in live if e["Actor"]["ID"]==cid]
    unique={}
    for action in ("create","start","die"):
        matches=[e for e in job_events if e["Action"]==action]
        if len(matches)!=1 or matches[0]["Actor"]["ID"]!=cid:
            raise ValueError("CPU creation, start or termination is missing or duplicated")
        unique[action]=matches[0]["timeNano"]
    stops=[e for e in live if e["Actor"]["ID"]==ledger["node"]]
    if not interrupted and (any(e["Action"] in ("kill","die","stop") and unique["start"]<=e["timeNano"]<=unique["die"] for e in stops)
            or not any(e["Action"]=="die" and unique["die"]<e["timeNano"] for e in stops)):
        raise ValueError("ordinary restart must follow job completion")
    if interrupted and not any(e["Action"] in ("kill","die","stop") and unique["start"]<=e["timeNano"]<=unique["die"] for e in stops):
        raise ValueError("no node restart overlapped the running CPU job")
    path=Path(extra["proofPath"])
    if path!=root/"cpu"/"restart-proof.jsonl":
        raise ValueError("CPU proof file differs")
    if interrupted:
        append_event(path,dict(jobId=job,attempt=1,event="interrupted",reason=receipt["reason"],exitCode=receipt["exitCode"]))
        return dict(schemaVersion="node-five-fleet-cpu-output:1",status="PASS",jobId=job,outcome="interrupted")
    append_event(path,dict(jobId=job,attempt=1,event="resumed"))
    append_event(path,dict(jobId=job,attempt=1,event="completed",
                           resultSha256=hashlib.sha256(outcome["stdout"].encode()).hexdigest()))
    return dict(schemaVersion="node-five-fleet-cpu-output:1",status="PASS",jobId=job,outcome="continued")


if __name__=="__main__":
    action=sys.argv[1]
    source=Path(os.environ["NODE_FIVE_FLEET_INPUT"]).resolve()
    request=json.loads(source.read_bytes())
    if action=="transmit-once":
        execute_once(request,source.parent.parent)
    else:
        if action!=request["command"]:
            raise ValueError("CPU command mismatch")
        if action=="cpu-start":
            output=start(request,source.parent.parent)
        elif action=="cpu-verify":
            output=verify(request,Path(request["workspace"]).resolve())
        else:
            raise ValueError("unknown CPU command")
        publish_json(Path(os.environ["NODE_FIVE_FLEET_OUTPUT"]),output)
