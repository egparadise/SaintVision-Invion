"""Read-only, identity-independent writer detection on a Linux source host."""
import ipaddress
import json
import os
from pathlib import Path
import subprocess
import sys

def run(*args):
    return subprocess.check_output(args,text=True,timeout=12,stderr=subprocess.DEVNULL).strip()

def overlap(a,b):
    a=os.path.normpath(a);b=os.path.normpath(b)
    return a==b or a.startswith(b+"/") or b.startswith(a+"/")

def repository(ref):
    name=ref.split("@",1)[0]
    return name.rsplit(":",1)[0] if ":" in name.rsplit("/",1)[-1] else name

def inspect_host(c):
    if not c["images"] or not c["ports"] or not c["volumes"] or not all(type(p) is int and 0<p<65536 for p in c["ports"]):raise ValueError()
    unknown=False
    roots=set(c.get("data_paths",[]))
    def consider(fn):
        nonlocal unknown
        try:return fn()
        except (OSError,ValueError,subprocess.SubprocessError,KeyError,IndexError):unknown=True
    engine=consider(lambda:run("docker","info","-f","{{.ID}}"))
    if engine!=c["engine"]:unknown=True
    for v in c["volumes"]:
        path=consider(lambda:run("docker","volume","inspect","-f","{{.Mountpoint}}",v))
        if path and os.path.isabs(path) and path!="/":roots.add(path)
        else:unknown=True
    def listening(pid="self"):
        for proto in ("tcp","tcp6","udp","udp6"):
            file=f"/proc/{pid}/net/{proto}"
            for line in Path(file).read_text().splitlines()[1:]:
                parts=line.split()
                if ("udp" in file or parts[3]=="0A") and int(parts[1].split(":")[1],16) in c["ports"]:return True
        return False
    if consider(listening):return "active"
    ids=consider(lambda:run("docker","ps","-q","--no-trunc"))
    for cid in (ids or "").split():
        def match():
            template='{{json .State.Pid}}\n{{json .State.Running}}\n{{json .Config.Image}}\n{{json .Image}}\n{{json .Mounts}}\n{{json .NetworkSettings.Ports}}'
            pid,running,ref,img,mounts,ports=map(json.loads,run("docker","inspect","-f",template,cid).splitlines())
            return running and (img in c["images"] or ref in c["images"] or repository(ref) in {repository(s) for s in c["images"]} or
                any(m.get("Name") in c["volumes"] or any(overlap(m["Source"],r) for r in roots) for m in mounts if m.get("Source")) or
                any(int(b["HostPort"]) in c["ports"] for binds in (ports or {}).values() for b in binds or []) or listening(pid))
        if consider(match):return "active"
    namespaces=set()
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():continue
        try:
            namespace=os.readlink(proc/"ns/net")
            if namespace not in namespaces:
                if listening(proc.name):return "active"
                namespaces.add(namespace)
            for fd in [proc/"cwd",*(proc/"fd").iterdir()]:
                try:target=os.readlink(fd).removesuffix(" (deleted)")
                except FileNotFoundError:continue
                if target.startswith("/") and any(overlap(target,r) and (target==r or target.startswith(r+"/")) for r in roots):return "active"
            for line in (proc/"maps").read_text(errors="replace").splitlines():
                fields=line.split(None,5)
                if len(fields)==6 and any(fields[5]==r or fields[5].startswith(r+"/") for r in roots):return "active"
        except (FileNotFoundError,ProcessLookupError):continue
        except OSError:unknown=True
    return "unknown" if unknown else "closed"

if __name__=="__main__":
    try:
        cfg=json.loads(Path(sys.argv[1]).read_text())
        machine=Path("/etc/machine-id").read_text().strip()
        if cfg["machine"]!=machine:raise ValueError()
        print(json.dumps(dict(machine=machine,writer=inspect_host(cfg))))
    except Exception:sys.exit("WRITER_PROBE_UNAVAILABLE")
