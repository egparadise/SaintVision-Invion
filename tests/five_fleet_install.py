"""Apply public fixture material to the retained node directories, then obtain a serving receipt."""
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import fleet_child
import tempfile

from five_fleet_regular_cycle import publish_json


def docker(*args):
    run = fleet_child.run("docker", ["docker", "--host=unix:///var/run/docker.sock", *map(str, args)],
                         capture_output=True, stdin=subprocess.DEVNULL, timeout=90)
    if run.returncode:
        raise RuntimeError("disposable node container command failed")
    return run.stdout


def create_final(home, slot, **plan):
    import sys
    path = home / ("create-" + slot + ".json")
    publish_json(path, plan)
    program = home / "normal/deploy/lan/node_host_container.py"
    return fleet_child.output("docker", [sys.executable, str(program), "--plan", str(path)],
                              stderr=subprocess.DEVNULL, timeout=120).decode().strip()


def publish_public(path, data):
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("unexpected fixture public path")
    old = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(old.st_mode) or old.st_nlink != 1:
        raise ValueError("invalid fixture public material")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fchown(f.fileno(), old.st_uid, old.st_gid)
            os.fchmod(f.fileno(), old.st_mode & 0o777)
            os.fsync(f.fileno())
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def install(request, slot, approval, *, enrollment=False):
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.geteuid() != 0:
        raise ValueError("isolated hosted fleet required")
    root = Path(request["workspace"])
    home = root / "operator"
    node = request["nodes"][slot]
    config = root / "nodes" / slot / "config"
    state = config / "state"
    name = node["container"]
    if Path(node["config"]) != config or Path(node["state"]) != state or not name.startswith("sv5h-"+request["runId"]+"-"):
        raise ValueError("container scope differs")
    current = json.loads(docker("inspect", name))[0]
    if current["State"]["Status"] not in ("created", "exited") or current["State"]["Pid"] != 0:
        raise ValueError("only the stopped initial fixture may be replaced")
    ports = current["HostConfig"]["PortBindings"].get("8443/tcp")
    if ports != [{"HostIp": node["address"], "HostPort": str(node["hostPort"])}]:
        raise ValueError("retained node endpoint differs")
    cmd = current["Config"]["Cmd"]
    execution = request["execution"]
    common = ["--tenant",request["tenant"],"--node",node["nodeId"],"--epoch",request["epoch"],
              "--state","/state/journal","--peer-policy","/state/peer-policy.json",
              "--tls-cert","/config/node-cert.pem","--tls-key","/config/node-key.pem",
              "--client-ca","/config/client-ca.pem","--public-key","/config/launch-signer.pub"]
    if cmd != ["--serve",*common,"--profile",execution["profileVersion"],"--image",execution["imageDigest"],
               "--executable",execution["executable"],"--socket","/var/run/docker.sock","--listen","0.0.0.0:8443"]:
        raise ValueError("initial node command differs")
    image = docker("image","inspect","--format","{{.Id}}",request["images"]["current"]).decode().strip()
    binds = ["--mount",f"type=bind,src={config},dst=/config,readonly","--mount",f"type=bind,src={state},dst=/state"]
    isolation = ["--user","1000:1000","--read-only","--cap-drop","ALL","--security-opt","no-new-privileges"]
    proposal = config / "transition-payload"
    if enrollment:
        delivery = home / "initial-delivery" / slot / "delivery.pem"
        sources = (home/"state"/"ca.pem",delivery,delivery.with_name("delivery.pem.policy.json"))
    else:
        bundle = home/"transition-bundle"/"nodes"/node["nodeId"]
        proposal.mkdir(mode=0o750)
        os.chown(proposal, 0, 1000)
        proposal.chmod(0o750)
        for filename in ("ca.pem","node-cert.pem","peer-policy-final.json","rotation.json","control-cert.pem"):
            shutil.copyfile(bundle/filename,proposal/filename)
            (proposal/filename).chmod(0o444)
        for filename in ("approval.json","approval.sig"):
            shutil.copyfile(approval/filename,proposal/filename)
            (proposal/filename).chmod(0o444)
        docker("run","--rm","--network","none",*isolation,*binds,image,*common,
               "--transition-role",slot,"--verify-transition","/config/transition-payload")
        sources = tuple(proposal/name for name in ("ca.pem","node-cert.pem","peer-policy-final.json"))
    for dest, source in zip((config/"client-ca.pem",config/"node-cert.pem",state/"peer-policy.json"),sources,strict=True):
        publish_public(dest,source.read_bytes())
    if slot == "node2" and request.get("scenario") == "cpu-continuity":
        # Only the upgraded agent supports v2. Never mount the renewal signer.
        import base64
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        key = Ed25519PrivateKey.generate()
        with (home / "renewal.key").open("xb") as private:
            os.fchmod(private.fileno(), 0o600)
            private.write(key.private_bytes_raw())
        limits = dict(protocols=[1, 2], maxConcurrent=1, totalCpuMillis=1000,
                      maxCpuMillisPerExecution=500, totalMemoryBytes=1024**3,
                      maxMemoryBytesPerExecution=64*1024**2, maxWallSeconds=600,
                      maxLeaseWindowSeconds=50, renewalPublicKeys=[dict(
                          state="active", publicKey=base64.b64encode(key.public_key().public_bytes_raw()).decode())])
        with (config / "limits.json").open("x") as out:
            json.dump(limits, out)
            os.fchmod(out.fileno(), 0o444)
        cmd.extend(["--limits", "/config/limits.json"])
    if slot == "node5":
        actual = Path("/var/lib/docker/volumes/sv-pc5-fixed/_data/config")
        assert os.path.samefile(actual,config)
        config=actual
    docker("rename",name,name+"-previous")
    cid = create_final(home,slot,name=name, hostname=current["Config"]["Hostname"], config=str(config), address=node["address"],
           port=node["hostPort"], reference=request["images"]["current"], image=image,
           command=cmd, previous=current["Id"])
    # Keep the deployment reference for audit and pin the object actually
    # selected by Docker before any new serving process can run.
    created = json.loads(docker("inspect", name))[0]
    if (created["Id"] != cid or created["Image"] != image or created["Config"]["Image"] != request["images"]["current"]
            or created["Config"]["Entrypoint"] != ["/inv-node"] or created["State"]["Running"]):
        raise ValueError("created node differs from the approved replacement image")
    from five_fleet_fixed_binding import install as install_fixed_binding
    install_fixed_binding(request,slot,created["Id"])
    from five_fleet_fixed_binding import authorize_start
    from five_fleet_regular_cycle import checked_json
    start_root, grant, sig = authorize_start(request,slot,current["Id"],approval)
    checked_json(home/"normal/deploy/lan/node_created_start.py","--worker-root",start_root,
                 "--approval",grant,"--signature",sig)
    if enrollment:
        return
    result = docker("exec",name,"/inv-node",*common,"--transition-role",slot,"--transition-receipt","/config/transition-payload")
    receipt = home/"serving-receipts"/(slot+".json")
    publish_json(receipt,json.loads(result))
    return receipt
