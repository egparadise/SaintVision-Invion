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


# The server's observer asks every node at the same time as we do. A node has one place for such questions, and the server
# keeps one order of answers. Only these two refusals are ever asked again, and never for their words alone: see seen().
# At most three tries in all, whatever the reasons were. "fresh authenticated heartbeat required" is not among them: it also
# means an old heartbeat or another challenge, and comes after the product has recorded an answer. A person compares the state.
ORDER=("NODE-0050","Out-of-order heartbeat rejected",409,True)
BUSY=("NODE-0050","Node observation capacity reached",503,True)    # only after the node's own 429
# The product's hold puts this in place of every failed question, also of a dead node. Only its direct cause tells them apart.
HELD=("NODE-0050","Authenticated observation required. If offline, use node recovery instead of regular renewal.",409,False)
TRIES=3
PAUSE=.5    # the observer holds the place for some 0.2 seconds
VERIFY_FOR=20      # seconds in which verify may be asked again, counted from right before its first question, not from the stop permit


def overtaken(error,holding):
    key=lambda e:tuple(getattr(e,k,None) for k in ("code","detail","status","retryable"))
    return key(error)==ORDER or (key(error)==HELD and key(error.__cause__)==BUSY if holding else key(error)==BUSY)


def seen(r,state,d):
    """What must not have changed, read from the database and the records. None when the node is not surely alive and in use."""
    from inv.observation import HEARTBEAT_SILENCE_SECONDS
    with r.db.transaction(r.node.tenant_id) as c:
        phase=r._scope(c)["phase"]
        events=c.execute("SELECT kind,nonce,expires_at FROM inv.renewal_stop_events WHERE attempt_id=%s ORDER BY kind,nonce",(r.key[0],)).fetchall()
        c.execute("RESET ROLE")
        node=c.execute("SELECT status,heartbeat_at>=clock_timestamp()-make_interval(secs=>%s) AS recent FROM inv.nodes WHERE node_id=%s",
                       (HEARTBEAT_SILENCE_SECONDS,r.node.node_id)).fetchone()
    if not node or node["recent"] is not True or node["status"] not in ("online","draining"):return None
    receipt=d/"accepted.json"
    return (phase,[tuple(e.values()) for e in events],node["status"],digest(read(state/"leaf-rotation-batch.json")),
            digest(read(receipt)) if os.path.lexists(receipt) else None)


def told(error):
    """The fixed sentence of a refusal, never other output."""
    if isinstance(error,subprocess.CalledProcessError):text=(error.stderr or b"").decode("utf-8","replace")
    elif getattr(error,"code",None) and getattr(error,"detail",None):text=f"{error.code}: {error.detail}"
    else:text=str(error)
    lines=[x for x in text.splitlines() if re.fullmatch(r"DEPARTURE: [ -~]{1,160}|[A-Z]{3,8}-[0-9]{4}: [ -~]{1,160}",x)]
    return lines[-1] if lines else None


def renewal(p,q):
    """The same objects as tools/node_renewal_control.py, in this process, so that the error itself can be compared."""
    from inv.db import Database
    from inv.node_renewal import Renewal
    from inv.node_transport import NodeTLSClient
    from inv.tooling import NodePrincipal
    def file(name,private=False):
        path=secure(Path(p[name]))
        require(path.is_file() and not (private and path.stat().st_mode&0o077),"protected operator file required")
        return path
    client=NodeTLSClient(ca_file=file("ca"),certificate_file=file("control-cert"),key_file=file("control-key",True))
    db=Database(file("dsn-file",True).read_text().strip(),recovery_epoch=str(UUID(p["epoch"])))
    return Renewal(db,NodePrincipal(str(UUID(p["tenant"])),p["node"]),UUID(q["attempt"]),q["batch"],q["publication"]),client


def again(act,look,until,holding):
    """act, and only after such a refusal with everything else as it was before, act once more."""
    before=look()
    for n in range(1,TRIES+1):
        try:return act()
        except Exception as error:
            if n==TRIES or before is None or not overtaken(error,holding):raise
            time.sleep(PAUSE)
            try:same=look()==before     # read right before the next question, not before the pause
            except Exception:same=False
            if not same or time.time()>=until:raise
            print("retry",n,told(error) if not holding or told(error)==": ".join(ORDER[:2]) else ": ".join(BUSY[:2]),file=sys.stderr,flush=True)


def begin(state,d,p,q,until):
    """renewal_endpoint begin, with that one retry. Nothing is asked again once a fence or a permit exists."""
    import fcntl
    import renewal_endpoint as endpoint
    with (d/"lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        phase=lambda:endpoint.control(p,q,"status")["phase"]
        now=phase()
        if now in (None,"waiting"):
            r,client=renewal(p,q)
            act=lambda:r.publish(lambda *_:None,client=client)
            # Once the node is held, a second question would belong to another hold. It is asked once, as before.
            now=again(act,lambda:seen(r,state,d),min(until,time.time()+30),True) if now is None else act()
        require(now in ("restarting","verified"),"fence not ready")
        print(now,flush=True)


def grant(raw,step,proposal,count,*,old=False):
    doc=relay.decode(raw)
    if step=="install":
        b=doc["body"]
        require(set(doc)=={"signature","body"} and re.fullmatch("[0-9a-f]{128}",doc["signature"])
                and set(b)=={"kind","issued","count","remaining","proposal","closure"}
                and b["kind"]=="install" and type(b["count"]) is int and b["count"] in count
                and type(b["remaining"]) is int and 1<=b["remaining"]<=b["count"] and type(b["closure"]) is bool
                and b["proposal"]==proposal and type(b["issued"]) in (float,int),"invalid permit")
        age=time.time()-b["issued"]
        if age>60 and not old:raise ExpiredPermit("expired grant")
        require(-2<=age<=60 or old,"grant clock")
    else:
        require(doc["proposalDigest"]==proposal and doc["committed"] is True
                and re.fullmatch("[0-9a-f]{128}",doc["controlSignature"]),"invalid commit")
    return doc


def verify_file(raw,step,part,rows,node,old=False,count=None):
    import peer_policy_phase as phase
    from cryptography import x509
    from node_fleet_preflight import DOMAIN
    rotation=read(part/"rotation.json")
    require(digest(rotation)==rows[node] and relay.decode(rotation)["nodeId"]==node,"wrong rotation")
    # A worker cannot see whether one member left during this renewal. The controller signs the number.
    doc=grant(raw,step,rows[node],count or (len(rows),len(rows)-1),old=old)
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
    from departure_note import departed
    left=departed(h)
    live=set(rows)-({left["node"]} if left else set())
    require(node in live,"node left during this renewal")
    plans=[]
    for s in relay.SLOTS:
        if left and ids[s]==left["node"]:continue
        if (ROOT/h/step/s/"issue"/"plan.json").exists():
            d,p,q=local_plan(h,step,s,"issue")
            require(ids[s]==p["node"] and p["dsn-file"]=="/etc/saintvision/stop-permit/worker.dsn"
                    and str(UUID(q["attempt"]))==q["attempt"],"wrong issue plan")
            plans.append((s,d,p,q))
    require(len(plans)==len(live) and {p["node"] for _,_,p,_ in plans}==live,"incomplete roster")
    for s,d,p,q in plans:
        if s==slot:
            require(p["node"]==node,"wrong slot")
            return state,bundle,j,rows,d,p,q,len(live) if left else None,utc(m["overlapExpiresAt"])
        require(endpoint.control(p,q,"status")["phase"]=="verified","earlier node pending")
    raise ValueError("absent slot")


def linux(role,slot,h,step,node):
    import fcntl
    require(os.geteuid()==0 and HEX.fullmatch(h) and step in FILES and slot in relay.SLOTS
            and NODE.fullmatch(node),"bad operation")
    os.umask(0o077)
    if role in ("begin","get","stage","verify"):
        state,bundle,j,rows,d,p,q,fewer,until=cp(h,step,slot,node)
        part=bundle/"nodes"/node
        if role=="begin":
            require(not sys.stdin.buffer.read(1),"unexpected input")
            return begin(state,d,p,q,until)
        if role=="get":
            require(not sys.stdin.buffer.read(1),"unexpected input")
            if step=="install" and fewer:
                from departure_note import ask
                raw=canonical(relay.decode(ask("permit",h,slot,wait=17)))
            elif step=="install":
                raw=canonical(relay.decode(run([sys.executable,"-B",secure(NORMAL/"tools/node_fleet_preflight.py"),
                    "--state",state,"--bundle",bundle,"--checked",secure(ROOT/h/"checked.json"),"--node",node])))
            else:raw=read(ROOT/h/"commits"/(node+".json"))
            verify_file(raw,step,part,rows,node,count=(fewer or len(rows),))
            sys.stdout.buffer.write(raw)
            return
        return finish(role,slot,h,step,node,state,bundle,j,d,p,q,fewer,until)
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
                and b["overlapSeconds"]==21600 and set(rows)==set(b["nodes"]),"wrong signed batch")
        # The controller has already shown that whoever is missing left formally (relay.approved_slots).
        live={cfg["nodes"][s] for s in slots}
        require(live<=set(rows) and len(set(rows)-live)<=1,"wrong roster")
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
    cmd=[sys.executable,"-B",secure(NORMAL/"deploy/lan/worker_leaf_rotation.py")]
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


def finish(role,slot,h,step,node,state,bundle,j,d,p,q,fewer,until):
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
                if fewer:
                    from departure_note import ask
                    ask("stage",h,slot,digest(raw),wait=17)
                else:run([sys.executable,"-B",secure(NORMAL/"tools/lan_pilot.py"),"--state",state,
                     "stage-leaf-rotation-batch","--bundle",bundle,"--node-receipt",target])
            print(digest(raw))
            return
        require(target.is_file() and (step=="finalize" or node in j["stagedNodeIds"]),"stage missing")
        if status=="verified":
            print("verified",flush=True)
            return
        def observe(nonce):
            print(nonce,flush=True)
            floor=relay.decode(relay.line(sys.stdin.buffer,19))
            require(floor["nodeId"]==node,"wrong observation")
            return floor
        r,client=renewal(p,q)
        cert=read(part/"node-cert.pem")
        # Every try has a new nonce and a new signed floor. The stop permit and the restart are never repeated.
        require(again(lambda:r.verify(observe,cert,client),lambda:seen(r,state,d),
                      min(until,time.time()+VERIFY_FOR),False)=="verified","verification failed")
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
    with subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE) as proc:
        try:
            try:
                line=relay.line(proc.stdout,20)
                for _ in range(TRIES):
                    if line==b"verified":break
                    nonce=line.decode("ascii")
                    require(HEX.fullmatch(nonce),"bad challenge")
                    if slot=="node5":
                        floor=manager(["worker","observe-floor","--worker-root","/var/lib/docker/volumes/sv-pc5-fixed/_data/worker","--nonce",nonce])
                    else:floor=call(cmds,slot,"floor",tail,line)
                    require(relay.decode(floor)["nodeId"]==node,"wrong node")
                    proc.stdin.write(canonical(relay.decode(floor))+b"\n")
                    proc.stdin.flush()
                    line=relay.line(proc.stdout,110)
                require(line==b"verified","unverified")
                proc.stdin.close()
                require(proc.wait(timeout=10)==0,"remote verification failed")
            except ValueError:
                # The controller ended. Keep what it said.
                if proc.wait(timeout=10):raise subprocess.CalledProcessError(proc.returncode,"verify",stderr=proc.stderr.read(4096)) from None
                raise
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
                doc=grant(raw,step,rows[node],(len(slots),))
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
        said=told(exc)
        if said:print(said,file=sys.stderr)
        sys.exit("STOP "+type(exc).__name__+". Check PC3 and worker records; retry the same step only.")
