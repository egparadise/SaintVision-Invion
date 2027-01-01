"""Local Desktop rehearsal. No production volumes, signing material or remote connections."""
from datetime import datetime, timezone
import hashlib
import json
import re
import secrets
import socket
import ssl
import time

from node_transition_approval import HEX, require
from pc5_manager import BASE, PREFIX, VOLUME
from pc5_ready import inventory

LABEL = "ai.saintvision.pc5.disposable"
BRIDGE = ["com.docker.network.bridge.enable_ip_masquerade","com.docker.network.bridge.enable_icc"]
SCRIPT = PREFIX+"tools/pc5_probe_linux.py"


def prove(docker, manager, image, port, existing):
    started = time.monotonic()
    token = secrets.token_hex(32)
    name = "sv-pc5-test-"+token
    label = LABEL+"="+token
    require(all(re.fullmatch("sha256:[0-9a-f]{64}", i) for i in (manager,image)) and image!=manager,
            "approved images required")
    require(inventory(docker,port)==existing, "existing workload differs")
    require(name not in docker("volume","ls","-q").splitlines()
            and name not in docker("network","ls","--format","{{.Name}}").splitlines()
            and name not in docker("ps","-a","--format","{{.Names}}").splitlines(), "trial name occupied")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        local = sock.getsockname()[1]
    require(local!=port, "choose a different trial port")
    volume = False
    network = cid = None

    def check_volume():
        v, = json.loads(docker("volume","inspect",name))
        require(v["Name"]==name and v["Driver"]=="local" and v["Scope"]=="local"
                and v["Labels"]=={LABEL:token} and v["Options"] in (None,{})
                and v["Mountpoint"]=="/var/lib/docker/volumes/"+name+"/_data", "trial volume changed")

    def check_network():
        net, = json.loads(docker("network","inspect",network))
        require(net["Id"]==network and net["Name"]==name and net["Labels"]=={LABEL:token}
                and net["Internal"] is False and net["Driver"]=="bridge"
                and all(net["Options"].get(k)=="false" for k in BRIDGE)
                and set(net["Containers"] or {}) <= ({cid} if cid else set()), "trial network changed")

    def container():
        doc, = json.loads(docker("inspect","--type=container",cid))
        require(doc["Id"]==cid and doc["Name"]=="/"+name and doc["Image"]==image
                and (doc["Config"]["Labels"] or {}).get(LABEL)==token, "trial container changed")
        return doc

    def mount(path,sub="",ro=False):
        spec = f"type=volume,source={name},target={path},volume-nocopy"
        return ["--mount",spec+(",volume-subpath="+sub if sub else "")+(",readonly" if ro else "")]

    common = ["--pull=never","--read-only","--security-opt=no-new-privileges","--cap-drop=ALL",
              "--pids-limit=64","--label",label]

    helpers = set()

    def clean_helpers():
        for ident in docker("ps","-aq","--no-trunc","--filter","label="+label).split():
            if ident==cid:
                continue
            require(HEX.fullmatch(ident),"invalid helper ID")
            info, = json.loads(docker("inspect","--type=container",ident))
            require(info["Id"]==ident and info["Name"] in helpers and info["Image"]==manager
                    and info["Config"]["Labels"][LABEL]==token,"unrecognized helper")
            require(docker("rm","-f",ident)==ident,"helper cleanup")

    def helper(*args, source=None, peer=False, entry=False):
        check_volume()
        options = ["--network=container:"+cid] if peer else ["--network=none"]
        if peer:
            options += mount("/peer","peer",True)
        else:
            options += ["--cap-add=CHOWN","--cap-add=FOWNER","--cap-add=DAC_OVERRIDE"]
            options += mount(BASE if entry else "/trial")
            if source:
                options += mount("/input-node5",source,True)
        if not entry:
            options += ["--entrypoint","/usr/local/bin/python"]
            args = ("-B",SCRIPT,*args)
        helper_name = name+"-"+secrets.token_hex(8)
        helpers.add("/"+helper_name)
        return docker("run","--rm","--name",helper_name,*common,*options,manager,*args)

    def boot(phase,index):
        check_volume()
        check_network()
        require(helper(phase,token)=="verified","material mismatch")
        doc = container()
        host = doc["HostConfig"]
        require(doc["State"]["Status"] in ("created","exited") and host["RestartPolicy"]["Name"]=="no"
                and doc["Config"]["User"]=="1000:1000" and doc["Path"]=="/inv-node"
                and host["ReadonlyRootfs"] and len(host["Mounts"])==2, "unsafe trial container")
        actual = {(m["Source"],m["Target"],m["VolumeOptions"]["Subpath"],m.get("ReadOnly",False))
                  for m in host["Mounts"] if m["Type"]=="volume" and m["VolumeOptions"]["NoCopy"]}
        require(actual=={(name,"/config","config",True),(name,"/state","config/state",False)},"mounts differ")
        require(docker("start",cid)==cid,"trial start failed")
        doc = container()
        check_network()
        require(doc["NetworkSettings"]["Ports"]=={"8443/tcp":[{"HostIp":"127.0.0.1","HostPort":str(local)}]}
                and set(doc["NetworkSettings"]["Networks"])=={name}, "loopback only")
        pin = record["pins"][index]
        end = time.monotonic()+20
        while True:
            try:
                der = ssl.PEM_cert_to_DER_cert(ssl.get_server_certificate(("127.0.0.1",local),timeout=3))
                break
            except OSError:
                if time.monotonic()>end or not container()["State"]["Running"]:
                    raise
                time.sleep(.25)
        require(hashlib.sha256(der).hexdigest()==pin,"published leaf differs")
        result = json.loads(helper("peer",pin,phase,peer=True))
        seen = datetime.fromisoformat(result["observedAt"].replace("Z","+00:00"))
        require((result["nodeId"], result["tenantId"], result["recoveryEpoch"]) ==
                (record["node"],record["tenant"],record["epoch"])
                and abs((datetime.now(timezone.utc)-seen).total_seconds())<=5, "wrong heartbeat or clock")
        docker("stop","--timeout","15",cid)
        require(docker("wait",cid)=="0", "unclean shutdown")
        stopped = container()["State"]
        require(stopped["Status"]=="exited" and stopped["Running"] is False and stopped["ExitCode"]==0,
                "trial stop failed")

    try:
        require(docker("volume","create","--driver","local","--label",label,name)==name,"trial volume")
        volume = True
        network = docker("network","create","--driver=bridge","--opt",BRIDGE[0]+"=false",
                         "--opt",BRIDGE[1]+"=false","--label",label,name)
        require(HEX.fullmatch(network),"trial network")
        check_network()
        record = json.loads(helper("generate",token,image,manager,str(local)))
        require(record["token"]==token and len(set(record["pins"]))==2,"trial identity")
        helper(PREFIX+"import-node5",*record["args"],source="input",entry=True)
        helper(PREFIX+"trust-operator",record["operator"],record["node"],"-",source="operator",entry=True)
        check_volume()
        cid = docker("create",*common,"--name",name,"--restart=no","--network",network,
                     "--user=1000:1000","--memory=128m","--cpus=0.5",*mount("/config","config",True),
                     *mount("/state","config/state"),"-p",f"127.0.0.1:{local}:8443",image,*record["command"])
        require(HEX.fullmatch(cid),"trial creation")
        boot("first",0)
        boot("first",0)
        require(helper("rotate",token)=="verified","trial replacement failed")
        boot("second",1)
    finally:
        try:
            try:
                clean_helpers()
            finally:
                if cid and HEX.fullmatch(cid):
                    container()
                    require(docker("rm","-f",cid)==cid,"trial cleanup")
        finally:
            try:
                if network and HEX.fullmatch(network):
                    check_network()
                    require(docker("network","rm",network)==network,"network cleanup")
            finally:
                if volume:
                    check_volume()
                    require(docker("volume","rm",name)==name,"volume cleanup")
    require(not docker("ps","-aq","--no-trunc","--filter","label="+label)
            and inventory(docker,port)==existing and name not in docker("volume","ls","-q").splitlines()
            and VOLUME not in docker("volume","ls","-q").splitlines()
            and name not in docker("network","ls","--format","{{.Name}}").splitlines(),"cleanup differs")
    return round(time.monotonic()-started,2)
