"""Single Linux witness. Each mark must execute its reviewed evidence probe first."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ORDERS={"forward":["S","A","B","T0","L"],"return":["abort","target-fenced","source-up","login"]}
def mark(config,ledger,route,stage,pin):
    raw=config.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=pin:raise ValueError()
    c=json.loads(raw)
    with ledger.open("a+") as f:
        fcntl.flock(f,fcntl.LOCK_EX)
        f.seek(0)
        rows=[json.loads(line) for line in f]
        prior=[r for r in rows if r["route"]==route]
        boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        order=ORDERS[route]
        if [r["stage"] for r in prior]+[stage]!=order[:len(prior)+1] or any(r["pin"]!=pin or r["boot"]!=boot for r in rows):
            raise ValueError()
        now=lambda:time.clock_gettime_ns(time.CLOCK_BOOTTIME)
        start=now()
        receipt=json.loads(subprocess.check_output(c["probes"][stage],timeout=c["probe_seconds"],stderr=subprocess.DEVNULL))
        if receipt.get("generation")!=c["generation"] or receipt.get("stage")!=stage or receipt["verified"] is not True:raise ValueError()
        tick=start if not prior else now()
        row=dict(route=route,stage=stage,boot=boot,pin=pin,tick=tick)
        if prior:
            row["interval_seconds"]=(tick-prior[-1]["tick"])/1e9
            row["elapsed_seconds"]=(tick-prior[0]["tick"])/1e9
        f.write(json.dumps(row)+"\n");f.flush();os.fsync(f.fileno())
        print(json.dumps(row))
if __name__=="__main__":
    try:mark(Path(sys.argv[1]),Path(sys.argv[2]),*sys.argv[3:])
    except Exception:sys.exit("REHEARSAL_STAGE_UNVERIFIED")

