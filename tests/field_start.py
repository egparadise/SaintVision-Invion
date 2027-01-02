"""Only the initial deployment and the lab's synthetic measurements are fixtures."""
from base64 import b64encode
import json
import os
from pathlib import Path
import re
import shutil
import subprocess as sp
import sys
import time
import tarfile
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from founding_linux import docker, command, pem, private_pem, canonical, TRUST
from second_live import Servers, run, sha
from handover_second import SITE, LAB, SLOTS, PLANS, wait_for, write, round_command


def limits(linux,env):
    import prepare_server_config as setup
    assert os.getenv("RUNNER_ENVIRONMENT")=="github-hosted" and os.geteuid()==0
    r=linux.r
    worker=setup.WORKER_ROOT+"/"
    key=Ed25519PrivateKey.generate()
    files=linux.initial_worker={"renewal.pem":private_pem(key),
        "worker.json":canonical(dict(tenantId=r.tenant,outputRoot="/var/lib/saintvision/objects",
          tls=dict(ca_file=worker+"w-ca.pem",certificate_file=worker+"w-cert.pem",key_file=worker+"w-key.pem"),
          renewal=dict(policyVersions=["policy-v1"],profileVersions=["training:renewable:2"],keyFiles=[worker+"renewal.pem"]))),
        "w-key.pem":private_pem(linux.keys["control"]),
        "w-cert.pem":pem(linux.bootstrap_leaf)+pem(linux.issuer[1]),
        "w-ca.pem":pem(linux.issuer[1])+pem(linux.root[1])}
    volume=docker("volume","create")
    setup._write_and_verify(volume,"founding-api:trial",files,{"renewal.pem","w-key.pem"},
                            target=setup.WORKER_ROOT,verify=setup.VERIFY_WORKER)
    docker("run","-d","--name","saintvision-worker","--network","founding",
        "--mount",f"type=volume,source={volume},target={setup.WORKER_ROOT},readonly",
        "-v","/var/lib/saintvision/objects:/var/lib/saintvision/objects",
        "-e","INV_RUNTIME_DSN","-e","INV_RECOVERY_EPOCH","-e","INV_WORKER_CONFIG="+worker+"worker.json",
        "founding-api:trial","python","-m","inv.worker",env=env)
    public=r.tmp/"renewal-public.json"
    r.put(public,canonical(dict(renewalPublicKeys=[dict(state="active",publicKey=b64encode(key.public_key().public_bytes_raw()).decode())])))
    f=linux.field=Servers.__new__(Servers)
    f.l=linux
    f.r=r
    f.base=r.tmp/"terminal"
    f.base.mkdir(mode=0o700)
    f.t=time.monotonic()
    f.args=dict(REPO=Path.cwd(),PYTHON_BIN=sys.executable,PRIVATE=r.tmp,APPROVED_SHA=run("git","rev-parse","HEAD"),
                APPROVAL=r.tmp/"final/founding.json",STATE=linux.state)
    params={f"NODE{i}":"4:10737418240"+(":17179869184" if i==5 else "") for i in range(1,6)}
    table=f.block("190c",STEP="table",TABLE_SHA="none",OUT="none",PUBLIC=public,**params)
    pin=re.search(r"TABLE_SHA256 ([a-f0-9]{64})",table)[1]
    parent=SITE/"handover"
    parent.mkdir(mode=0o700)
    made=f.block("190c",STEP="make",TABLE_SHA=pin,OUT=parent/"limits",PUBLIC=public,**params)
    linux.pins=dict(re.findall(r"LIMITS (node[1-5]) ([a-f0-9]{64})",made))
    assert set(linux.pins)==set(SLOTS)
    print("FIELD_LIMITS_READY",flush=True)


def carry(linux):
    from handover_second import BASE
    parent=SITE/"handover"
    answer=linux.field.block(149,OUT=parent/"bundles")
    linux.tars={s:h for h,s in re.findall(r"([a-f0-9]{64})  (node[1-5])\.tar",answer)}
    assert set(linux.tars)==set(SLOTS)
    linux.manager_cfg=dict(managerImage=docker("image","inspect","-f","{{.Id}}","layout-manager:trial"))
    PLANS.mkdir(mode=0o700)
    hosts={}
    linux.ssh=[]
    for i,slot in enumerate(SLOTS[:-1]):
        directory=LAB/slot
        config=directory/"settings/sv-approval"
        write(config/"slot",slot.encode())
        for key in ("bootstrap.pub","bootstrap.spki-sha256"):
            write(config/"issuance"/key,(TRUST/"issuance"/key).read_bytes())
        port=24301+i
        with (directory/"sshd.log").open("wb") as log:
            proc=sp.Popen(["unshare","--mount","--propagation","private","bash","tests/handover_relay_setup.sh",
                           slot,str(port)],stdout=log,stderr=log)
        linux.ssh.append(proc)
        wait_for(directory/"sshd.pid",proc,30)
        write(directory/"known",slot.encode()+b" "+(directory/"host.pub").read_bytes())
        hosts[slot]=dict(host="127.0.0.1",user="sv-relay",alias=slot,port=port,
                         identity=str(LAB/"client"),knownHosts=str(directory/"known"))
    cfg=canonical(dict(nodes=linux.ids,hosts=hosts,generation=1,previous=None,**linux.manager_cfg))
    client=Path.home()/"SaintVisionIssuance"
    client.mkdir(mode=0o700)
    for root in (TRUST,SITE,client):
        write(root/"relay.json",cfg)
    (SITE/"renewal-node5").mkdir(mode=0o700)
    for directory in (TRUST,client):
        (directory/"renewal-node5").mkdir(mode=0o700)
        sp.run(["mount","--bind",SITE/"renewal-node5",directory/"renewal-node5"],check=True)
    round_command("carry")
    print("CARRY_DONE",flush=True)


def created(linux,slot,path):
    root=TRUST if slot=="node5" else SITE if slot=="node3" else LAB/slot/"settings"
    tar=root/"handover/bundles"/(slot+".tar")
    limits=root/"handover/limits"/(slot+".json")
    assert sha(tar)==linux.tars[slot] and sha(limits)==linux.pins[slot]
    source=linux.r.tmp/"source"/slot
    if slot=="node5":
        import pc5_manager
        from pc5_material import FILES
        with tarfile.open(tar) as archive:
            assert {m.name for m in archive if m.isfile()}=={"node5/"+f for f in FILES-{"node-key.pem"}|{"founding.json"}}
            assert sha(linux.field.args["APPROVAL"])==__import__("hashlib").sha256(archive.extractfile("node5/founding.json").read()).hexdigest()
            for m in archive:
                if m.isfile() and m.name!="node5/founding.json":  # the original is taken out on each PC, never given to the manager
                    linux.r.put(source/Path(m.name).name,archive.extractfile(m).read())
        linux.r.put(source/"limits.json",limits.read_bytes())
        command(*pc5_manager.manager(linux.manager_cfg,setup=True),"/opt/saintvision/prepare")
        for name in ("operator.pub","operator.spki-sha256"):
            linux.r.put(path.parent/"etc"/TRUST.name/name,(TRUST/name).read_bytes())
        command(*pc5_manager.manager(linux.manager_cfg,setup=True,source=source),"/opt/saintvision/import-node5",
                linux.ids[slot],sha(linux.field.args["APPROVAL"]),linux.node_image,linux.job_image,
                "lan-test-v1","/probe",linux.pins[slot])
        cid=command(*pc5_manager.manager(linux.manager_cfg),"/opt/saintvision/create-founding").decode()
    else:
        out=linux.field.block(150,SLOT=slot,TAR=tar,TAR_SHA=linux.tars[slot],KEY=source/"node-key.pem",
            ARGV=linux.public/(slot+".argv.json"),IMAGE=linux.node_image,PROFILE="lan-test-v1",
            WORK_IMAGE=linux.job_image,WORK_EXECUTABLE="/probe",LIMITS=limits,LIMITS_SHA=linux.pins[slot],
            TOOLS="/root/approved-tools/tools",PY=sys.executable)
        cid=re.search(r"NODE_CREATED \S+ \S+ ([0-9a-f]{64})",out)[1]
    assert sha(path/"limits.json")==linux.pins[slot]
    return cid
