"""Local Desktop rehearsal. No production volumes, signing material or remote connections."""
from datetime import datetime, timedelta, timezone
import http.client
from ipaddress import ip_address
import json
import os
from pathlib import Path
import secrets
import ssl
import sys
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization as ser
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID as EKU

import argparse
import hashlib
import re
import socket
import subprocess
import tempfile
import time

if __name__=="__main__":
    sys.path.insert(0,str(Path.cwd()/"tools"))

from pc5_manager import BASE, PREFIX, VOLUME, engine
from pc5_ready import inventory
from node_transition_approval import HEX, require
from pc5_material import canonical, check, digest, spki


PEM = ser.Encoding.PEM


def private(key):
    return key.private_bytes(PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption())


def generate(node_image, manager, port, token, ROOT):
    require(not list(ROOT.iterdir()), "not an empty disposable volume")
    (ROOT/"probe").write_text(token)
    for sub in ("input", "operator", "peer"):
        (ROOT/sub).mkdir(mode=0o700)
    now = datetime.now(timezone.utc)
    end = now + timedelta(hours=1)
    node = "nod_" + "5"*26
    tenant, epoch = str(uuid4()), str(uuid4())
    uri = f"spiffe://saintvision.ai/tenant/{tenant}/"
    root, issuer, key, peer, operator = [Ed25519PrivateKey.generate() for _ in range(5)]

    def cert(name, subject, authority, parent=None, depth=None, role=None):
        cn = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
        c = (x509.CertificateBuilder().subject_name(cn).issuer_name(parent.subject if parent else cn)
             .public_key(subject.public_key()).serial_number(x509.random_serial_number())
             .not_valid_before(now-timedelta(minutes=1)).not_valid_after(end)
             .add_extension(x509.BasicConstraints(depth is not None, depth), True)
             .add_extension(x509.SubjectKeyIdentifier.from_public_key(subject.public_key()),False)
             .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(authority.public_key()),False))
        if role:
            identity = "node/"+node if role == EKU.SERVER_AUTH else "control-plane"
            c = (c.add_extension(x509.KeyUsage(True,False,False,False,False,False,False,None,None),True)
                 .add_extension(x509.ExtendedKeyUsage([role]),False)
                 .add_extension(x509.SubjectAlternativeName([x509.UniformResourceIdentifier(uri+identity+"/epoch/"+epoch),
                                                            x509.IPAddress(ip_address("127.0.0.1"))]),False))
        else:
            c = c.add_extension(x509.KeyUsage(False,False,False,False,False,True,True,None,None),True)
        return c.sign(authority,None)

    anchor = cert("probe root",root,root,depth=1)
    ca = cert("probe CA",issuer,root,anchor,depth=0)
    client = cert("probe peer",peer,issuer,ca,role=EKU.CLIENT_AUTH)
    chain = ca.public_bytes(PEM)+anchor.public_bytes(PEM)
    (ROOT/"peer/ca.pem").write_bytes(chain)
    (ROOT/"peer/key.pem").write_bytes(private(peer))
    (ROOT/"peer/cert.pem").write_bytes(client.public_bytes(PEM)+ca.public_bytes(PEM))
    (ROOT/"operator/operator.pub").write_bytes(operator.public_key().public_bytes(PEM,ser.PublicFormat.SubjectPublicKeyInfo))
    policy = canonical(dict(nodeId=node,tenantId=tenant,recoveryEpoch=epoch,expiresAt=end.isoformat(),
                            version=1,clientFingerprints=[client.fingerprint(hashes.SHA256()).hex()]))
    signer = Ed25519PrivateKey.generate().public_key()
    args = None
    pins = []
    for index in (0,1):
        if index:
            root,issuer=Ed25519PrivateKey.generate(),Ed25519PrivateKey.generate()
            anchor=cert("new probe root",root,root,depth=1)
            ca=cert("new probe CA",issuer,root,anchor,depth=0)
            chain=ca.public_bytes(PEM)+anchor.public_bytes(PEM)
            client=cert("new probe peer",peer,issuer,ca,role=EKU.CLIENT_AUTH)
            (ROOT/"peer/next-ca.pem").write_bytes(chain)
            (ROOT/"peer/next-cert.pem").write_bytes(client.public_bytes(PEM)+ca.public_bytes(PEM))
            policy=canonical(dict(nodeId=node,tenantId=tenant,recoveryEpoch=epoch,expiresAt=end.isoformat(),
                                  version=2,clientFingerprints=[client.fingerprint(hashes.SHA256()).hex()]))
            (ROOT/"next-policy.json").write_bytes(policy)
        leaf = cert("probe node",key,issuer,ca,role=EKU.SERVER_AUTH)
        pins.append(leaf.fingerprint(hashes.SHA256()).hex())
        row = dict(id=node,leaf=pins[-1],spki=spki(key.public_key()),policy=digest(policy),
                   endpoint="https://127.0.0.1:"+port)
        doc = canonical(dict(tenant=tenant,epoch=epoch,expires=end.isoformat(),members={"node5":row},
                             caDigest=digest(chain),signerSpki=spki(signer)))
        files = {"founding.json":doc,"ca.pem":chain,"node-cert.pem":leaf.public_bytes(PEM),
                 "node-key.pem":private(key),"peer-policy.json":policy,"signer.pub":signer.public_bytes_raw()}
        values = [node,digest(doc),node_image,manager,"lan-test-v1","/probe","-"]
        plan = json.loads(check(files,*values))
        if index==0:
            args = values
            for name, data in files.items():
                (ROOT/"input"/name).write_bytes(data)
        else:
            (ROOT/"replacement.pem").write_bytes(files["node-cert.pem"])
            (ROOT/"replacement.json").write_bytes(doc)
    record = dict(args=args,pins=pins,command=plan["command"],operator=spki(operator.public_key()),tenant=tenant,
                  epoch=epoch,node=node,token=token,next=digest(doc))
    (ROOT/"record").write_bytes(canonical(record))
    (ROOT/"signature").write_bytes(operator.sign(canonical(record)))
    public = ROOT/"public"
    (public/"input").mkdir(parents=True)
    for item in ("signature","probe","record","replacement.json","replacement.pem","next-policy.json"):
        (public/item).write_bytes((ROOT/item).read_bytes())
    (public/"next-ca.pem").write_bytes((ROOT/"peer/next-ca.pem").read_bytes())
    for item in ("founding.json","node-cert.pem","ca.pem","signer.pub","peer-policy.json"):
        (public/"input"/item).write_bytes((ROOT/"input"/item).read_bytes())
    return record


VALIDATOR = """
import json, os, sys
from pathlib import Path
from cryptography.hazmat.primitives import serialization as ser
sys.path.insert(0,"/opt/saintvision/tools")
from pc5_material import canonical, check, spki, verify, require, HEX
ROOT, PUBLIC = Path("/trial"), Path("/public")
os.umask(0o077)
def validate(token, index, change=False):
    record = json.loads((PUBLIC/"record").read_bytes())
    require(record["token"]==token, "wrong trial")
    trust = ROOT/"etc/node-transition-approval"
    pub = ser.load_pem_public_key((trust/"operator.pub").read_bytes())
    require(spki(pub)==record["operator"]==(trust/"operator.spki-sha256").read_text(), "wrong operator")
    pub.verify((PUBLIC/"signature").read_bytes(),canonical(record))
    conf = ROOT/"config"
    files = {name:(PUBLIC/"input"/name).read_bytes() for name in
             ("founding.json","node-cert.pem","peer-policy.json","ca.pem","signer.pub")}
    files["node-key.pem"]=(conf/"node-key.pem").read_bytes()
    args = list(record["args"])
    if index:
        files["founding.json"]=(PUBLIC/"replacement.json").read_bytes()
        files["node-cert.pem"]=(PUBLIC/"replacement.pem").read_bytes()
        args[1]=record["next"]
        files["ca.pem"]=(PUBLIC/"next-ca.pem").read_bytes()
        files["peer-policy.json"]=(PUBLIC/"next-policy.json").read_bytes()
    plan = check(files,*args)
    verify(trust/"create-founding.json",plan,0,0o600)
    verify(conf/"node-key.pem",files["node-key.pem"],1000,0o400)
    for name, src in (("state/peer-policy.json","peer-policy.json"),("client-ca.pem","ca.pem"),
                      ("launch-signer.pub","signer.pub"),("node-cert.pem","node-cert.pem")):
        if change:
            verify(conf/name,(PUBLIC/"input"/src).read_bytes(),0,0o444)
            tmp = (conf/name).with_suffix(".tmp")
            with tmp.open("xb") as f:
                f.write(files[src])
                os.fchmod(f.fileno(),0o444)
                os.fsync(f.fileno())
            os.replace(tmp,conf/name)
            fd = os.open((conf/name).parent,os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        verify(conf/name,files[src],0,0o444)
    print("verified")


action,token=sys.argv[1:]
require(not os.path.lexists("/var/run/docker.sock") and HEX.fullmatch(token), "not isolated")
require((PUBLIC/"probe").read_text()==token and action in ("first","rotate","second"),"wrong trial")
validate(token,int(action!="first"),action=="rotate")
"""


def heartbeat(pin,phase,root,port):
    peer = str(root/"peer")+os.sep
    prefix = peer+"next-" if phase=="second" else peer
    if phase=="second":
        previous=ssl.create_default_context(cafile=peer+"ca.pem")
        previous.load_cert_chain(peer+"cert.pem",peer+"key.pem")
        try:
            http.client.HTTPSConnection("127.0.0.1",port,context=previous,timeout=5).connect()
        except ssl.SSLCertVerificationError:
            pass
        else:
            raise ValueError("retired root accepted")
        stale=ssl.create_default_context(cafile=peer+"next-ca.pem")
        stale.load_cert_chain(peer+"cert.pem",peer+"key.pem")
        denied=http.client.HTTPSConnection("127.0.0.1",port,context=stale,timeout=5)
        try:
            denied.request("POST","/v1/heartbeats",canonical(dict(nonce=secrets.token_hex(32))),
                           {"Content-Type":"application/json"})
            require(denied.getresponse().status in (401,403), "retired client accepted")
        except ssl.SSLError as error:
            require(error.reason in ("TLSV1_ALERT_UNKNOWN_CA","SSLV3_ALERT_BAD_CERTIFICATE",
                                     "TLSV13_ALERT_CERTIFICATE_REQUIRED",
                                     "TLSV1_ALERT_CERTIFICATE_UNKNOWN"),"unexpected TLS failure")
        finally:
            denied.close()
    ctx = ssl.create_default_context(cafile=prefix+"ca.pem")
    ctx.load_cert_chain(prefix+"cert.pem",peer+"key.pem")
    c = http.client.HTTPSConnection("127.0.0.1",port,context=ctx,timeout=5)
    c.connect()
    require(digest(c.sock.getpeercert(binary_form=True))==pin, "wrong live certificate")
    nonce = secrets.token_hex(32)
    c.request("POST","/v1/heartbeats",canonical(dict(nonce=nonce)),{"Content-Type":"application/json"})
    response = c.getresponse()
    body = json.loads(response.read(4097))
    require(response.status==200 and body["nonce"]==nonce,"no authenticated heartbeat")
    c.close()
    return body


LABEL = "ai.saintvision.pc5.disposable"
BRIDGE = ["com.docker.network.bridge.enable_ip_masquerade","com.docker.network.bridge.enable_icc"]



def exercise(docker, manager, image, port, existing, root):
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
    creating = None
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

    def helper(*args, source=None, entry=False):
        check_volume()
        options = ["--network=none","--cap-add=CHOWN","--cap-add=FOWNER","--cap-add=DAC_OVERRIDE"]
        options += mount(BASE if entry else "/trial")
        src = root/(source or "public")
        target = "/input-node5" if entry else "/public"
        options += ["--mount",f"type=bind,source={src},target={target},readonly"]
        if not entry:
            options += ["--entrypoint","/usr/local/bin/python"]
            args = ("-I","-B","-c",VALIDATOR,*args)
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
        result = heartbeat(pin,phase,root,local)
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
        creating = "volume"
        require(docker("volume","create","--driver","local","--label",label,name)==name,"trial volume")
        volume = True
        creating = "network"
        network = docker("network","create","--driver=bridge","--opt",BRIDGE[0]+"=false",
                         "--opt",BRIDGE[1]+"=false","--label",label,name)
        require(HEX.fullmatch(network),"trial network")
        creating = None
        check_network()
        record = generate(image,manager,str(local),token,root)
        require(record["token"]==token and len(set(record["pins"]))==2,"trial identity")
        helper(PREFIX+"import-node5",*record["args"],source="input",entry=True)
        helper(PREFIX+"trust-operator",record["operator"],record["node"],"-",source="operator",entry=True)
        check_volume()
        creating = "container"
        cid = docker("create",*common,"--name",name,"--restart=no","--network",network,
                     "--user=1000:1000","--memory=128m","--cpus=0.5",*mount("/config","config",True),
                     *mount("/state","config/state"),"-p",f"127.0.0.1:{local}:8443",image,*record["command"])
        require(HEX.fullmatch(cid),"trial creation")
        creating = None
        boot("first",0)
        boot("first",0)
        require(helper("rotate",token)=="verified","trial replacement failed")
        boot("second",1)
    finally:
        # A create response can be lost after the daemon committed. Recover by
        # name, then re-inspect by immutable ID and enforce the original label.
        try:
            if creating == "volume":
                volume = True
            elif creating == "network":
                item, = json.loads(docker("network","inspect",name))
                network = item["Id"]
                require(HEX.fullmatch(network),"missing network ID")
            elif creating == "container":
                item, = json.loads(docker("inspect","--type=container",name))
                cid = item["Id"]
                require(HEX.fullmatch(cid),"missing container ID")
            try:
                clean_helpers()
            finally:
                if cid and HEX.fullmatch(cid):
                    container()
                    require(docker("rm","-f",cid)==cid,"trial cleanup")
            if network and HEX.fullmatch(network):
                check_network()
                require(docker("network","rm",network)==network,"network cleanup")
            if volume:
                check_volume()
                require(docker("volume","rm",name)==name,"volume cleanup")
            require(not docker("ps","-aq","--no-trunc","--filter","label="+label)
                    and inventory(docker,port)==existing and name not in docker("volume","ls","-q").splitlines()
                    and VOLUME not in docker("volume","ls","-q").splitlines()
                    and name not in docker("network","ls","--format","{{.Name}}").splitlines(),"cleanup differs")
        except (Exception,KeyboardInterrupt):
            print("PC5_NODE_CLEANUP_UNCONFIRMED",name,file=sys.stderr)
            raise
    return round(time.monotonic()-started,2)

def protect(root):
    require(root.parent==Path.home() and root.is_absolute() and not any(c in str(root) for c in ',\"\r\n'),
            "private profile required")
    if os.name=="nt":
        from node_bootstrap_windows import CHECK
        shell=Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0/powershell.exe"
        subprocess.run([str(shell),"-NoProfile","-NonInteractive","-Command",CHECK],check=True,
                       env=dict(os.environ,SV_CHECK_PATH=str(root),SV_OWNER_ONLY="0"),capture_output=True,
                       creationflags=subprocess.CREATE_NO_WINDOW,timeout=20)


def prove(docker, manager, image, port, existing):
    with tempfile.TemporaryDirectory(prefix="sv-pc5-trial-",dir=Path.home()) as tmp:
        protect(Path(tmp))
        return exercise(docker,manager,image,port,existing,Path(tmp))


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--image",required=True)
    parser.add_argument("--node-image",required=True)
    parser.add_argument("--port",required=True,type=int)
    args=parser.parse_args(sys.argv[1:])
    require(sys.platform=="win32" and args.image!=args.node_image,"Windows Desktop and two approved images required")

    def docker(*args):
        return subprocess.run([*engine(),*args],capture_output=True,check=True,timeout=45,
                              stdin=subprocess.DEVNULL).stdout.decode("utf8").strip()

    existing=inventory(docker,args.port)
    for image in (args.image,args.node_image):
        require(re.fullmatch("sha256:[0-9a-f]{64}",image)
                and docker("image","inspect","-f","{{.Id}}",image)==image,"approved local image required")
    print("RESTART also approves a disposable local node trial after Desktop returns.",flush=True)
    launch = ("import sys,runpy; from pathlib import Path; sys.path.insert(0,str(Path.cwd()/'tools')); "
              "runpy.run_path(str(Path.cwd()/'tools/pc5_volume_check.py'),run_name='__main__')")
    subprocess.run([sys.executable,"-I","-B","-c",launch,"ready",
                    "--image",args.image,"--port",str(args.port)],check=True)
    elapsed=prove(docker,args.image,args.node_image,args.port,existing)
    print("PC5_NODE_PROBE_OK",f"seconds={elapsed:.2f}","mtls=ok restart=manual rotation=ok cleanup=ok")


if __name__=="__main__":
    try:
        main()
    except (Exception,KeyboardInterrupt) as exc:
        print("PC5_NODE_PROBE_FAILED",type(exc).__name__,"Do not found. Check trial cleanup.",file=sys.stderr)
        sys.exit(1)
