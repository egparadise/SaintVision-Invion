"""Prepare a fenced cold copy, hand off a single writer, or explicitly abandon."""
import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time

import cold
import engine


def check(ok, message):
    if not ok:
        raise ValueError(message)


def call(argv, timeout=20):
    return subprocess.check_output(argv, timeout=timeout, stderr=subprocess.DEVNULL, text=True).strip()


def load(path):
    return json.loads(Path(path).read_text())


def persist(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as f:
        json.dump(value, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name,path)
    fd=os.open(path.parent,os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def host_check(c, states, target=True, prior_archive=None, failed_return=False):
    # Explicit Docker metadata on both source hosts, even when the HTTP port is closed.
    identities={}
    for role in ("archive","source"):
        cfg=c[role]
        try:
            result=engine.inventory(cfg) if role=="source" else json.loads(call(cfg["probe"]))
        except (subprocess.TimeoutExpired,subprocess.CalledProcessError) as exc:
            # SSH exit 255 means transport unavailable. A remote probe refusal is authoritative.
            if role!="archive" or not prior_archive or isinstance(exc,subprocess.CalledProcessError) and exc.returncode!=255:raise
            identities[role]=prior_archive
            continue
        check(result["engine"]==cfg["engine"] and set(result["containers"])==set(cfg["containers"]),role+" inventory")
        for cid,facts in result["containers"].items():
            check(len(facts)==8 and facts[5]=="false",role+" incomplete")
            if role=="source" and cid==c["active"]:
                state,policies=states
            else:
                state,policies="exited",{"no"}
            check(facts[0]==state and facts[4] in policies and facts[2]=="false",role+" fence")
            check(int(facts[1])>0 if state=="running" else facts[1]=="0",role+" pid")
            if state=="exited":
                check(facts[3] in ("0","143"),role+" abnormal exit")
        if role=="archive" or states[0]=="exited":
            check(broad_writer(cfg)=="closed",role+" broad writer not fenced")
        identities[role]=hashlib.sha256(json.dumps(result,sort_keys=True,separators=(",",":")).encode()).hexdigest()
        guard=json.loads(call(cfg["launcher_probe"]))
        check(guard=={"machine":cfg["machine"],"transaction":c["transaction"],"fenced":True}
              and guard["fenced"] is True,role+" launchers")
    if not target:return identities
    proof=json.loads(call(c["target_probe"]))
    journal=proof.pop("journalHash",None)
    disposition=proof.pop("phase",None)
    check(disposition in ("unattempted","failed-before-opening") and isinstance(journal,str) and len(journal)==64 and all(ch in "0123456789abcdef" for ch in journal) and
          ((journal=="0"*64)==(disposition=="unattempted")) and (not failed_return or disposition=="failed-before-opening"),"target publication history")
    check(proof=={"machine":c["target_machine"],"transaction":c["transaction"],"closed":True}
          and proof["closed"] is True,"target not fenced")
    return identities


CLOSED=("exited",{"no"})


def broad_writer(cfg):
    proof=json.loads(call(cfg["writer_probe"],40))
    check(set(proof)=={"machine","writer"} and proof["machine"]==cfg["machine"] and proof["writer"] in ("active","closed","unknown"),"writer scan identity")
    return proof["writer"]


def minimum(c):
    results=[]
    for key in ("source","archive"):
        try:results.append(broad_writer(c[key]))
        except Exception:results.append("unknown")
        if results[-1]=="active":return "active"
    return "closed" if results==["closed","closed"] else "unknown"


def watch_status(c,state):
    broad=minimum(c)
    if broad=="active":return "active"
    unknown=broad!="closed"
    for role in ("source","archive"):
        cfg=c[role]
        try:
            result=engine.inventory(cfg) if role=="source" else json.loads(call(cfg["probe"]))
            check(result["engine"]==cfg["engine"],"engine identity")
            for cid in cfg["containers"]:
                facts=result["containers"].get(cid,[])
                if len(facts)==8 and facts[0]=="running" and int(facts[1])>0:
                    return "active"
            closed=set(result["containers"])==set(cfg["containers"]) and bool(cfg["containers"]) and all(
                len(f)==8 and f[:3]==["exited","0","false"] and f[3] in ("0","143") and f[4:6]==["no","false"]
                for f in result["containers"].values())
            guard=json.loads(call(cfg["launcher_probe"]))
            if not closed or guard!={"machine":cfg["machine"],"transaction":c["transaction"],"fenced":True} or guard["fenced"] is not True:unknown=True
        except Exception:unknown=True
    return "unknown" if unknown else "closed"


def time_left(c):
    return c["abort_utc"]-time.time()


def cold_copy(c,approval,stage):
    cold.check_public_recipient(approval)
    src=call(["docker","volume","inspect","-f","{{.Mountpoint}}",cold.VOL])
    check(os.readlink("/proc/self/ns/mnt")!=os.readlink("/proc/1/ns/mnt")
          and call(["findmnt","-no","PROPAGATION","-T","/"])=="private","mount namespace")
    with cold.mountpoint() as ro:
        call(["mount","--bind",src,ro])
        try:
            call(["mount","-o","remount,bind,ro,noatime",ro])
            check("ro" in call(["findmnt","-no","VFS-OPTIONS","--mountpoint",ro]).split(","),"read-only mount")
            root=Path(ro)
            check((root/c["site"]["database_file"]).is_file() and not any(root.rglob("*.lock.db")),"database missing or locked")
            probe=subprocess.run(["lsof","-nP","+D",src],capture_output=True,timeout=10)
            check(probe.returncode==1 and not probe.stderr and not probe.stdout,"open handles")
            before=cold.cold_state(root)
            check(before[0][2]=="exited" and not before[1],"source open")
            size=int(call(["du","--apparent-size","-sb",ro]).split()[0])
            check(size>0 and shutil.disk_usage(stage).free>size*2+64*2**20,"space")
            cmd=[sys.executable,__file__,"stream",str(c["_config"]),ro,str(stage)]
            with subprocess.Popen(cmd,start_new_session=True,pass_fds=(c["_lock_fd"],)) as child:
                try:
                    rc=child.wait(timeout=max(.01,time_left(c)))
                    check(rc==0,"copy failed")
                finally:
                    try:os.killpg(child.pid,signal.SIGKILL)
                    except ProcessLookupError:pass
            check(before==cold.cold_state(root),"cold identity changed")
            host_check(c,CLOSED)
            with (stage/"data.gpg.partial").open("rb") as f:
                cipher=hashlib.file_digest(f,"sha256").hexdigest()
            return {"cipher":cipher,"plain":(stage/"plain.sha256.partial").read_text().split()[0]}
        finally:
            cold.unmount_preserving_error(ro)


def execute(action,c,path):
    state=load(path) if path.exists() else {"phase":"new"}
    phase=state["phase"]
    def record(phase,**extra):
        state.update(phase=phase,transaction=c["transaction"],**extra)
        state.setdefault("history",[]).append({"phase":phase,"utc":time.time(),"boot":Path("/proc/sys/kernel/random/boot_id").read_text().strip(),"monotonic":time.monotonic()})
        persist(path,state)
    check(state.get("transaction",c["transaction"])==c["transaction"],"transaction identity")
    if action=="prepare":
        check(phase=="new" and time_left(c)>0,"transaction or time")
        approval=cold.checked_config(c["approval"],remaining=0)
        check(c["abort_utc"]<=dt.datetime.fromisoformat(approval["window_end"]).timestamp(),"window")
        cold.check_public_recipient(approval)
        out=Path(approval["backup_dir"]).resolve(strict=True)
        check(out.stat().st_uid==0 and out.stat().st_mode&0o077==0,"backup directory")
        check(call(["systemctl","is-enabled",c["alarm_timer"]])=="enabled" and
              call(["systemctl","is-active",c["alarm_timer"]])=="active","persistent alarm")
        host_check(c,("running",{"no","unless-stopped","always"}))
        check(c.get("accepted_tool")==tool_digest(),"tool not independently approved")
        record("preparing",archive_closed=host_check(c,("running",{"no","unless-stopped","always"}))["archive"])
        try:
            call(["docker","update","--restart=no",c["active"]])
            host_check(c,("running",{"no"}))
            check(time_left(c)>0,"abort deadline")
            call(["docker","stop","--time","20",c["active"]],30)
            identities=host_check(c,CLOSED)
            stage=Path(tempfile.mkdtemp(prefix="cutover-",dir=out))
            (stage/"stopped.utc").write_text(cold.inspect(cold.ID,"{{.State.FinishedAt}}")+"\n")
            evidence=cold_copy(c,approval,stage)
            check(time_left(c)>0 and host_check(c,CLOSED)==identities,"abort deadline or source identity changed")
            (stage/"data.gpg.partial").rename(stage/"data.tar.gpg")
            (stage/"plain.sha256.partial").rename(stage/"plain.sha256")
            (stage/"cipher.sha256").write_text(evidence["cipher"]+"  data.tar.gpg\n")
            receipt=dict(purpose="final-cutover",revision=1,tool=tool_digest(),transaction=c["transaction"],**evidence)
            persist(stage/"backup-receipt.json",receipt)
            record("backed_up",stage=stage.name,identities=identities,**{k:v for k,v in receipt.items() if k!="transaction"})
        except BaseException:
            record("backup_failed")
            raise
    elif action=="grant":
        check(phase=="backed_up" and time_left(c)>0,"grant phase or deadline")
        stage=Path(load(c["approval"])["backup_dir"])/state["stage"]
        with (stage/"data.tar.gpg").open("rb") as f:
            check(hashlib.file_digest(f,"sha256").hexdigest()==state["cipher"],"backup digest")
        receipt=load(stage/"backup-receipt.json")
        check(receipt=={k:state[k] for k in ("purpose","revision","tool","transaction","plain","cipher")} and
              state["purpose"]=="final-cutover" and state["tool"]==tool_digest(),"backup purpose, tool or identity")
        # Independent restore, inventory and r8 approval owner supplies this receipt.
        receipt=json.loads(call(c["candidate_probe"]))
        check(receipt=={"transaction":c["transaction"],"cipher":state["cipher"],"verified":True}
              and receipt["verified"] is True,"candidate")
        check(host_check(c,CLOSED,target=False)==state["identities"],"source changed after backup")
        check(time_left(c)>0,"abort deadline")
        record("target_granted")
    elif action in ("attempt","success","failure","watch","reconcile","abandon"):
        if action=="abandon":
            check(sys.stdin.readline().strip().split()==[c["transaction"],state["tool"],state["cipher"]],"abandon identity")
            if phase=="returned":
                return  # Report the existing outcome without repeating a return or granting ownership.
            check(phase in ("target_granted","attempting","publish_failed"),"exposure possible")
            check(host_check(c,CLOSED,failed_return=True)==state["identities"],"source or target closure unverified")
            record("publish_failed")
            return
        if action=="reconcile":
            check(phase in ("target_granted","attempting","publish_failed","published"),"ownership not recoverable")
            check(sys.stdin.readline().strip().split()==[c["transaction"],state["tool"],state["cipher"]],"recovery identity")
            check(state["purpose"]=="final-cutover" and state["tool"]==c["accepted_tool"]==tool_digest(),"recovery provenance")
            check(watch_status(c,state)=="closed" and host_check(c,CLOSED,target=False)==state["identities"],"writers not fenced")
            record("published",reconciled_from=phase)
            return
        if action=="watch":
            check(phase in ("published","attempting","publish_failed"),"watch phase")
            check(phase=="published" and sys.stdin.readline().strip().split()==[c["transaction"],state["tool"],state["cipher"]],"watch identity")
            return watch_status(c,state)
        if action=="attempt":
            check(phase=="target_granted" and time_left(c)>0,"attempt refused")
            check(state["purpose"]=="final-cutover" and state["revision"]==1 and state["tool"]==tool_digest(),"backup provenance")
            check(c["accepted_tool"]==state["tool"],"unapproved tool")
            # Requested hashes come from the authenticated target, same grant and backup.
            check(sys.stdin.readline().strip().split()==[c["transaction"],state["tool"],state["cipher"]],"foreign backup")
            check(host_check(c,CLOSED,target=False)==state["identities"],"source changed before publish")
            record("attempting")
        else:
            check(phase=="attempting","attempt not pending")
            record("published" if action=="success" else "publish_failed")
    elif action=="return":
        check(phase in ("preparing","backup_failed","backed_up","target_granted","publish_failed","returning"),"return forbidden")
        # Record before start. Recovery is exclusively human-invoked and serialised.
        current=engine.inventory(c["source"])["containers"][c["active"]]
        check(current[0] in ("exited","running"),"source uncertain")
        prior=None
        if phase not in ("published","attempting") and c.get("archive_offline_approval") and state.get("archive_closed"):
            a=Path(c["archive_offline_approval"])
            st=a.stat()
            check(st.st_uid==0 and st.st_mode&0o077==0 and not a.is_symlink(),"approval access")
            obj=load(a)
            check(obj["generation"]==c["transaction"] and obj["inventory"]==state["archive_closed"] and time.time()<obj["until"]<=time.time()+900 and obj["allow_archive_unreachable"] is True,"archive exception")
            prior=state["archive_closed"]
        host_check(c,(current[0],{"no"}) if current[0]=="exited" or phase!="preparing"
                   else ("running",{"no","unless-stopped","always"}),prior_archive=prior,failed_return=phase=="publish_failed" or state.get("abandoned_from")=="publish_failed")
        record("returning",abandoned_from=state.get("abandoned_from",phase))
        if current[0]=="exited":
            call(["docker","start",c["active"]])
        health=json.loads(call(c["return_probe"],60))
        check(health.get("transaction")==c["transaction"] and health["login"] is True,"return login unverified")
        record("returned")
    else:
        raise ValueError("action")


def tool_digest():
    h=hashlib.sha256()
    for name in ("cold.py","cutover.py","engine.py","launcher_probe.py","writer_probe.py"):
        h.update(name.encode()+b"\0"+hashlib.sha256(Path(__file__).with_name(name).read_bytes()).digest())
    return h.hexdigest()

def main():
    args=argparse.ArgumentParser()
    args.add_argument("action",choices=("prepare","stream","alarm","grant","return","attempt","success","failure","watch","reconcile","abandon","minimum"))
    args.add_argument("config",type=Path)
    args.add_argument("extra",nargs="*")
    a=args.parse_args()
    c=load(a.config)
    c["_config"]=str(a.config.resolve())
    cold.SITE=c["site"]
    cold.ID=c["active"]
    cold.VOL=c["source"]["volume"]
    check(os.geteuid()==0,"root required")
    if a.action=="minimum":
        print("CUTOVER_WATCH",minimum(c));return
    if a.action=="stream":
        # Internal read-only worker in the private mount namespace.
        ro,stage=a.extra
        approval=cold.checked_config(c["approval"],remaining=0)
        check(Path(stage).resolve().parent==Path(approval["backup_dir"]).resolve() and
              "ro" in call(["findmnt","-no","VFS-OPTIONS","--mountpoint",ro]).split(",") and
              not cold.writers(),"stream precheck")
        cold.copy_worker(ro,stage,approval)
        return
    directory=Path(c["state_dir"])
    check(directory.is_dir() and directory.stat().st_uid==0 and directory.stat().st_mode&0o077==0,"state permissions")
    path=directory/"ownership.json"
    if a.action=="alarm":
        if path.exists() and load(path)["phase"] in ("attempting","published","publish_failed"):
            try:check(host_check(c,CLOSED,target=False)==load(path)["identities"],"source fence changed")
            except Exception:
                persist(directory/"operator-alert.json",{"transaction":c["transaction"],"phase":"source-fence-lost"})
                call(c["notify_owner"])
                raise
        if path.exists() and load(path)["phase"] not in ("returned","published") and time_left(c)<=c["warning_seconds"]:
            persist(directory/"operator-alert.json",{"transaction":c["transaction"],"abort_utc":c["abort_utc"],"phase":load(path)["phase"]})
            print("CUTOVER_ABORT_DEADLINE: inspect both fences; owner action required",flush=True)
            call(c["notify_owner"])
        return
    os.umask(0o077)
    with (directory/"ownership.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        c["_lock_fd"]=lock.fileno()
        result=execute(a.action,c,path)
    if a.action=="watch":
        print("CUTOVER_WATCH",result);return
    print("CUTOVER_PHASE",load(path)["phase"])


if __name__=="__main__":
    try:main()
    except Exception as exc:
        print("CUTOVER_HOLD",str(exc) if type(exc) is ValueError else type(exc).__name__,file=sys.stderr)
        sys.exit(2)

