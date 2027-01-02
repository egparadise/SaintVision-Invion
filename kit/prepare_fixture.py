"""Disposable stand-ins for the preparation day and S0. Hosted runner only. Every value is synthetic.
The runner (Ubuntu 26.04) is PC3. PC1, PC2 and PC4 are system containers with an engine of their own; PC5 is Linux."""
from hashlib import sha256
from pathlib import Path
import json, os, re, secrets, shlex, subprocess as sp, time
from concurrent.futures import ThreadPoolExecutor

HERE=Path(__file__).resolve().parent
PRODUCT="80fd561f9e2d33ee4403a7ddead01c40c2893c9c"
USERS={"pc1":"trialuser","pc3":"trialcopy","pc4":"trialrestore"}
BASE="systemd systemd-sysv dbus docker.io openssh-server openssh-client sudo procps iproute2 git jq curl openssl ca-certificates gnupg tar gzip findutils util-linux passwd adduser python3"
EXTRA={"pc1":"docker-compose-v2 nftables","pc2":"python3-cryptography","pc4":"perl","pc5":"python3-venv","ubuntu24":""}
RELEASE={"pc1":"24.04","pc2":"26.04","pc4":"24.04","pc5":"24.04","ubuntu24":"24.04"}
ENGINES=("pc1","pc2","pc4")

def need(ok,why):
    if not ok: raise RuntimeError("fixture: "+why)
def cmd(*a,data=None,limit=600,**kw):
    r=sp.run(list(map(str,a)),input=data,text=True,capture_output=True,timeout=limit,**kw)
    if r.returncode:
        last=(r.stderr.strip().splitlines() or [""])[-1]
        last=re.sub(r"(?:\d{1,3}\.){3}\d{1,3}|[0-9a-f]{32,}","#",last)[:160]
        pass
        raise RuntimeError("fixture command")
    return r.stdout.strip()
def docker(*a,**kw): return cmd("docker",*a,**kw)
