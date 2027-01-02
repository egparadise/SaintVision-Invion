"""Offline red/green probes. Run once per revision with its package on sys.path."""
import argparse
import contextlib
import datetime
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
from unittest.mock import Mock, patch

parser=argparse.ArgumentParser()
parser.add_argument("package",type=Path)
parser.add_argument("revision",choices=["old","new"])
args=parser.parse_args()
sys.path.insert(0,str(args.package.resolve()))
import backup as b
import restore
import watch
new=args.revision=="new"
def expect(name,observed):
    print(name,"expected_safe=",new,"observed_safe=",observed,flush=True)
    assert observed==new

with tempfile.TemporaryDirectory() as td:
    root=Path(td)
    def start(broken_disk):
        calls=[]
        def command(*argv,**kwargs):
            calls.append(argv)
            if not broken_disk and len(calls)==1:raise ValueError()
        directory=root/("missing" if broken_disk else "existing")
        if not broken_disk:directory.mkdir()
        with patch.object(watch,"eligible",return_value="exited"),patch.object(b,"run",command):
            for _ in range(1 if broken_disk else 2):
                try:
                    if new:watch.locked_control(b,directory,"start")
                    else:watch.start_once(b,directory)
                except (OSError,ValueError):pass
        return len(calls)==(1 if broken_disk else 2)
    expect("first start fails",start(False))
    expect("lost backup disk",start(True))

    source=root/"source";source.mkdir()
    db=source/b.SITE["database_file"];db.parent.mkdir(parents=True,exist_ok=True);db.write_text("a")
    rt=b.Runtime({},"cfg",str(source),str(source),root)
    changed=False
    def inspect(_,fmt):
        if "{{.State.Status}}" in fmt:return "start2 end2 running 1" if changed else "start1 end1 exited 0"
        return "now"
    def worker(*a,**kw):
        global changed
        changed=True
        return Mock(returncode=0,poll=lambda:0)
    with patch.object(b,"inspect",inspect),patch.object(b,"writers",lambda:["fixture"] if changed else []),patch.object(b.sp,"run",return_value=Mock(returncode=1,stdout=b"",stderr=b"")),patch.object(b.sp,"Popen",worker):
        try:rt.copy(b.CLOCK()+5,lambda:False);rejected=False
        except ValueError:rejected=True
    expect("external start during stream",rejected)

    for name in ["cert","key"]:(root/name).touch(mode=0o600)
    rows=[dict(Source=str(root),Destination="/tls",RW=False),dict(Source="demo",Destination="/data",RW=True)]
    def inspect_fixture(name,field):
        if ".Mounts" in field:return json.dumps(rows)
        if "AutoRemove" in field:return "false unless-stopped"
        if ".State.Status" in field:return "exited unless-stopped"
        return "demo"
    def probe(*cmd,**kw):
        if "-w" in cmd:return b"200"
        if "{{.Names}}" in cmd:return (b.OLD+" "+b.SITE["container"]).encode()
        return b"same"
    with patch.dict(b.SITE,tls_mount="/tls",cert_file="cert",key_file="key",endpoints=[]),patch.object(b,"inspect",inspect_fixture),patch.object(b,"run",probe),patch.object(b,"writers",return_value=[b.ID]):
        initial=b.public_probes(dict(api_ready="x",api_container="x",api_jwks_path="x"))
        rows.reverse()
        current=b.public_probes(dict(api_ready="x",api_container="x",api_jwks_path="x"))
        expect("mount order",initial==current)
        rows[0]["RW"]=False
        assert initial!=b.public_probes(dict(api_ready="x",api_container="x",api_jwks_path="x"))

    primary="A"*40;enc="B"*40
    def key_probe(*cmd,**kwargs):
        if "--list-secret-keys" in cmd:return b""
        if "--encrypt" in cmd:raise ValueError("untrusted")
        def row(kind,cap):return ":".join([kind,"u","","","","","", "", "", "", "",cap])
        return ("\n".join([row("pub","c"),"fpr:::::::::"+primary+":",row("sub","e"),"fpr:::::::::"+enc+":"])).encode()
    with patch.object(b,"run",key_probe):
        try:b.check_public_recipient(dict(primary_fpr=primary,enc_fpr=enc,public_key_home="demo"));rejected=False
        except ValueError:rejected=True
    expect("untrusted recipient before stop",rejected)
    if new:
        with patch.object(restore,"physical_disks",return_value={"example"}):
            try:restore.check_key_medium(root,source);rejected=False
            except ValueError:rejected=True
    else:rejected=False
    expect("key on system or backup disk",rejected)
    if new:
        for transport,ok in (("sata",False),("usb",True)):
            with patch.object(restore,"physical_disks",side_effect=[{"8:0"},{"8:1"},{"8:2"}]),patch.object(restore.sp,"check_output",return_value=json.dumps({"blockdevices":[{"rm":False,"tran":transport}]})):
                try:restore.check_key_medium(root,source);accepted=True
                except ValueError:accepted=False
                assert accepted==ok
    if sys.platform=="linux":
        import fcntl
        lock=Path("/run/offline-recovery-control.lock") if new else root/"restart.lock"
        class Unbounded(Exception):pass
        def alarm(*_):raise Unbounded()
        signal.signal(signal.SIGALRM,alarm)
        with lock.open("a") as held,patch.object(watch,"eligible",return_value="exited"):
            fcntl.flock(held,fcntl.LOCK_EX)
            signal.alarm(6)
            try:
                if new:watch.control(b,root,"start")
                else:
                    with watch.lock(root):pass
                bounded=False
            except ValueError:bounded=True
            except Unbounded:bounded=False
            finally:signal.alarm(0)
        expect("suspended lock holder",bounded)

