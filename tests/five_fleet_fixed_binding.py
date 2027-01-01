"""Install the two separately scoped, disposable host and node approvals before startup."""
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
from cryptography.hazmat.primitives import serialization

from node_fixed_host import PURPOSE as HOST_PURPOSE, inspect_target, object_id
from node_signed_layout import PURPOSE as LAYOUT_PURPOSE, canonical, inspect_projection
from node_transition_approval import digest


def install(request, slot, cid):
    node = request["nodes"][slot]
    work = Path(request["workspace"])
    home = work/"operator"
    root = home/"workers"/slot
    config, state = Path(node["config"]), Path(node["state"])
    if slot == "node5":
        root = Path("/var/lib/docker/volumes/sv-pc5-fixed/_data/worker")
        config = root.parent/"config"
        state = config/"state"
    root.mkdir(mode=0o700,parents=True,exist_ok=False)
    layout_dir = config/"transition-layout"
    layout_dir.mkdir(mode=0o750)
    os.chown(layout_dir,0,1000)
    layout_dir.chmod(0o750)
    key = serialization.load_pem_private_key((home/"offline/approval.key").read_bytes(),
                                             (home/"offline/approval.password").read_bytes())
    entry,gid = inspect_projection(cid)
    if slot=="node5":
        with Path("/var/tmp/pc5-steps").open("a") as log:
            for a in entry["HostConfig"]["Mounts"]:
                print("host fields",a["Type"],sorted(a),sorted((a.get("VolumeOptions") or {})),file=log)
    measured = {"image":entry["Image"], "config":entry["Config"], "host":entry["HostConfig"],
                "mounts":sorted(entry["Mounts"],key=lambda row:row["Destination"])}
    execution = request["execution"]
    common = dict(tenant=request["tenant"], epoch=request["epoch"], node=node["nodeId"], generation=1,
                  configSource=str(config),stateSource=str(state),
                  expires=(datetime.now(timezone.utc)+timedelta(hours=3)).isoformat())
    layout = dict(common,purpose=LAYOUT_PURPOSE,image=entry["Image"],containerSpec=digest(canonical(measured)),
                  cpuArgs=dict(profile=execution["profileVersion"],image=execution["imageDigest"],
                               executable=execution["executable"]),
                  socket=dict(source="/var/run/docker.sock",target="/var/run/docker.sock",writable=True,group=gid))

    def emit(target, document, group, mode):
        raw = canonical(document)
        for suffix,data in ((".json",raw),(".sig",key.sign(document["purpose"].encode()+b"\0"+raw))):
            path = target.with_suffix(suffix)
            with path.open("xb") as stream:
                os.fchown(stream.fileno(),0,group)
                os.fchmod(stream.fileno(),mode)
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
        return digest(raw)

    layout_hash = emit(layout_dir/"layout", layout, 1000, 0o440)
    binding = dict(common,purpose=HOST_PURPOSE,workerRoot=str(root),container=cid,layout=layout_hash,
                   configObject=object_id(config,0),stateObject=object_id(state,1000),
                   executable=digest((work/"bin/current/inv-node").read_bytes()))
    from node_signed_layout import volume_binding
    binding.update(volume_binding(str(config)))
    emit(root/"fixed-host",binding,0,0o400)
    inspect_target(root)


def authorize_start(request,slot,previous,approval):
    import json
    from node_created_start import MATERIAL, PURPOSE
    from node_fixed_files import read
    from five_fleet_bootstrap import private_write
    home=Path(request["workspace"])/"operator"
    root=home/"workers"/slot if slot!="node5" else Path("/var/lib/docker/volumes/sv-pc5-fixed/_data/worker")
    binding,_=inspect_target(root)
    from node_fixed_relocation import snapshot
    old,_ = inspect_projection(previous)
    state = Path(binding["stateSource"])
    journal = ({"new": True} if old["status"] == "created" else
               {"original": snapshot(state), "preserved": snapshot(state, startup=True)})
    base=json.loads((approval/"approval.json").read_bytes())
    doc={k:binding[k] for k in ("node","tenant","epoch","generation","container","expires")}
    if os.environ.get("SV_DISPOSABLE_BOOT") == "hosted-only":
        doc["expires"] = (datetime.now(timezone.utc)+timedelta(seconds=90)).isoformat()
    doc.update(purpose=PURPOSE,operation=base["operation"],previous=previous,journal=journal,
               host=digest((root/"fixed-host.json").read_bytes()),
               material={name:digest(read(binding,name)) for name in MATERIAL})
    raw=canonical(doc)
    key=serialization.load_pem_private_key((home/"offline/approval.key").read_bytes(),
                                           (home/"offline/approval.password").read_bytes())
    grant=root/"created-start.json"
    sig=root/"created-start.sig"
    private_write(grant,raw)
    private_write(sig,key.sign(PURPOSE.encode()+b"\0"+raw))
    return root,grant,sig
