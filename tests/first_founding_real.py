"""Disposable, real /inv-node, normal package, real PostgreSQL. No generated worker receipts."""
import json
import os
import sys
import secrets
import subprocess
import tarfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import psycopg
from cryptography.hazmat.primitives import serialization as ser
from node_transition_approval import TRUST, digest
from node_founding_approval import canonical
from five_fleet_regular_cycle import RegularCycle, checked_json, publish_json, retain_control_certificate
from five_fleet_stop import publication
from package_normal_renewal import package
sys.path.insert(0,str(Path("fieldtrial").resolve()))
import hosted_s14
import node_fixed_backup as backup
import node_first_release_cli as cli


def archives(linux, doc):
    r = linux.r
    directory = r.tmp / "sealed"
    directory.mkdir(mode=0o700)
    identity = r.tmp / "age.key"
    subprocess.run(["age-keygen","-o",identity], check=True, capture_output=True)
    recipient = subprocess.check_output(["age-keygen","-y",identity]).strip()
    records = {}
    def store(name, command, env=None):
        target = directory / name
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env) as p:
            subprocess.run(["age","-r",recipient,"-o",target], stdin=p.stdout,check=True,capture_output=True)
            assert p.wait()==0
        target.chmod(0o600)
        records[name] = digest(target.read_bytes())
    store("control-db.dump",["pg_dump","-Fc","--no-password"],
          dict(os.environ,PGSERVICEFILE=str(r.tmp/"service.conf"),PGSERVICE="trial"))
    for slot,node in linux.ids.items():
        home = r.tmp / slot
        store(node+"-config.tar",["tar","-C",home,"--exclude=./state","-cf","-","."])
        store(node+"-state.tar",["tar","-C",home/"state","-cf","-","."])
    inv = canonical(dict(purpose=backup.PURPOSE,operation=doc["operation"],tenant=r.tenant,
        epoch=r.epoch,nodes=sorted(linux.ids.values()),previousBatch=doc["planDigest"],
        expires=doc["expires"],beforeTransition=True,backups=records))
    r.put(r.tmp/"inventory",inv)
    r.put(r.tmp/"inventory.sig",r.operator.sign(backup.PURPOSE.encode()+b"\0"+inv))
    r.put(TRUST/"first-release-inventories"/(doc["operation"]+".sha256"),digest(inv).encode())
    secret = secrets.token_hex(32).encode()
    r.put(r.tmp/"approval.pw",secret)
    r.put(r.tmp/"approval.key",r.operator.private_bytes(ser.Encoding.PEM,ser.PrivateFormat.PKCS8,
                                                     ser.BestAvailableEncryption(secret)))


def authorize(linux, doc, cycle, node, commits):
    r=linux.r
    layout=r.tmp/next(s for s,n in linux.ids.items() if n==node)/"transition-layout"
    name=cycle.worker.with_name("node_first_release_cli.py")
    # Local pipes replace the cross-machine SSH transport only. Use the packaged
    # CP process and the real durable issuer, including its final locked sample.
    @contextmanager
    def pipes(args,scope):
        with subprocess.Popen([sys.executable,"-c",
                "import sys;sys.path.insert(0,sys.argv.pop(1));import node_first_release_cli as c;"
                "from types import SimpleNamespace as S;from pathlib import Path as P;"
                "c.serve(S(state=P(sys.argv[1]),batch=P(sys.argv[2]),commits=P(sys.argv[3])))",
                str(name.parent),cycle.state,cycle.bundle,commits],
                stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE) as proc:
            try:
                cli.send_frame(proc.stdin,scope)
                def sample(action="measure"):
                    cli.send_frame(proc.stdin,action)
                    return cli.read_frame(proc.stdout)
                yield sample
                cli.send_frame(proc.stdin,"close")
                assert proc.wait(timeout=5)==0
            finally:
                proc.stdin.close()
                if proc.poll() is None:
                    proc.terminate()
                import re
                for filename, line in re.findall(rb'File ".*?/([a-z_]+.py)", line ([0-9]+)',proc.stderr.read()):
                    print("measure frame", filename, line,flush=True)
    original=cli.observer
    cli.observer=pipes
    output=r.tmp/("permit-"+node)
    try:
        hosted_s14.sign(linux,cycle,node,cli.issue,SimpleNamespace(confirm=backup.CONFIRM,layout=layout/"layout.json",
            layout_signature=layout/"layout.sig",inventory=r.tmp/"inventory",inventory_signature=r.tmp/"inventory.sig",
            backup_directory=r.tmp/"sealed",age_identity=r.tmp/"age.key",operator_key=r.tmp/"approval.key",
            operator_key_password_file=r.tmp/"approval.pw",operation=doc["operation"],node=node,
            batch_digest=digest((cycle.bundle/"batch.json").read_bytes()),output_root=output))
    finally:
        cli.observer=original
    permit,=output.glob("*/permit.json")
    return ["--first-operation",doc["operation"],"--first-batch-manifest",cycle.bundle/"batch.json",
            "--first-release",permit,"--first-release-signature",permit.with_suffix(".sig")]


def run(linux,doc):
    r,home=linux.r,linux.r.tmp
    assert linux.initial and len(linux.ids)==5
    package(Path("baseline").resolve(),home/"regular.tar")
    normal=home/"normal"
    with tarfile.open(home/"regular.tar") as tar:
        tar.extractall(normal,filter="data")
    archives(linux,doc)
    r.mark("encrypted recovery set")
    secret=secrets.token_hex(32).encode()
    r.put(home/"ca.pw",secret)
    r.put(home/"ca.key",linux.issuer[0].private_bytes(ser.Encoding.PEM,ser.PrivateFormat.PKCS8,ser.BestAvailableEncryption(secret)))
    r.put(home/"revoked",b"[]")
    csrs={}
    for slot,node in linux.ids.items():
        csrs[node]=home/(slot+".csr")
        r.put(csrs[node],linux.csrs[slot])
    for number,label in enumerate(["five-renew"],1):
        cycle=RegularCycle(pilot=normal/"tools/lan_pilot.py",worker=normal/"deploy/lan/worker_leaf_rotation.py",
            state=linux.state,worker_roots={n:home/"workers"/s for s,n in linux.ids.items()},
            output=home/("output-"+label),bundle=home/label)
        req=dict(command=label,scenario="founding",tenant=r.tenant,epoch=r.epoch,database=dict(dsn=r.owner))
        args=cycle.preparation_args(csrs,{"ca-key":home/"ca.key","ca-key-password-file":home/"ca.pw",
                                         "ca-chain":linux.state/"ca.pem","revocations":home/"revoked"})
        args[args.index("--safety-window-hours")+1] = 48
        if number == 1:
            args[args.index("--leaf-valid-seconds")+1] = 171000
        cycle.cp("prepare-leaf-rotation-batch",*args)
        r.mark(label+" prepared")
        cycle.preflight()
        for node,root in cycle.workers.items():
            if node==next(iter(cycle.workers)):
                hosted_s14.setup(linux,cycle)
            def install():
                return hosted_s14.install(linux,cycle,node)
            def stage(value):
                receipt=cycle.output/"installed"/(node+".json")
                publish_json(receipt,value)
                cycle.cp("stage-leaf-rotation-batch","--bundle",cycle.bundle,"--node-receipt",receipt)
            publication(cycle,req,node,"install",install,stage)
        r.mark(label+" five installed")
        commits=cycle.output/"commits"
        retain_control_certificate(linux.state,home/"retired-control")
        cycle.cp("commit-leaf-rotation-batch","--bundle",cycle.bundle,"--output",commits)
        r.mark(label+" switched")
        receipts=[]
        for node,root in cycle.workers.items():
            flags=authorize(linux,doc,cycle,node,commits) if number==1 else []
            target=cycle.bundle/"nodes"/node
            def finalize(*extra):
                return checked_json(cycle.worker,"finalize","--worker-root",root,"--bundle",target,
                                    "--commit-receipt",commits/(node+".json"),*flags,*extra)
            publication(cycle,req,node,"finalize",finalize,lambda result:result)
            assert (root/"first-fixed-finalized.json").is_file()
            proof=checked_json(cycle.worker,"attest-finalized","--worker-root",root,"--bundle",target)
            receipt=cycle.output/"settled"/(node+".json")
            publish_json(receipt,proof)
            receipts.extend(["--finalized-receipt",receipt])
        cycle.cp("retire-leaf-rotation-batch","--bundle",cycle.bundle,*receipts)
        with psycopg.connect(r.owner) as db:
            assert db.execute("""SELECT channel_version,count(DISTINCT node_id) FROM sv_transition.closed_node_steps
                WHERE operation=%s GROUP BY 1 ORDER BY 1""",(doc["operation"],)).fetchall()==[(i,5) for i in range(1,number+2)]
        r.mark(label+" five finalized and retired")
