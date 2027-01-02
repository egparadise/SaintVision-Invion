"""Manage one temporary callback through an already authenticated operator CLI."""
import re, argparse, json, subprocess, sys
from urllib.parse import urlsplit
from pathlib import Path

CALLBACK="http://127.0.0.1:3005/callback"
PC5_CALLBACK="https://127.0.0.1:18443/callback"
CLIENT="sv-portal"

def require(ok):
    if not ok:raise ValueError("unexpected client or redirect list")

def manage(run,action):
    def current():
        rows=json.loads(run(["get","clients","-q","clientId="+CLIENT,"--fields","id,clientId,publicClient,standardFlowEnabled,redirectUris"]))
        require(len(rows)==1)
        row=rows[0]
        require(row["clientId"]==CLIENT and row["publicClient"] is True and row["standardFlowEnabled"] is True)
        uris=row["redirectUris"]
        require(type(uris)==list and len(uris)==len(set(uris)))
        for uri in uris:
            if uri in (CALLBACK, PC5_CALLBACK):continue
            require(PC5_CALLBACK not in uri)
            p=urlsplit(uri)
            require(p.scheme=="https" and p.hostname and p.hostname not in ("localhost","127.0.0.1","::1")
                    and "*" not in uri and not p.username and not p.password and not p.fragment)
        return row["id"],set(uris)
    uid,before=current()
    expected=before.copy()
    if action=="add":expected.add(CALLBACK)
    elif action=="remove":expected.discard(CALLBACK)
    else:require((CALLBACK in before)==(action=="check-on"))
    if expected!=before:
        require(current()==(uid,before))
        run(["update","clients/"+uid,"-f","-"],json.dumps(dict(redirectUris=sorted(expected))))
    require(current()==(uid,expected))
    print("sv-portal", "callback present" if CALLBACK in expected else "callback absent", "verified")

def main():
    p=argparse.ArgumentParser()
    p.add_argument("action",choices=["check-off","check-on","add","remove"])
    p.add_argument("--realm",required=True)
    p.add_argument("--kcadm",type=Path,required=True)
    a=p.parse_args()
    require(a.kcadm.is_absolute() and a.kcadm.is_file() and re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.-]{0,127}",a.realm))
    def run(args,body=None):
        result=subprocess.run([str(a.kcadm),*args,"-r",a.realm],input=body,text=True,capture_output=True,timeout=30)
        require(result.returncode==0)
        return result.stdout
    manage(run,a.action)
if __name__=="__main__":
    try:main()
    except Exception:sys.exit("Client check incomplete. Verify realm and exact redirect list before proceeding.")
