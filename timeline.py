"""Independent Linux observer brackets stop and first confirmed client login using one clock."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import subprocess
import time

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("operation",choices=["start","login"])
    parser.add_argument("config",type=Path)
    args=parser.parse_args()
    c=json.loads(args.config.read_text())
    path=Path(c["ledger"])
    with path.open("a+") as fd:
        fcntl.flock(fd,fcntl.LOCK_EX)
        fd.seek(0)
        entries=[json.loads(l) for l in fd if l.strip()]
        previous=[e for e in entries if e["transaction"]==c["transaction"]]
        boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        if args.operation=="start" and previous:raise ValueError("duplicate start")
        if args.operation=="login":
            if len(previous)!=1 or previous[0]["boot"]!=boot or previous[0]["operation"]!="start":raise ValueError("clock discontinuity")
            reply=subprocess.check_output(c["fresh_login_probe"],timeout=60)
            fact=json.loads(reply)
            if fact!={"transaction":c["transaction"],"newLogin":True,"protectedApi":True} or any(fact[k] is not True for k in ("newLogin","protectedApi")):raise ValueError("login unverified")
        now=time.clock_gettime_ns(time.CLOCK_BOOTTIME)
        event=dict(operation=args.operation,transaction=c["transaction"],boot=boot,ticks=now,utc_ns=time.time_ns())
        if previous:event["interruption_upper_bound_ns"]=now-previous[0]["ticks"]
        fd.write(json.dumps(event)+"\n");fd.flush();os.fsync(fd.fileno())
        print(json.dumps(event))
if __name__=="__main__":main()

