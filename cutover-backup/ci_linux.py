"""Disposable Ubuntu runner only; real Docker, GPG, read-only mounts and systemd."""
import datetime as dt
import json
import os
from pathlib import Path
import subprocess as sp
import sys
import tempfile
import time

here=Path(__file__).resolve().parent
root=Path(tempfile.mkdtemp())
cfg=root/"config.json"
def shell(*args):
    return sp.check_output(list(map(str,args)),text=True).strip()
def write(p,obj):
    p.write_text(json.dumps(obj))
def assert_run(action,success=True):
    cmd=["unshare","--mount","--propagation","private",sys.executable,str(here/"cutover.py"),action,str(cfg)]
    r=sp.run(cmd,timeout=120)
    assert (r.returncode==0)==success,(action,r.returncode)
def readstate():
    return json.loads((root/"ownership.json").read_text())
def command(name):
    return [sys.executable,str(here/"ci_probe.py"),str(root),name]
key=root/"keys"
key.mkdir(mode=0o700)
shell("gpg","--homedir",key,"--batch","--passphrase","","--quick-gen-key","Fixture <fixture@example.invalid>","rsa2048","cert","1d")
def fps():
    return [line.split(":")[9] for line in shell("gpg","--homedir",key,"--with-colons","--with-subkey-fingerprint","--list-keys").splitlines() if line.startswith("fpr:")]
# r7 requires recipient expiry > 24h
shell("gpg","--homedir",key,"--batch","--yes","--passphrase","","--quick-set-expire",fps()[0],"3d")
shell("gpg","--homedir",key,"--batch","--passphrase","","--quick-add-key",fps()[0],"rsa2048","encrypt","3d")
pub=root/"public";pub.mkdir(mode=0o700)
keydata=sp.check_output(["gpg","--homedir",key,"--export"])
sp.run(["gpg","--homedir",pub,"--import"],input=keydata,check=True)
sp.run(["gpg","--homedir",pub,"--import-ownertrust"],input=(fps()[0]+":6:\n").encode(),check=True)
out=root/"archives";out.mkdir(mode=0o700)
tx="fixture"
engine_id=shell("docker","info","-f","{{.ID}}")
shell("docker","pull","alpine:3.21")
def docker_role(name):
    vol=shell("docker","volume","create","test-"+name)
    cid=shell("docker","run","-d","-v",vol+":/data","alpine:3.21","sh","-c","echo test >/data/fixture.db; trap 'exit 0' TERM; while :; do sleep 0.1; done")
    if name!="source":shell("docker","stop",cid)
    return dict(engine=engine_id,volume=vol,containers=[cid],machine="fixture")
archive=docker_role("archive");source=docker_role("source");target=docker_role("target")
write(root/"target.json",target)
unit="cutover-fixture-disabled.service"
shell("systemctl","mask",unit)
for name,role in [("archive",archive),("source",source)]:
    role["machine"]=Path("/etc/machine-id").read_text().strip()
    conf=root/(name+"-launcher.json")
    write(conf,dict(machine=role["machine"],transaction=tx,units=[unit],other_launchers_probe=command("launchers")))
    # Use the real volume and an unused port; the Alpine fixture image is shared with non-writers.
    writer_conf=root/(name+"-writer.json")
    write(writer_conf,dict(engine=engine_id,machine=role["machine"],images=["fixture/login-specific"],ports=[48329],volumes=[role["volume"]]))
    role["writer_probe"]=[sys.executable,str(here/"writer_probe.py"),str(writer_conf)]
    role["launcher_probe"]=[sys.executable,str(here/"launcher_probe.py"),str(conf)]
archive["probe"]=command("inventory")
now=dt.datetime.now(dt.timezone.utc)
approval=root/"approval.json"
write(approval,dict(window_start=(now-dt.timedelta(hours=1)).isoformat(),window_end=(now+dt.timedelta(hours=2)).isoformat(),operator="fixture",cipher_medium="a",key_medium="b",key_custodian="fixture",public_key_home=str(pub),primary_fpr=fps()[0],enc_fpr=fps()[1],ca="fixture",api_ready="https://example.invalid",api_container="fixture",api_jwks_path="/fixture",backup_dir=str(out),offline_drill_record="fixture",startup_reserve_evidence="fixture"))
timer="cutover-fixture-alarm.timer"
conf=dict(state_dir=str(root),transaction=tx,abort_utc=time.time()+3200,warning_seconds=30,source=source,archive=archive,active=source["containers"][0],site=dict(database_file="fixture.db",jwks="/fixture",endpoints=[["example.invalid",443]]),target_machine="target",target_probe=command("target"),candidate_probe=command("candidate"),return_probe=command("login"),notify_owner=command("notify"),alarm_timer=timer,approval=str(approval))
from cutover import tool_digest
conf["accepted_tool"]=tool_digest()
write(cfg,conf)
Path("/etc/systemd/system/"+timer).write_text("[Timer]\nOnCalendar=minutely\nPersistent=yes\n[Install]\nWantedBy=timers.target\n")
Path("/etc/systemd/system/"+timer.replace(".timer",".service")).write_text("[Service]\nType=oneshot\nExecStart="+sys.executable+" "+str(here/"cutover.py")+" alarm "+str(cfg)+"\n")
shell("systemctl","daemon-reload");shell("systemctl","enable","--now",timer)
src=conf["active"]
def reset():
    (root/"ownership.json").unlink(missing_ok=True)
    for p in root.glob("fail-*"):p.unlink()
    if shell("docker","inspect","-f","{{.State.Running}}",src)!="true":shell("docker","start",src)
for i in range(20):
    reset()
    t=time.monotonic()
    assert_run("prepare")
    state=readstate();assert state["phase"]=="backed_up"
    data=out/state["stage"]/"data.tar.gpg"
    import hashlib
    assert hashlib.sha256(sp.check_output(["gpg","--homedir",key,"--batch","--decrypt",str(data)])).hexdigest()==state["plain"]
    assert_run("return");assert readstate()["phase"]=="returned"
    print("REPEAT",i+1,"prepare_to_return_seconds",round(time.monotonic()-t,3),flush=True)
reset();(root/"fail-target").touch();assert_run("prepare",False)
reset();shell("docker","start",archive["containers"][0]);assert_run("prepare",False);shell("docker","stop",archive["containers"][0])
reset();shell("docker","update","--restart=always",target["containers"][0]);assert_run("prepare",False);shell("docker","update","--restart=no",target["containers"][0])
reset()
volpath=Path(shell("docker","volume","inspect","-f","{{.Mountpoint}}",source["volume"]))
(volpath/"x.lock.db").touch();assert_run("prepare",False)
assert readstate()["phase"]=="backup_failed";(volpath/"x.lock.db").unlink()
(root/"fail-target").touch();assert_run("return",False)
(root/"fail-target").unlink();assert_run("return")
reset();assert_run("prepare");shell("systemctl","restart","docker")
assert shell("docker","inspect","-f","{{.State.Status}}",src)=="exited"
(root/"fail-candidate").touch();assert_run("grant",False);(root/"fail-candidate").unlink()
(root/"published").touch();assert_run("return",False);(root/"published").unlink()
receipt=out/readstate()["stage"]/"backup-receipt.json"
original=receipt.read_bytes(); receipt.write_text('{"purpose":"aggregate"}');assert_run("grant",False);receipt.write_bytes(original)
assert_run("grant");(root/"fail-target").touch();assert_run("return",False);(root/"fail-target").unlink()
def attempt(data):
    return sp.run([sys.executable,str(here/"cutover.py"),"attempt",str(cfg)],input=data,text=True).returncode
assert attempt("aggregate-v7")!=0
binding=" ".join([tx,tool_digest(),readstate()["cipher"]])
shell("docker","start",archive["containers"][0]);assert attempt(binding)!=0
shell("docker","stop",archive["containers"][0]);assert attempt(binding)!=0
# Restarted-and-stopped legacy changes its identity; abandon and create a fresh generation.
assert_run("return");reset();assert_run("prepare");assert_run("grant")
binding=" ".join([tx,tool_digest(),readstate()["cipher"]]);assert attempt(binding)==0
def bound(action):
    return sp.run([sys.executable,str(here/"cutover.py"),action,str(cfg)],input=binding,text=True).returncode
assert bound("abandon")!=0
(root/"unopened-failed").touch()
assert bound("abandon")==0;assert_run("return")
returned=sp.run([sys.executable,str(here/"cutover.py"),"abandon",str(cfg)],input=binding,text=True,capture_output=True,check=True)
assert returned.stdout.strip()=="CUTOVER_PHASE returned" and readstate()["phase"]=="returned"
print("R13_ALREADY_RETURNED_READ_ONLY_PASS",flush=True)
(root/"unopened-failed").unlink()
reset();assert_run("prepare");assert_run("grant")
binding=" ".join([tx,tool_digest(),readstate()["cipher"]]);assert attempt(binding)==0
assert_run("failure");assert bound("reconcile")==0
assert_run("return",False)
print("R12_PREOPEN_ABORT_AND_POSTOPEN_RECONCILE_PASS",flush=True)
def reconcile(arg):
    return sp.run([sys.executable,str(here/"cutover.py"),"reconcile",str(cfg)],input=arg,text=True).returncode
assert reconcile("wrong")!=0
assert reconcile(binding)==0
assert readstate()["phase"]=="published"
print("R12_ACK_LOST_WITNESS_RECONCILED",flush=True)
def watch():
    return sp.check_output([sys.executable,str(here/"cutover.py"),"watch",str(cfg)],input=binding,text=True).strip()
assert watch()=="CUTOVER_WATCH closed"
shell("docker","start",src);assert watch()=="CUTOVER_WATCH active";assert reconcile(binding)!=0;assert_run("alarm",False);assert (root/"owner-notified").exists();(root/"owner-notified").unlink()
shell("docker","stop",src)
reset()
p=sp.Popen(["unshare","--mount","--propagation","private",sys.executable,str(here/"cutover.py"),"prepare",str(cfg)])
for _ in range(300):
    if (root/"ownership.json").exists() and shell("docker","inspect","-f","{{.State.Status}}",src)=="exited":break
    time.sleep(.02)
p.terminate();p.wait(timeout=10)
assert shell("docker","inspect","-f","{{.State.Status}}",src)=="exited"
conf["abort_utc"]=time.time()+2
write(cfg,conf);assert_run("alarm");assert (root/"owner-notified").exists()
assert_run("return")
print("FAILURE_RESTART_TERMINAL_ABORT_CASES_PASS",flush=True)

