"""Ephemeral pair of real ssh.exe/ssh clients and a loopback SSH protocol fixture."""
import os,sys,tempfile,threading,socket,subprocess,time,json,types
from pathlib import Path
from unittest.mock import patch
from datetime import datetime,timedelta,timezone
from uuid import uuid4
import paramiko
sys.path.insert(0,str(Path("product/fieldtrial").resolve()))
import renewal_step as app
assert app.BASE==Path("product").resolve()
from renewal_step import relay,canonical,digest

class Server(paramiko.ServerInterface):
    def __init__(self):
        self.event=threading.Event()
    def check_auth_publickey(self,user,key):
        return paramiko.AUTH_SUCCESSFUL if user=="sv-relay" and key==client else paramiko.AUTH_FAILED
    def get_allowed_auths(self,user):return "publickey"
    def check_channel_request(self,kind,id):return paramiko.OPEN_SUCCEEDED if kind=="session" else 1
    def check_channel_exec_request(self,channel,command):
        self.words=command.decode().split()
        self.event.set()
        return True


def session(sock):
    tr=paramiko.Transport(sock)
    tr.add_server_key(host)
    s=Server()
    try:
        tr.start_server(server=s)
        ch=tr.accept(15)
        if not ch or not s.event.wait(10):return
        inp=ch.makefile('rb')
        out=handler(s.words,inp,ch)
        if out:ch.sendall(out)
        ch.send_exit_status(0)
        ch.shutdown_write()
        ch.close()
        for _ in range(60):
            if not tr.is_active():break
            time.sleep(.01)
        ch.close()
    except (EOFError,OSError,paramiko.SSHException):
        pass
    except Exception as e:
        print("fixture refusal",type(e).__name__,flush=True)
        if tr.is_active() and ch:
            ch.send_exit_status(1)
            ch.shutdown_write()
            time.sleep(.1)
    finally:tr.close()


def loop():
    while True:
        sock,_=listener.accept()
        threading.Thread(target=session,args=(sock,),daemon=True).start()


def handler(words,inp,ch):
    assert words[:2]==["sudo","-n"] and words[2] in (app.ENTRY,relay.ENTRY)
    mode=words[3]
    if mode=="roster":
        h,action=words[4:]
        assert h==batch
        return canonical(dict(batch=h,action=action,active=sorted(ids[s] for s in slots),
                              closed=sorted(ids[s] for s in ids if s not in slots)))
    slot,h,action,node=words[4:]
    assert h==batch and slot in slots and node==ids[slot]
    key=(slot,action)
    if mode=="begin":begins.append(key)
    if mode in ("begin","check"):
        return b"verified\n" if key in verified else b"restarting\n"
    if mode=="receipt":return receipts.get(key,b"pending")
    if mode=="get":
        if action=="install" and slot=="node1" and stale:
            stale.clear()
            return canonical(dict(body=dict(kind="install",issued=time.time()-61,count=len(slots),
                     remaining=1,closure=False,proposal=prop[node]),signature="1"*128))
        seen.append(key)
        if action=="install":
            return canonical(dict(body=dict(kind="install",issued=time.time(),count=len(slots),
                     remaining=1,closure=False,proposal=prop[node]),signature="1"*128))
        return canonical(dict(proposalDigest=prop[node],committed=True,controlSignature="2"*128))
    if mode=="put":
        raw=inp.read()
        app.grant(raw,action,prop[node],(len(slots),))
        placed.add(key)
        return digest(raw).encode()+b"\n"
    if mode=="worker":
        assert key in placed
        fields=dict.fromkeys(relay.DIGESTS,"1"*64)
        floor=dict(fields,schemaVersion="saintvision-node-peer-policy-floor:3",tenantId=tenant,nodeId=node,
                 recoveryEpoch=epoch,observedAt=1,peerPolicyVersion=2,journalUID=1,nodeSignature="1"*128,
                 servingPID=1,plainServingProcess=True)
        q=dict(floor=floor,node=node,batch=h,publication=action,epoch=epoch,tenant=tenant,
               attempt=str(uuid4()),nonce="2"*64,container="3"*64,proposal=prop[node],requestedAt=int(time.time()))
        ch.sendall(canonical(q)+b"\n")
        relay.response(inp.read(),q)
        receipts[key]=canonical(dict(nodeId=node,publication=action))
        return b"completed\n"
    if mode=="issue":
        q=relay.request(inp.read(),node,h,action)
        at=int(time.time())
        return canonical(dict(body=dict(q,issuedAt=at,expiresAt=at+20),signature="3"*128))
    if mode=="stage":
        raw=inp.read()
        assert raw==receipts[key]
        staged.add(key)
        if interrupt and slot=="node1" and action=="install":
            interrupt.clear()
            ch.close()
            return b""
        return digest(raw).encode()+b"\n"
    if mode=="floor":
        assert inp.read()==b"a"*64
        return canonical(dict(nodeId=node))
    assert mode=="verify" and key in staged
    if said:
        ch.sendall_stderr(said.pop()+b"\nSTOP DomainError. text that is not shown\n")
        raise ValueError("refusal")
    for _ in range(rounds[0]):      # an overtaken heartbeat asks for a new nonce and a new floor
        ch.sendall(b"a"*64+b"\n")
        assert relay.decode(inp.readline())["nodeId"]==node
    verified.add(key)
    return b"verified\n"


def refused(fn):
    try:fn()
    except (ValueError,subprocess.CalledProcessError,EOFError) as e:
        print("expected refusal",type(e).__name__,getattr(e,"returncode",None),flush=True)
        return
    raise AssertionError("unexpected success")


def exercise(count,gone=None):
    global slots,batch,prop,interrupt,stale
    stale=[True]
    slots=tuple(s for s in relay.SLOTS[:count] if s!=gone)
    interrupt=[True]
    for x in (seen,placed,receipts,staged,verified):x.clear()
    prop={ids[s]:digest(s.encode()) for s in relay.SLOTS[:count]}
    root=home/"issuance/exchange"/str(uuid4())
    root.mkdir(parents=True)
    now=datetime.now(timezone.utc)
    req=canonical(dict(request=dict(nodes=dict.fromkeys(prop,{}),overlapSeconds=21600,expires=(now+timedelta(hours=4)).isoformat())))
    result=b"{}"
    raw=canonical(dict(batchId=digest(canonical([purpose,digest(req),digest(result)]))[:32],nodes=[
        dict(nodeId=n,proposalDigest=p) for n,p in prop.items()],createdAt=now.isoformat(),
        overlapExpiresAt=(now+timedelta(hours=6)).isoformat()))
    for name,data in zip(("request","response","batch"),(req,result,raw)):(root/(name+".json")).write_bytes(data)
    batch=digest(raw)
    def step(slot,h=None):app.advance(home,cfg,action,h or batch,slot)
    for action in ("install","finalize"):
        refused(lambda:step("node1","f"*64))
        refused(lambda:step("node2"))
        if gone:refused(lambda:step(gone))
        if count==4:refused(lambda:step("node5"))
        if action=="install":
            refused(lambda:step("node1"))
            assert not stale and not interrupt and ("node1",action) in staged
            refused(lambda:step("node2"))
            saved=begins[:],seen[:]
            with patch.object(app.time,"time",return_value=now.timestamp()+14401):
                step("node1")
                refused(lambda:step("node2"))
            assert saved==(begins,seen) and ("node1",action) in verified
        for slot in slots:step(slot)
        step(slots[-1])
        assert [s for s,a in seen if a==action]==list(slots)
        rounds[0]=2
    rounds[0]=1
    assert len(verified)==2*len(slots)
    print("PASS",count,"without "+gone if gone else "","install and finalize, wrong H and out of order refused, disconnect resumed once",flush=True)


if __name__=="__main__":
    assert os.environ["DISPOSABLE_STEP"]=="yes"
    import pc5_manager
    purpose="saintvision/regular-leaf-renewal/v1"
    sys.modules["node_offline_renewal"]=types.SimpleNamespace(PURPOSE=purpose)
    tenant,epoch=str(uuid4()),str(uuid4())
    ids={s:"nod_"+str(i)*26 for i,s in enumerate(relay.SLOTS,1)}
    begins=[]
    said,rounds=[],[1]
    seen,placed,receipts,staged,verified=[],set(),{},set(),set()
    with tempfile.TemporaryDirectory() as d:
        home=Path(d)
        keygen=str(Path(os.environ["SystemRoot"])/"System32/OpenSSH/ssh-keygen.exe") if os.name=="nt" else "/usr/bin/ssh-keygen"
        private=home/"transport"
        subprocess.run([keygen,"-q","-t","ed25519","-N","","-f",str(private)],check=True)
        client=paramiko.Ed25519Key.from_private_key_file(str(private))
        server=home/"server"
        subprocess.run([keygen,"-q","-t","ed25519","-N","","-f",str(server)],check=True)
        host=paramiko.Ed25519Key.from_private_key_file(str(server))
        listener=socket.socket()
        listener.bind(("127.0.0.1",0))
        listener.listen(12)
        threading.Thread(target=loop,daemon=True).start()
        hosts={}
        for s in relay.SLOTS:
            pin=home/(s+".known")
            pin.write_text(s+" ssh-ed25519 "+host.get_base64()+"\n",encoding="ascii")
            hosts[s]=dict(host="127.0.0.1",port=listener.getsockname()[1],user="sv-relay",identity=str(private),
                          alias=s,knownHosts=str(pin))
        cfg=dict(nodes=ids,hosts={s:hosts[s] for s in relay.SLOTS[:-1]},managerImage="fixture")
        if os.name=="nt":
            for key in (private,server):
                subprocess.run(["icacls",str(key),"/inheritance:r","/grant:r",os.environ["USERNAME"]+":F"],check=True,stdout=subprocess.DEVNULL)
        call=app.call
        receive=app.received
        local=lambda:relay.ssh(hosts["node5"])[:-1]
        def pc5(home,h,step,node,raw,rows):
            app.grant(raw,step,rows[node],(len(slots),))
            placed.add(("node5",step))
        def result(home,cmds,tail):
            if tail[0]=="node5":return receipts.get(("node5",tail[2]),b"pending")
            return receive(home,cmds,tail)
        with patch.object(relay,"protected",lambda p:p),patch.object(pc5_manager,"manager",lambda cfg:local()), \
             patch.object(app,"received",result),patch.object(app,"pc5",pc5), \
             patch.object(app,"manager",lambda args:canonical(dict(nodeId=ids["node5"]))), \
             patch.object(app,"time",types.SimpleNamespace(time=time.time,sleep=lambda n:None)):
            exercise(5)
            exercise(4)
            exercise(5,"node3")
            exercise(5,"node5")
            # The sentence of the controller reaches this screen, and nothing else of its output.
            verified.discard(("node1","install"))
            for text in (b"NODE-0050: Out-of-order heartbeat rejected",b"DEPARTURE: open the departure window on PC3 first (NB-46w)."):
                said.append(text)
                try:app.verify(relay.routes(cfg,slots),["node1",batch,"install",ids["node1"]])
                except subprocess.CalledProcessError as e:assert app.told(e).encode()==text,app.told(e)
                else:raise AssertionError("refusal lost")
            print("PASS sentences")
