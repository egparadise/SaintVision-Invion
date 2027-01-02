"""First renewal transport. The PC5 client function runs on Linux, as does the fixed manager."""
import json
import os
from pathlib import Path
import re
import signal
import subprocess as sp
import sys
from five_fleet_regular_cycle import checked_json, retain_control_certificate
from four_live import LAB, wait_for
from handover_second import SITE, SLOTS
from field_round import distribute, step
from pg_founding_handover import clean, sha, BLOCKS


def complete(linux,cycle,doc,authorize):
    checked=distribute(linux,cycle)
    batch=checked.parent.name
    args=dict(NORMAL=cycle.pilot.parents[1],STATE=cycle.state,BUNDLE=cycle.bundle)
    central=SITE/"s14-files"/batch
    commits=central/"commits"
    relay=step(linux,"first",batch)
    try:
        for slot in SLOTS:
            result=sp.run([sys.executable,"-B","-c",
                "from fieldtrial.s14 import client;from pathlib import Path;import sys;"
                "client(Path.home()/'SaintVisionIssuance','install',*sys.argv[1:])",slot,batch],
                cwd="/root/pc5copy",env=clean(),capture_output=True,timeout=340)
            if result.returncode:
                raise RuntimeError("S14 install",slot,re.findall(rb"[A-Za-z]+Error: [a-zA-Z ]+",result.stderr)[-3:])
            receipt=central/"receipts"/(slot+".json")
            wait_for(receipt,relay,100)
            assert json.loads(receipt.read_bytes())["nodeId"]==linux.ids[slot]
            if slot=="node5":
                assert sha(receipt)==sha(SITE/"renewal-node5"/batch/"results/install.json")
            else:
                assert ("Receipt SHA256 "+sha(receipt)).encode() in result.stdout
            out=linux.svc.block(140,**args,BATCH=batch,SLOT=slot)
            assert sha(receipt) in out and re.search(r'"staged":\s*true',out)
            print("FIRST_STAGED",slot,flush=True)
        retain_control_certificate(linux.state,linux.r.tmp/"retired-control")
        out=linux.svc.block(141,**args,COMMITS=commits)
        assert re.search(r'"committed":\s*true',out)
        linux.permits=LAB/"node4/settings/s14-files"/batch/"permits"
        linux.permits.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        for slot in SLOTS:
            node=linux.ids[slot]
            root=SITE if slot=="node3" else LAB/slot/"settings"
            location=root/"s14-files"/batch/"finalize" if slot!="node5" else SITE/"renewal-node5"/batch/"finalize"
            commit=location/"commit-receipt.json"
            wait_for(commit,relay,100)
            assert sha(commit)==sha(commits/(node+".json"))
            flags=authorize(linux,doc,cycle,node,commits)
            name="first-release" if slot=="node5" else "permit"
            proof=location/(name+".json")
            sig=location/(name+".sig")
            wait_for(sig,relay,100)
            assert sha(proof)==sha(flags[-3]) and sha(sig)==sha(flags[-1])
            if slot=="node5":
                shell=(BLOCKS/"NB-173.ps1").read_text()
                values=dict(python=sys.executable,repo="/root/pc5copy",step="finalize",batch=batch,nonce="-")
                raw=re.sub(r"(?m)^\$(\w+) = '<.*>'$",lambda m:"$"+m[1]+" = '"+values[m[1]]+"'",shell)
                source=linux.r.tmp/"finalize.ps1"
                linux.r.put(source,raw.encode())
                result=sp.run(["pwsh","-NoProfile","-File",source],env=dict(clean(),USERPROFILE=str(Path.home())),
                              capture_output=True,timeout=300)
                assert result.returncode==0 and b"PC5_RENEWAL_STEP_OK finalize" in result.stdout
            else:
                bundle=cycle.bundle if slot=="node3" else root/"renewal-bundle"/batch
                assert sha(bundle/"batch.json")==batch
                if slot=="node3":
                    assert not (SITE/"renewal-bundle"/batch).exists()
                out=linux.svc.block("142c",namespace=linux.ssh[SLOTS.index(slot)],
                    NORMAL=args["NORMAL"],PY=sys.executable,ROOT=linux.workers[slot],THIS_NODE=node,
                    BATCH=batch,OPERATION=doc["operation"])
                assert "저장: " in out
                print("NB142C_OK",slot,"original" if slot=="node3" else "carried",flush=True)
            assert (linux.workers[slot]/"first-fixed-finalized.json").is_file()
            print("FIRST_FINALIZED",slot,flush=True)
        output,_=relay.communicate(timeout=120)
        assert relay.returncode==0 and b"FIRST FILES DONE." in output and b"ROUND_STEP_OK first" in output
        for slot in SLOTS:
            assert json.loads((central/"proofs"/(slot+".json")).read_bytes())["nodeId"]==linux.ids[slot]
        print("FIELD_174 first",flush=True)
        linux.svc.block(144,**args,PROOFS=central/"proofs")
    finally:
        if relay.poll() is None:
            os.killpg(relay.pid,signal.SIGTERM)
            relay.wait(timeout=10)
