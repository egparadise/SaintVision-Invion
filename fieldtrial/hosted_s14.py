"""Disposable test runner only. Never installed on a field host."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
import json
import os
import shlex
import sys
import time

import s14
import node_bootstrap_windows as windows
import node_writer_evidence as writer
from node_transition_approval import TRUST, digest, secure


def setup(linux, cycle):
    assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted" and os.environ["GITHUB_ACTIONS"] == "true"
    r = linux.r
    home = r.tmp/"pc5"
    base = Path("/root/relay")
    assert secure.__name__=="secure"
    # Print remote stack locations, never the SSH configuration or private data.
    import re
    import subprocess
    run=s14.run
    def diagnostic(*a,**kw):
        try:
            return run(*a,**kw)
        except subprocess.CalledProcessError as exc:
            print("endpoint exit",exc.returncode,re.findall(rb'File ".*?/([a-z_]+.py)", line ([0-9]+)',exc.stderr))
            for line in exc.stderr.splitlines():
                if re.fullmatch(rb"refused [A-Za-z]+|STOP [A-Za-z]+.*",line):
                    print(line.split()[:2])
            raise ValueError("remote endpoint failed") from None
    s14.run=diagnostic
    known = base/"known"
    r.put(known, b"trial "+(base/"server.pub").read_bytes())
    site = dict(host="127.0.0.1", user="root", port=22444, alias="trial", knownHosts=str(known), identity=str(base/"client"))
    r.put(home/"relay.json", json.dumps(dict(nodes=linux.ids,hosts={s:site for s in s14.relay.SLOTS[:-1]})).encode())
    for name in ("operator.pub","operator.spki-sha256"):
        r.put(home/writer.OPERATOR/name,(TRUST/name).read_bytes())
    r.put(home/writer.OPERATOR/"operator.pk8",(r.tmp/"approval.key").read_bytes())
    diagnostic_script=Path(__file__).with_name("diagnose_s14.py")
    for path, script, args in [(s14.release.ENTRY, s14.release.__file__, []),
                               (s14.ISSUE, diagnostic_script, ["check"]), (s14.INSTALL, diagnostic_script, ["install"])]:
        p=Path(path)
        p.write_text("#!/bin/sh\nexport PYTHONPATH="+shlex.quote(os.environ["PYTHONPATH"])+"\nexec "+
                     shlex.join([sys.executable,str(script),*args])+' "$@"\n')
        p.chmod(0o700)
    # Copy to a protected installation. Use this package in both commands.
    import shutil
    shutil.copytree(cycle.pilot.parents[1],base/"normal")
    batch=digest((cycle.bundle/"batch.json").read_bytes())
    for slot,node in linux.ids.items():
        plan=dict(slot=slot,node=node,batch=batch,bundle=str(cycle.bundle),state=str(cycle.state),
                  checked=str(cycle.output/"fleet-checked.json"))
        plan["worker-root"]=str(cycle.workers[node])
        for role in ("check","install"):
            r.put(s14.ROOT/batch/slot/role/"plan.json",json.dumps(plan).encode())


def install(linux,cycle,node):
    slot=next(s for s,n in linux.ids.items() if n==node)
    batch=digest((cycle.bundle/"batch.json").read_bytes())
    home=linux.r.tmp/"pc5"
    start=time.monotonic()
    if slot=="node5":
        # Only the public PC3 call and actual worker here. Docker Desktop is a separate trial.
        from five_fleet_regular_cycle import checked_json
        cmd=s14.relay.routes(s14.relay.decode(s14.read(home/"relay.json")))["node3"]
        raw=s14.run([*cmd[:-1],s14.ISSUE,slot,batch,node])
        check=cycle.output/"fleet-check.json"
        linux.r.put(check,s14.permit(raw))
        result=checked_json(cycle.worker,"install","--worker-root",cycle.workers[node],
                            "--bundle",cycle.bundle/"nodes"/node,"--fleet-check",check)
    else:
        s14.client(home,"install",slot,batch)
        result=json.loads(s14.read(s14.ROOT/batch/slot/"install"/"installed.json"))
    took=time.monotonic()-start
    print("S14_CLOCK install",slot,round(took,3),"Linux worker",flush=True)
    assert took < 60
    return result


def sign(linux, cycle, node, issue, args):
    slot=next(s for s,n in linux.ids.items() if n==node)
    home=linux.r.tmp/"pc5"
    folder=s14.release.EXCHANGE
    args.sign_exchange=folder
    previous=set(folder.glob("*/request.json"))
    start=time.monotonic()
    with ThreadPoolExecutor(max_workers=1) as pool:
        task=pool.submit(issue,args)
        while not (fresh:=set(folder.glob("*/request.json"))-previous):
            if task.done():
                task.result()
                raise AssertionError("no request")
            assert time.monotonic()-start<90
            time.sleep(.05)
        source,=fresh
        try:
            with patch.object(windows,"TRUST",home), patch.object(windows,"secure",lambda p,**kw:secure(p)), patch.object(writer,"password",lambda:(linux.r.tmp/"approval.pw").read_bytes()), patch("builtins.input",return_value="SIGN"):
                s14.client(home,"sign",slot,args.batch_digest,digest(source.read_bytes()))
        except Exception:
            source.with_name("response.json").write_bytes(b"{}")
            raise
        task.result(timeout=120)
    took=time.monotonic()-start
    print("S14_CLOCK sign",slot,round(took,3),"synthetic operator",flush=True)
    assert took<300
