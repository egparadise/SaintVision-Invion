"""Disposable hosted S6. PC3 pastes the field blocks. PC5 Linux substitutes for Windows."""
import json
import re
from pathlib import Path
from hashlib import sha256
from uuid import UUID

from s5_s8 import BASE, HEX, PY, cmd, need, one, pin, terminal_end
import installation_access as access

LOCAL=Path("/etc/saintvision/handover")
REMOTE=Path("/root/SaintVisionIssuance/handover")
DECISION="Disposable rehearsal, simulated approval for single operator mode."
REASON="Synthetic owner decision for disposable rehearsal"
PINS={('291', 'bash'): 'e3b3180a85b4821439c273d78261348edc24c593434795565d6d64c75feb94e0',
 ('291', 'powershell'): '4828a1f9f9ae1e859c2d91618e130e7d2916f5941157dba9e7c9123169a7279a',
 ('292', 'bash'): '02d31b8be170dbb7a8f0c724e66ed309114f7639d9fa22154858478275e94ac0',
 ('293', 'powershell'): 'd8ac9a29127652e102c0f821d926d5a61fec687cfc3b3580dd602dd9b51d56f5',
 ('294', 'bash'): 'f09046105e1d552c3f7a7c977b617bbdfff8e54a0546b30c6b26f631f982fc41'}

def bind(blocks):
    for k,h in PINS.items():
        need(sha256(blocks[k].encode()).hexdigest()==h,"S6 source "+k[0])
    return blocks

def run_pc3(m,n,steps,**values):
    c=m.c
    bind(m.blocks)
    need(c["product"]==BASE and c["private"]==m.f["dirs"]["pc3"] and
         access.contract(c)[0]=={"WHO":"none"} and m.blocks["T0","bash"]==c["db_blocks"]["T0"],"S6 reviewed install pair")
    script=m.script(n,"pc3",**values)
    def paste():
        rc,log=c["paste"]("pc3",script,steps)
        need(rc==0 and log.splitlines().count("종료 코드 0")==1,"S6 NB-"+n)
        return log
    c["phase"]("S6-NB-"+n)
    if n=="291":return paste()
    with access.session(c):
        log=paste()
    need(c["install_step"]=="close","S6 installation left open")
    return log

def remote_pin(m,p):
    return one("^("+HEX+")  "+re.escape(str(p))+"$",m.call("pc5",cmd("sha256sum",p)))

def screen(m,auth):
    log=run_pc3(m,"291",[],OUT=m.f["auth_out"],AUTH=auth)
    need(one("^AUTH_SEND_READY ("+HEX+")$",log)==auth==pin(LOCAL/"screen/auth-config.js"),"auth output")
    m.carry()
    src=REMOTE/"screen/auth-config.js"
    dst=m.f["screen"]/"auth-config.js"
    need(remote_pin(m,src)==auth,"auth received")
    m.call("pc5","set -eu\numask 077\n"+cmd(PY,"-IB","-c",
        "import pathlib,sys; a,b=map(pathlib.Path,sys.argv[1:]); f=b.open('xb'); f.write(a.read_bytes()); f.close()",src,dst))
    need(remote_pin(m,dst)==auth,"screen deployment")
    print("S6_AUTH_COPY_OK",flush=True)

def enable(m,measurement,result):
    c,f=m.c,m.f
    tenant=c["tenant"]
    uid=f["user_id"]
    doc=LOCAL/"mode-enable/enable.json"
    sig=doc.with_suffix(".sig")
    remote=REMOTE/"mode-enable/enable.json"
    steps=[("소유자의 결정문 한 줄을 적으세요",DECISION),("그 결정의 사유 한 줄을 적으세요",REASON),
           ("한 사람 방식을 켜기로 결정했을 때만 위 USER_ID를 적으세요",uid)]
    fields=dict(TENANT=tenant,MEASUREMENT=measurement,RESULT=result,PRODUCT_DIR=c["private"]/"product-key")
    bind(m.blocks)
    need(access.contract(c)[0]=={"WHO":"none"} and m.blocks["T0","bash"]==c["db_blocks"]["T0"],"S6 reviewed pair")
    c["phase"]("S6-NB-292-empty")
    with access.session(c):
        rc,text=c["paste"]("pc3",m.script("292","pc3",**fields),[(steps[0][0],"")])
        need(rc!=0 and "중단: 적지 않아 멈췄습니다. 아무것도 만들지 않았습니다" in text and
             "Traceback" not in text and not doc.exists() and not (c["private"]/"s6-owner/decision.txt").exists(),"empty input")
    need(c["install_step"]=="close","installation after refusal")
    print("S6_EMPTY_DECISION_STOP_OK",flush=True)
    got=run_pc3(m,"292",steps,**fields)
    digest=one("^ENABLE_READY ("+HEX+")$",got)
    decision=one("^DECISION_SHA ("+HEX+")$",got)
    data=json.loads(doc.read_bytes())
    need(digest==pin(doc) and data["tenant"]==tenant and data["measurementId"]==measurement and
         data["measurementResultSha256"]==result and data["receiptSpki"]==f["receipt_spki"] and
         data["reason"]==REASON and data["decisionSha256"]==decision==sha256((DECISION+"\n").encode()).hexdigest()
         ==pin(c["private"]/"s6-owner/decision.txt"),"enable document")
    m.carry()
    need(remote_pin(m,remote)==digest,"enable received")
    key=REMOTE.parent/"approval-mode/writer-operator/operator.pk8"
    need(key==f["owner_key"],"wrong owner key")
    target=remote.with_suffix(".sig")
    tool=f["repos"]["pc5"]/"tools/approval_mode.py"
    need(remote_pin(m,tool)==pin(c["repo"]/"tools/approval_mode.py"),"PC5 tool")
    with c["spawn"]("pc5","umask 077\n"+cmd(PY,"-IB",tool,"sign-enable","--document",remote,
            "--key",key,"--out",target)) as child:
        child.expect_exact("Key passphrase: ")
        child.sendline(c["answer"]("owner"))
        terminal_end(child)
    sign=remote_pin(m,target)
    m.carry()
    need(pin(sig)==sign,"signature received")
    m.block("157","pc3","APPROVALS_OPEN 0",TENANT=tenant)
    args=dict(TENANT=tenant,ENABLE_HASH=digest,SIGNATURE_HASH=sign)
    expected="SINGLE_ENABLED "+str(data["previousVersion"]+1)+" "+digest
    for prompts in ([("적용하려면 위 조직 UUID를 적으세요",tenant)],[]):
        got=run_pc3(m,"294",prompts,**args)
        need(got.splitlines().count(expected)==1,"mode or replay")
    c.update(requester=str(UUID(data["operatorPersonId"])),mode_version=data["previousVersion"]+1,enable_pin=digest)
    print("S6_ENABLE_AND_RECHECK_OK",flush=True)
