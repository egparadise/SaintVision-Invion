"""Site only. PC5 advances one authorized regular renewal slot per command."""
from uuid import UUID
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

HOME = Path.home()/"SaintVisionIssuance"
BASE = Path(__file__).resolve().parents[1]
sys.path[:0]=[str(BASE/"tools"),str(BASE/"deploy/lan"),str(BASE),str(BASE/"services/control-plane/src")]
import renewal_relay as relay
from node_transition_approval import HEX, NODE, digest, require, secure
from node_renewal_stop import canonical
from node_fleet_preflight import utc

ROOT=Path("/etc/saintvision/renewal-relay")
TRUST=Path("/etc/saintvision/node-transition-approval")
ENTRY="/opt/saintvision/renewal-step"
NORMAL=Path("/opt/saintvision/normal")
sys.path.extend([str(NORMAL/"tools"),str(NORMAL/"deploy/lan")])
FILES={"install":"fleet-check.json","finalize":"commit-receipt.json"}


def read(path):
    p=relay.protected(path)
    require(p.is_file() and p.stat().st_nlink==1 and 0<p.stat().st_size<=relay.LIMIT,"unsafe file")
    with p.open("rb") as f:
        data=f.read(relay.LIMIT+1)
    require(0<len(data)<=relay.LIMIT,"size")
    return data


def run(cmd,data=b"",timeout=18):
    out=subprocess.run(cmd,input=data,capture_output=True,check=True,timeout=timeout).stdout
    require(len(out)<=relay.LIMIT,"oversize")
    return out


def write(path,data,replace=False):
    parent=relay.protected(path.parent)
    if os.path.lexists(path) and read(path)==data:return
    with tempfile.NamedTemporaryFile(dir=parent,delete=False) as f:
        stage=Path(f.name)
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    try:
        relay.protected(stage)
        if replace:os.replace(stage,path)
        elif os.name=="nt":stage.rename(path)
        else:
            os.link(stage,path)
            stage.unlink()
        if os.name!="nt":
            fd=os.open(parent,os.O_DIRECTORY)
            try:os.fsync(fd)
            finally:os.close(fd)
        require(read(path)==data,"publication differs")
    finally:
        stage.unlink(missing_ok=True)


def manifest(raw,h,node):
    require(digest(raw)==h,"different batch")
    m=relay.decode(raw)
    rows={r["nodeId"]:r["proposalDigest"] for r in m["nodes"]}
    require(2<=len(rows)==len(m["nodes"])<=5 and node in rows,"wrong membership")
    require(utc(m["overlapExpiresAt"])-utc(m["createdAt"])==21600,"regular six-hour batch required")
    return m,rows


class ExpiredPermit(ValueError):
    pass


def grant(raw,step,proposal,count,*,old=False):
    doc=relay.decode(raw)
    if step=="install":
        b=doc["body"]
        require(set(doc)=={"signature","body"} and re.fullmatch("[0-9a-f]{128}",doc["signature"])
                and set(b)=={"kind","issued","count","remaining","proposal","closure"}
                and b["kind"]=="install" and type(b["count"]) is int and b["count"]==count
                and type(b["remaining"]) is int and 1<=b["remaining"]<=count and type(b["closure"]) is bool
                and b["proposal"]==proposal and type(b["issued"]) in (float,int),"invalid permit")
        age=time.time()-b["issued"]
        if age>60 and not old:raise ExpiredPermit("expired grant")
        require(-2<=age<=60 or old,"grant clock")
    else:
        require(doc["proposalDigest"]==proposal and doc["committed"] is True
                and re.fullmatch("[0-9a-f]{128}",doc["controlSignature"]),"invalid commit")
    return doc


def verify_file(raw,step,part,rows,node,old=False):
    import peer_policy_phase as phase
    from cryptography import x509
    from node_fleet_preflight import DOMAIN
    rotation=read(part/"rotation.json")
    require(digest(rotation)==rows[node] and relay.decode(rotation)["nodeId"]==node,"wrong rotation")
    doc=grant(raw,step,rows[node],len(rows),old=old)
    public=x509.load_pem_x509_certificate(read(part/"control-cert.pem")).public_key()
    if step=="install":
        public.verify(bytes.fromhex(doc["signature"]),DOMAIN+phase.canonical(doc["body"]))
    else:
        signature=bytes.fromhex(doc.pop("controlSignature"))
        require(doc==phase.commit_body(relay.decode(rotation),rotation),"wrong commit")
        public.verify(signature,phase.canonical(doc)+b"\n")


def place(path,raw,step,part,rows,node):
    verify_file(raw,step,part,rows,node)
    replace=False
    if os.path.lexists(path):
        prior=read(path)
        if prior==raw:return
        require(step=="install","different commit")
        verify_file(prior,step,part,rows,node,True)
        require(relay.decode(prior)["body"]["issued"]<relay.decode(raw)["body"]["issued"],"older grant")
        replace=True
    write(path,raw,replace)
    verify_file(read(path),step,part,rows,node)


def local_plan(h,step,slot,role):
    d=secure(ROOT/h/step/slot/role)
    plan=relay.decode(read(d/"plan.json"))
    scope=relay.decode(read(d/"scope.json"))
    require(scope["batch"]==h and scope["publication"]==step and NODE.fullmatch(plan["node"]),"scope")
    return d,plan,scope


def cp(h,step,slot,node):
    import renewal_endpoint as endpoint
    state=secure(Path(read(TRUST/"layout-state").decode().strip()))
    j=relay.decode(read(state/"leaf-rotation-batch.json"))
    require(j["batchDigest"]==h and j["phase"] in (("prepared","staging","staged") if step=="install" else ("switched",)),"journal")
    bundle=secure(Path(j["bundlePath"]))
    m,rows=manifest(read(bundle/"batch.json"),h,node)
    require(time.time()<utc(m["overlapExpiresAt"]),"closed window")
    ids=relay.decode(read(Path("/etc/saintvision/sv-approval/scope.json")))["nodes"]
    require(set(ids)==set(relay.SLOTS) and len(set(ids.values()))==5,"wrong slot map")
    plans=[]
    for s in relay.SLOTS:
        if (ROOT/h/step/s/"issue"/"plan.json").exists():
            d,p,q=local_plan(h,step,s,"issue")
            require(ids[s]==p["node"] and p["dsn-file"]=="/etc/saintvision/stop-permit/worker.dsn"
                    and str(UUID(q["attempt"]))==q["attempt"],"wrong issue plan")
            plans.append((s,d,p,q))
    require(len(plans)==len(rows) and {p["node"] for _,_,p,_ in plans}==set(rows),"incomplete roster")
    for s,d,p,q in plans:
        if s==slot:
            require(p["node"]==node,"wrong slot")
            return state,bundle,j,rows,d,p,q
        require(endpoint.control(p,q,"status")["phase"]=="verified","earlier node pending")
    raise ValueError("absent slot")


def linux(role,slot,h,step,node):
    import fcntl
    require(os.geteuid()==0 and HEX.fullmatch(h) and step in FILES and slot in relay.SLOTS
            and NODE.fullmatch(node),"bad operation")
    os.umask(0o077)
    if role in ("begin","get","stage","verify"):
        state,bundle,j,rows,d,p,q=cp(h,step,slot,node)
        part=bundle/"nodes"/node
        if role=="begin":
            import renewal_endpoint as endpoint
            require(not sys.stdin.buffer.read(1),"unexpected input")
            return endpoint.main("begin",slot,h,step,node)
        if role=="get":
            require(not sys.stdin.buffer.read(1),"unexpected input")
            if step=="install":
                raw=canonical(relay.decode(run([sys.executable,secure(NORMAL/"tools/node_fleet_preflight.py"),
                    "--state",state,"--bundle",bundle,"--checked",secure(ROOT/h/"checked.json"),"--node",node])))
            else:raw=read(ROOT/h/"commits"/(node+".json"))
            verify_file(raw,step,part,rows,node)
            sys.stdout.buffer.write(raw)
            return
        return finish(role,h,step,node,state,bundle,j,d,p,q)
    require(slot!="node5" and role in ("put","receipt","floor"),"bad worker")
    d,p,q=local_plan(h,step,slot,"worker")
    require(p["node"]==node,"wrong node")
    part=secure(Path(p["bundle"]))
    m,rows=manifest(read(Path(p["renewal-batch"])),h,node)
    with (d/"lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if role=="put":
            target=d/FILES[step]
            require(Path(p[target.stem])==target and not os.path.lexists(d/"delivering")
                    and not os.path.lexists(d/"completed"),"delivery already started")
            raw=sys.stdin.buffer.read(relay.LIMIT+1)
            place(target,raw,step,part,rows,node)
            print(digest(raw))
            return
        return worker_result(role,d,p,q,part,step)


def call(cmds,host,role,tail,data=b"",timeout=20):
    cmd=cmds[host]
    require(cmd[-1]==relay.ENTRY,"wrong relay")
    return run([*cmd[:-1],ENTRY,role,*tail],data,timeout)


def timing(home,h,node,slots,cfg):
    from node_offline_renewal import PURPOSE
    matches=[]
    for d in relay.protected(home/"issuance/exchange").iterdir():
        if not re.fullmatch("[a-f0-9-]{36}",d.name) or not (d/"batch.json").exists():continue
        raw=read(d/"batch.json")
        if digest(raw)!=h:continue
        m,rows=manifest(raw,h,node)
        req=read(d/"request.json")
        result=read(d/"response.json")
        b=relay.decode(req)["request"]
        require(digest(canonical([PURPOSE,digest(req),digest(result)]))[:32]==m["batchId"]
                and b["overlapSeconds"]==21600 and set(rows)==set(b["nodes"])=={cfg["nodes"][s] for s in slots},"wrong signed batch")
        matches.append((rows,utc(b["expires"]),utc(m["overlapExpiresAt"])))
    require(len(matches)==1,"round not ready")
    return matches[0]


def pc5(home,h,step,node,raw,rows):
    root=relay.protected(home/"renewal-node5"/h)
    target=relay.protected(root/step)
    require({p.name for p in target.iterdir()}<={"scope.json",FILES[step]} and (target/"scope.json").is_file(),"scope missing")
    place(target/FILES[step],raw,step,root/"inspect-install",rows,node)
    run([sys.executable,BASE/"tools/pc5_manager.py","renew",step,h],timeout=55)


def advance(home,cfg,step,h,slot):
    require(HEX.fullmatch(h) and slot in relay.SLOTS and step in FILES,"bad command")
    slots=relay.approved_slots(cfg,h,step)
    require(slot in slots,"not approved")
    cmds=relay.routes(cfg,slots)
    node=cfg["nodes"][slot]
    tail=[slot,h,step,node]
    rows,install,close=timing(home,h,node,slots,cfg)
    for name,end in (("install",install),("finalize",close)):
        print(name,datetime.fromtimestamp(end,timezone.utc).isoformat(),int(end-time.time()),"seconds left",flush=True)
    for prev in slots[:slots.index(slot)]:
        require(relay.phase(cmds,"check",prev,h,step,cfg["nodes"][prev])==b"verified","earlier node pending")
    require(time.time()<close,"overlap ended")
    resume_only=step=="install" and time.time()>=install
    if relay.phase(cmds,"check" if resume_only else "begin",*tail)==b"verified":
        print(slot,"already verified")
        return

    deliver(home,cfg,cmds,tail,rows,slots,install,close)
    require(relay.phase(cmds,"check",*tail)==b"verified","PC3 did not verify")
    print(slot,"verified",flush=True)


def worker_result(role,d,p,q,part,step):
    if not os.path.lexists(d/"completed"):
        require(role=="receipt" and not os.path.lexists(d/"delivering"),"inspect incomplete delivery")
        sys.stdout.buffer.write(b"pending")
        return
    require(read(d/"completed")==q["attempt"].encode(),"other attempt")
    cmd=[sys.executable,secure(NORMAL/"deploy/lan/worker_leaf_rotation.py")]
    root=secure(Path(p["worker-root"]))
    if role=="floor":
        nonce=sys.stdin.buffer.read(65).decode("ascii")
        require(HEX.fullmatch(nonce),"wrong nonce")
        raw=run([*cmd,"observe-floor","--worker-root",root,"--nonce",nonce])
    elif step=="finalize":
        # A new attestation includes a new floor nonce. Replay the signed
        # receipt for this completed attempt, never the live verify challenge.
        cache=d/"attested.json"
        raw=read(cache) if os.path.lexists(cache) else run([*cmd,"attest-finalized","--worker-root",root,"--bundle",part])
    else:
        name=read(d/"delivering").decode("ascii")
        require(re.fullmatch("tmp[a-z0-9_]{8}",name),"wrong folder")
        raw=read(d/name/"receipt")
    from pc5_renewal import result,PROPOSAL
    if role=="receipt":
        raw=result(raw,"install" if step=="install" else "attest-finalized",
                   {k:read(part/k) for k in ({"rotation.json","node-cert.pem"} if step=="install" else PROPOSAL|{"rotation.json"})},None)
        if step=="finalize":write(cache,raw)
    else:
        import peer_policy_phase as phase
        phase.verify_floor(relay.decode(raw),read(part/"node-cert.pem"),relay.decode(read(part/"rotation.json")),nonce=nonce)
    sys.stdout.buffer.write(canonical(relay.decode(raw)))


def finish(role,h,step,node,state,bundle,j,d,p,q):
    import fcntl
    import renewal_endpoint as endpoint
    from pc5_renewal import result,PROPOSAL
    part=bundle/"nodes"/node
    target=d/"accepted.json"
    with (d/"step.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        status=endpoint.control(p,q,"status")["phase"]
        require(status in ("verified","restarting"),"not held")
        if role=="stage":
            raw=sys.stdin.buffer.read(relay.LIMIT+1)
            checked=result(raw,"install" if step=="install" else "attest-finalized",
                           {k:read(part/k) for k in ({"rotation.json","node-cert.pem"} if step=="install" else PROPOSAL|{"rotation.json"})},None)
            require(checked==raw,"noncanonical receipt")
            write(target,raw)
            if step=="install" and node not in j["stagedNodeIds"]:
                require(status=="restarting","missing stage")
                run([sys.executable,secure(NORMAL/"tools/lan_pilot.py"),"--state",state,
                     "stage-leaf-rotation-batch","--bundle",bundle,"--node-receipt",target])
            print(digest(raw))
            return
        require(target.is_file() and (step=="finalize" or node in j["stagedNodeIds"]),"stage missing")
        if status=="verified":
            print("verified",flush=True)
            return
        cmd=[sys.executable,secure(BASE/"tools/node_renewal_control.py"),"verify"]
        for k in ("node","tenant","epoch","dsn-file","control-key","control-cert","ca"):
            cmd.extend(["--"+k,p[k]])
        for k in ("attempt","batch","publication"):
            cmd.extend(["--"+k,q[k]])
        with tempfile.TemporaryDirectory(dir=d) as temp:
            folder=Path(temp)
            cmd.extend(["--node-cert",secure(part/"node-cert.pem"),"--exchange",folder])
            with subprocess.Popen(cmd,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL) as child:
                try:
                    end=time.monotonic()+12
                    while not (paths:=list(folder.glob("*.observe.json"))):
                        require(child.poll() is None and time.monotonic()<end,"no challenge")
                        time.sleep(.05)
                    one,=paths
                    nonce=relay.decode(read(one))["nonce"]
                    require(HEX.fullmatch(nonce) and one.name==nonce+".observe.json","invalid nonce")
                    print(nonce,flush=True)
                    floor=relay.line(sys.stdin.buffer,19)
                    require(relay.decode(floor)["nodeId"]==node,"wrong observation")
                    write(folder/(nonce+".floor.json"),floor)
                    out=child.communicate(timeout=100)[0]
                    require(child.returncode==0 and relay.decode(out)["result"]=="verified","verification failed")
                finally:
                    if child.poll() is None:child.kill()
        print("verified",flush=True)


def manager(args):
    return run([sys.executable,BASE/"tools/pc5_manager.py",*args],timeout=55)


def received(home,cmds,tail):
    slot,h,step,node=tail
    if slot!="node5":
        return call(cmds,slot,"receipt",tail)
    name="export-install" if step=="install" else "attest-finalized"
    try:
        if step=="finalize":
            manager(["renew","export-finalize",h])
            cache=home/"renewal-node5"/h/"results"/"attest-finalized.json"
            if os.path.lexists(cache):return read(cache)
        manager(["renew",name,h])
    except subprocess.CalledProcessError:
        return b"pending"
    return read(home/"renewal-node5"/h/"results"/(name.removeprefix("export-")+".json"))


def verify(cmds,tail):
    slot,h,step,node=tail
    cmd=[*cmds["node3"][:-1],ENTRY,"verify",*tail]
    with subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL) as proc:
        try:
            line=relay.line(proc.stdout,20)
            if line!=b"verified":
                nonce=line.decode("ascii")
                require(HEX.fullmatch(nonce),"bad challenge")
                if slot=="node5":
                    floor=manager(["worker","observe-floor","--worker-root","/var/lib/docker/volumes/sv-pc5-fixed/_data/worker","--nonce",nonce])
                else:floor=call(cmds,slot,"floor",tail,line)
                require(relay.decode(floor)["nodeId"]==node,"wrong node")
                proc.stdin.write(canonical(relay.decode(floor))+b"\n")
                proc.stdin.close()
                require(relay.line(proc.stdout,110)==b"verified","unverified")
            require(proc.wait(timeout=10)==0,"remote verification failed")
        finally:
            if proc.poll() is None:proc.kill()


def deliver(home,cfg,cmds,tail,rows,slots,install,close):
    slot,h,step,node=tail
    receipt=received(home,cmds,tail)
    if receipt==b"pending":
        require(time.time()<(install if step=="install" else close),"no completed receipt before deadline")
        for attempt in range(2):
            require(relay.approved_slots(cfg,h,step)==slots,"roster changed")
            raw=call(cmds,"node3","get",tail)
            try:
                doc=grant(raw,step,rows[node],len(rows))
                if slot=="node5":pc5(home,h,step,node,raw,rows)
                else:require(call(cmds,slot,"put",tail,raw)==digest(raw).encode()+b"\n","receipt differs")
            except ExpiredPermit:
                continue
            except subprocess.CalledProcessError:
                if step=="install" and time.time()>doc["body"]["issued"]+60:continue
                raise
            if step=="finalize" or time.time()<=doc["body"]["issued"]+60:break
        else:raise ValueError("renew grant")
        require(time.time()<(install if step=="install" else close),"window closed")
        relay.transfer(cmds,slot,node,h,step)
        receipt=received(home,cmds,tail)
    require(receipt!=b"pending","worker incomplete")
    require(call(cmds,"node3","stage",tail,receipt)==digest(receipt).encode()+b"\n","stage failed")
    print(slot,"published; waiting for stop window",flush=True)
    time.sleep(relay.TTL+1)
    require(time.time()<close,"window closed")
    verify(cmds,tail)


if __name__=="__main__":
    try:
        if len(sys.argv)==6:
            linux(*sys.argv[1:])
        else:
            step,h,slot=sys.argv[1:]
            advance(HOME,relay.decode(read(HOME/"relay.json")),step,h,slot)
    except (Exception,KeyboardInterrupt) as exc:
        sys.exit("STOP "+type(exc).__name__+". Check PC3 and worker records; retry the same step only.")
