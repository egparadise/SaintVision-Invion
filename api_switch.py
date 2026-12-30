"""Recreate exactly one approved Compose service; preserve both immutable specifications."""
import argparse
import fcntl
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time
import urllib.request

def require(condition):
    if not condition:raise ValueError()
def run(*args,timeout=30):
    return subprocess.check_output(args,timeout=timeout,stderr=subprocess.DEVNULL).strip()
def digest(b):return hashlib.sha256(b).hexdigest()

def compose(c,side,*args,timeout=30):
    return run("docker","compose","--project-directory",c["directory"],"--project-name",c["project"],
               "--env-file",c["env_file"],"-f",c[side]["compose"],*args,timeout=timeout)
def plan(c,side):
    raw=json.loads(compose(c,side,"config","--format","json"))
    service=raw["services"][c["service"]]
    mount=[v for v in service["volumes"] if v["target"]==c[side]["target"]]
    require(len(mount)==1 and mount[0]["type"]=="bind" and mount[0].get("read_only") is True and mount[0]["source"]==c[side]["source"])
    return raw
def plans(c):
    a,b=(plan(c,s) for s in ("old","new"))
    require(c["old"]["target"]!=c["new"]["target"])
    result={}
    for side,raw in (("old",a),("new",b)):
        result[side]=digest(json.dumps(raw,sort_keys=True,separators=(",",":")).encode())
        svc=raw["services"][c["service"]]
        svc["volumes"]=[v for v in svc["volumes"] if v["target"]!=c[side]["target"]]
        key=c.get("path_env")
        if key:
            require(svc["environment"].pop(key)==c[side]["bundle"])
    require(a==b)
    return result

def verify(c,side):
    cid=compose(c,side,"ps","-q",c["service"]).decode()
    require(len(cid.split())==1 and cid)
    def inspect(f):return run("docker","inspect","-f",f,cid).decode()
    require(inspect("{{.State.Running}}")=="true" and inspect("{{.Image}}")==c["image_id"])
    labels=json.loads(inspect("{{json .Config.Labels}}"))
    require(labels["com.docker.compose.project"]==c["project"] and labels["com.docker.compose.service"]==c["service"])
    mounts=[m for m in json.loads(inspect("{{json .Mounts}}")) if m["Destination"]==c[side]["target"]]
    require(len(mounts)==1 and mounts[0]["Type"]=="bind" and mounts[0]["RW"] is False and mounts[0]["Source"]==c[side]["source"])
    raw=run("docker","exec",cid,"cat",c[side]["bundle"])
    require(digest(raw)==c["bundle_sha256"])
    # Site command must perform the protected request and return only this receipt.
    receipt=json.loads(run(*c[side]["probe"],timeout=12))
    require(receipt=={"side":side,"ready":True,"authenticated":True,"bundle":c["bundle_sha256"]}
            and receipt["ready"] is True and receipt["authenticated"] is True)
def recreate(c,side):
    compose(c,side,"up","-d","--no-deps","--no-build","--pull","never","--force-recreate",c["service"],timeout=90)
    deadline=time.monotonic()+c["startup_seconds"]
    while True:
        try:verify(c,side);return
        except Exception:
            if time.monotonic()>=deadline:raise
            time.sleep(1)
def main():
    p=argparse.ArgumentParser()
    p.add_argument("action",choices=("plan","forward","reverse","verify-old","verify-new"))
    p.add_argument("config",type=Path)
    p.add_argument("--approved-config-sha256")
    a=p.parse_args()
    raw=a.config.read_bytes()
    c=json.loads(raw)
    if a.action=="plan":print(json.dumps(plans(c)));return
    require(digest(raw)==a.approved_config_sha256 and plans(c)==c["plans"])
    if a.action.startswith("verify-"):verify(c,a.action[7:]);print("VERIFIED");return
    source,target=("old","new") if a.action=="forward" else ("new","old")
    with open(c["lock"],"a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        verify(c,source)
        require(plans(c)==c["plans"])
        try:recreate(c,target)
        except BaseException:
            try:
                require(plans(c)==c["plans"])
                recreate(c,source)
            except BaseException:
                print("API_RECOVERY_UNVERIFIED",file=sys.stderr);sys.exit(3)
            print("API_CHANGE_FAILED_ORIGINAL_VERIFIED",file=sys.stderr);sys.exit(2)
    print("API_SWITCH_VERIFIED",target)
if __name__=="__main__":
    try:main()
    except Exception:sys.exit("API_PRECHECK_OR_VERIFY_FAILED")

