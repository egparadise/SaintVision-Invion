"""Partial only. The signed history before S5 is a disposable fixture."""
import base64,contextlib,json,os,pty,re,shlex,sys,time,threading
from hashlib import sha256
from pathlib import Path
import pexpect
from node_transition_approval import TRUST
import node_bootstrap_exchange as ex
import node_bootstrap_issuance as boot
from node_overlap_recovery import canonical
from s9_closure import verify
from s5_s8 import render,pin
from job_channels import frame

def mark(name):
    print("PARTIAL_"+name,flush=True)

def seal(linux):
    r=linux.r
    assert os.environ["GITHUB_REF"]=="refs/heads/ci/codex/s5-after-kill" and os.geteuid()==0
    ca=r.tmp/"ca-role"
    witness=r.tmp/"witness-role"
    base=Path("issuance/bootstrap")/r.tenant
    for root in (ca,witness):
        for n in ex.BASE:
            r.put(root/base/n,(TRUST/base/n).read_bytes())
        for n in ("bootstrap.pub","bootstrap.spki-sha256"):
            r.put(root/"issuance"/n,(TRUST/"issuance"/n).read_bytes())
    for index,row in enumerate(linux.prior):
        req,ack=row["request"],row["ack"]
        packet=dict(history=linux.prior[:index],request=req)
        assert ex.acknowledge(witness,r.tenant,packet,r.bootstrap)==ack
        for suffix,data in (("request",canonical(req)),("ack",ack.encode()),("used",canonical(dict(request=req,ack=ack))),("result",canonical(dict(result=row["result"])))):
            r.put(ca/base/f"{index}.{suffix}",data)
    assert ex.local_state(ca/base)==(linux.prior,None)
    exchange=ca/"issuance/exchange"
    exchange.mkdir(mode=0o700)
    master,slave=pty.openpty()
    done=threading.Event()
    answered=[]
    def respond():
        try:
            until=time.monotonic()+20
            while not done.wait(.05) and time.monotonic()<until:
                paths=list(exchange.glob("*.json"))
                if not paths:continue
                path,=paths
                packet=json.loads(path.read_bytes())
                assert packet["request"]["slot"]==ex.CLOSE
                ack=ex.acknowledge(witness,r.tenant,packet,r.bootstrap)
                ex.append(path.with_suffix(".ack"),ack.encode())
                answered.append(True)
                os.write(master,b"\n")
                return
        finally:
            if not answered:os.close(master)
    thread=threading.Thread(target=respond)
    thread.start()
    saved=sys.stdin
    try:
        with os.fdopen(slave) as terminal,open(os.devnull,"w") as sink,contextlib.redirect_stdout(sink):
            sys.stdin=terminal
            raw=ex.seal(ca,r.tenant,linux.issuer[0])
    finally:
        sys.stdin=saved
        done.set()
        thread.join()
        if answered:os.close(master)
    assert answered==[True] and raw==(ca/base/"closure.json").read_bytes()
    ex.append(TRUST/base/"closure.json",raw)
    assert ex.verify_closure(TRUST,r.tenant)[1]==sha256(raw).hexdigest()
    linux.ca=ca
    mark("REAL_SEAL_ACK_VERIFIED")

def check(linux):
    r=linux.r
    folder=Path(__file__).resolve().parent/"sealed"
    def block(n):return (folder/n).read_text()
    base=Path("issuance/bootstrap")/r.tenant
    assert pin(folder/"241")=="2c511cf6360414d7c72b90bf3b95d26445cef209dcfa929c2e354e09b59b1d5c"
    here=Path("/etc/saintvision/sv-approval")
    here.mkdir(mode=0o700,exist_ok=True)
    for pc in ("pc3","pc2"):
        r.put(r.tmp/pc/"slot",("node"+pc[-1]).encode())
    def invoke(pc,n,fields):
        assert pc in ("pc3","pc2") and n in ("241","220a")
        text=block("T0")+"\n"
        if n=="220a":
            text+=render(block("T1"),REPO="/root/s9/product",APPROVED_SHA=os.environ["S9_PRODUCT"],PRIVATE="/root/s9")+"\n"
            fields["TOOL"]="/root/s9/plan47.py"
        text+=render(block(n),**fields)
        script="set -eu\nmount --bind "+shlex.join([str(r.tmp/pc),str(here)])+"\n"
        if pc=="pc2":
            script+="mount --bind "+shlex.join([str(linux.ca),str(TRUST)])+"\n"
        script+="stty -echo\nexport PS1='' PS2='' TERM=dumb HISTFILE=/dev/null LC_ALL=C.UTF-8\necho TTY_ACTIVE\nexec bash --noprofile --norc --noediting -i"
        child=pexpect.spawn("/usr/bin/unshare",["--mount","--propagation","private","bash","-c",script],encoding="utf8",echo=False,timeout=180)
        try:
            child.expect_exact("TTY_ACTIVE")
            data=frame(text)
            while data:
                size=os.write(child.child_fd,data[:2048])
                assert size>0
                data=data[size:]
            child.expect(pexpect.EOF)
            out=child.before.replace("\r\n","\n")
        except Exception:
            raise RuntimeError("terminal stopped") from None
        finally:child.close(force=True)
        assert child.exitstatus is not None
        if n=="220a" and child.exitstatus:
            kinds=("FileNotFoundError","NotADirectoryError","PermissionError","CalledProcessError","ValueError","RuntimeError","AssertionError","KeyError","TypeError","OSError")
            reason=next((k for k in kinds if "PLAN47_STOP "+k+" " in out),None)
            if not reason:
                reason=next((tag for tag,token in (("DIRTY_TREE","제품 원문이 승인본과 다릅니다"),("UNTRACKED","변경 또는 추가 파일이 있습니다"),("STAGED","등록 대기 중인 변경"),("TOOL","plan47.py"),("T1","APPROVED_SHA")) if token in out),"OTHER")
            mark("PLAN47_STOP_"+reason)
            mark("EXIT_"+str(child.exitstatus))
        return child.exitstatus,out
    for pc,wrong in (("pc3","node2"),("pc2","node3")):
        rc,out=invoke(pc,"241",dict(SLOT=wrong,TENANT=r.tenant,CLOSURE_SHA=linux.closed["ledgerSha256"]))
        assert rc==2 and ("중단: 이 PC의 자리는 "+wrong+"이 아닙니다. 어느 PC인지 다시 봅니다") in out.splitlines()
        mark("WRONG_SLOT_REJECTED_"+pc)
    ctx=dict(trust=TRUST,tenant=r.tenant,epoch=r.epoch,run_block=invoke,
             closure_pin=linux.closed["ledgerSha256"],installation_pin=linux.closed["planSha256"],
             read_pc2_closure=lambda:(linux.ca/base/"closure.json").read_bytes())
    assert verify(ctx) is True
    mark("NB241_BOTH_SAME_DB_BYTES")
    import s9_blocks
    s9_blocks.create(linux,block=invoke)
    mark("PLAN47_READY")
