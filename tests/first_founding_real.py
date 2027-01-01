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
        cli.issue(SimpleNamespace(confirm=backup.CONFIRM,layout=layout/"layout.json",
            layout_signature=layout/"layout.sig",inventory=r.tmp/"inventory",inventory_signature=r.tmp/"inventory.sig",
            backup_directory=r.tmp/"sealed",age_identity=r.tmp/"age.key",operator_key=r.tmp/"approval.key",
            operator_key_password_file=r.tmp/"approval.pw",operation=doc["operation"],node=node,
            batch_digest=digest((cycle.bundle/"batch.json").read_bytes()),output_root=output))
    finally:
        cli.observer=original
    permit,=output.glob("*/permit.json")
    return ["--first-operation",doc["operation"],"--first-batch-manifest",cycle.bundle/"batch.json",
            "--first-release",permit,"--first-release-signature",permit.with_suffix(".sig")]


def split(linux,cycle,csrs,number,secret):
    from concurrent.futures import ThreadPoolExecutor
    from unittest.mock import patch
    import importlib.util
    import time
    import node_renewal_exchange as exchange
    import node_offline_renewal as renewal
    r=linux.r
    spec=importlib.util.spec_from_file_location("real_pilot",cycle.pilot)
    pilot=importlib.util.module_from_spec(spec)
    sys.modules[spec.name]=pilot
    spec.loader.exec_module(pilot)
    state=pilot.load(cycle.state)
    active=sorted(pilot.active_configured_nodes(state),key=lambda n:n["nodeId"])
    args=SimpleNamespace(state=cycle.state,ca_chain=cycle.state/"ca.pem",revocations=r.tmp/"revoked",
                         safety_window_hours=168,leaf_valid_seconds=[258900,345600,518100][number-1],
                         overlap_seconds=14400)
    with psycopg.connect(state["adminDSN"]) as locked:
        ca,expected=exchange.capture(pilot,args,state,active,csrs,locked)
        if number==2:
            def contender():
                return subprocess.run([sys.executable,"-c",
                    "import sys;from pathlib import Path;import psycopg;import lan_pilot as p\n"
                    "s=Path(sys.argv[1])\n"
                    "try: p._finalized_predecessor(s,p.load(s),p._load_batch_journal(s))\n"
                    "except psycopg.errors.LockNotAvailable: sys.exit(42)\n",
                    cycle.state],cwd=cycle.pilot.parent,capture_output=True,timeout=12)
            with ThreadPoolExecutor(max_workers=1) as pool, psycopg.connect(r.owner,autocommit=True) as monitor:
                start=time.monotonic()
                waiting=pool.submit(contender)
                observed=False
                while not waiting.done() and time.monotonic()-start < 10:
                    if monitor.execute("""SELECT EXISTS(SELECT FROM pg_stat_activity
                        WHERE datname=current_database() AND %s=ANY(pg_blocking_pids(pid))
                        AND query LIKE '%%node_channels%%FOR UPDATE%%')""",
                        (locked.info.backend_pid,)).fetchone()[0]:
                        observed=True
                        break
                    time.sleep(.05)
                result=waiting.result(timeout=13)
                if result.returncode!=42:
                    import re
                    print("probe frames",re.findall(rb'File ".*?/([a-z_]+.py)", line ([0-9]+)',result.stderr))
                assert result.returncode==42 and observed
                r.mark("pg_blocking_pids confirmed separate predecessor timed out %.2fs"%(time.monotonic()-start))
    loc=TRUST/"issuance"/"regular"/r.tenant
    loc.mkdir(mode=0o700,parents=True,exist_ok=True)
    r.put(loc/"ca.pem",ca)
    r.put(loc/"current.sha256",renewal.inventory(expected).encode())
    key=r.tmp/"owner-renew.key"
    if number==1:
        r.put(key,r.bootstrap.private_bytes(ser.Encoding.PEM,ser.PrivateFormat.PKCS8,ser.BestAvailableEncryption(secret)))
    request=cycle.output/"request.json"
    def inputs():
        from copy import copy
        sample=copy(cycle)
        sample.output=cycle.output/secrets.token_hex(8)
        folder,nonce=sample.floors()
        return ["--request",request,"--ca-chain",args.ca_chain,"--revocations",args.revocations,
                "--peer-floor-observations",folder,"--peer-floor-nonce",nonce,
                "--safety-window-hours",args.safety_window_hours,"--leaf-valid-seconds",args.leaf_valid_seconds,
                *[v for file in csrs.values() for v in ("--csr",file)]]
    cycle.cp("request-leaf-renewal",*inputs())
    raw=request.read_bytes()
    with patch.object(sys,"stdin",SimpleNamespace(isatty=lambda:True)),patch("getpass.getpass",return_value=secret.decode()),patch("builtins.input",return_value=digest(raw)):
        proof=renewal.confirm(TRUST,raw,key)
        answer=renewal.authorize(TRUST,raw,proof,r.tmp/"ca.key")
    response=cycle.output/"response.json"
    approval=cycle.output/"approval.json"
    r.put(response,answer)
    r.put(approval,proof)
    for retry in range(2):
        cycle.cp("import-leaf-renewal",*inputs(),"--approval",approval,"--response",response,"--output",cycle.bundle)
        if not retry:
            first=(cycle.bundle/"batch.json").read_bytes()
        assert first==(cycle.bundle/"batch.json").read_bytes()
    r.mark(cycle.bundle.name+" split import and retry")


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
    for number,label in enumerate(["five-renew","five-rerenew","five-third"],1):
        cycle=RegularCycle(pilot=normal/"tools/lan_pilot.py",worker=normal/"deploy/lan/worker_leaf_rotation.py",
            state=linux.state,worker_roots={n:home/"workers"/s for s,n in linux.ids.items()},
            output=home/("output-"+label),bundle=home/label)
        req=dict(command=label,scenario="founding",tenant=r.tenant,epoch=r.epoch,database=dict(dsn=r.owner))
        if number==3:
            req["command"]="five-rerenew"
            cycle.previous_bundle=home/"five-rerenew"
        split(linux,cycle,csrs,number,secret)
        r.mark(label+" prepared")
        cycle.preflight()
        for node,root in cycle.workers.items():
            permit=cycle.install_check(node)
            def install(*extra):
                return checked_json(cycle.worker,"install","--worker-root",root,
                       "--bundle",cycle.bundle/"nodes"/node,"--fleet-check",permit,*extra)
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
