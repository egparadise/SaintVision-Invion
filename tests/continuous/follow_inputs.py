"""Only disposable S0-S4. Answers come from the producing step or synthetic operator."""
from pathlib import Path
import hashlib,re,shlex,secrets
from preparation import render
from continuity import require
from s1_s4 import paste,remote,confirm_target

def run(c,pc,n,fields,steps=(),accept=None):
    c["phase"]("NB-"+n+"-"+pc)
    body=c["parts"][n,1]
    if n=="326" and accept:
        require(accept in ("same","unknown"),"disk choice")
        body=body.replace("ACCEPT='none'","ACCEPT='"+accept+"'")
    f=c["prepared"][pc]
    header=c["db_blocks"]["T0"]+"\n"
    if n!="326":
        header+=render(c["db_blocks"]["T1"],REPO=f["repo"],APPROVED_SHA=c["product"],PRIVATE=c["private"])+"\n"
    rc,out=c["prompt"](pc,header+render(body,**fields),steps)
    rows=out.replace("\r","").splitlines()
    if n=="326" and accept is None and rc==2:
        status,=re.findall(r"(?m)^DISK (same|unknown)$",out.replace("\r",""))
        require(rows.count("종료 코드 2")==1,"disk rejection")
        c["surrogates"].append("NB-326 synthetic disk decision "+status+" on disposable PC4 only")
        return run(c,pc,n,fields,accept=status)
    require(rc==0 and rows.count("종료 코드 0")==1,"field result "+n)
    return rows

def recovery(c):
    g="trial-"+c["epoch"]
    for pc in ("pc2","pc3","pc4"):
        for n in ["identity315.py"]+(["inputs.py"] if pc=="pc3" else []):
            data=Path(__file__).with_name(n).read_bytes()
            pin=hashlib.sha256(data).hexdigest()
            require(remote(c,pc,"set -C\ncat >/root/"+n+"\nsha256sum </root/"+n,data.decode()).split()==[pin,"-"],"tool transfer")
    secret=secrets.token_hex(32)
    response=("PC2 recovery: ",secret)
    def pair(lines):
        record,=[r.split() for r in lines if re.fullmatch("age1[a-z0-9]{58} [a-f0-9]{64}",r)]
        return record
    two,x=pair(run(c,"pc2","315",dict(G=g),confirm_target("PC2")+[response]*3))
    four,y=pair(run(c,"pc4","316",dict(G=g,TWO=two),confirm_target("PC4")))
    src=Path("/etc/saintvision/pc4-recovery/identity.age")
    dest=Path("/root/recovery-input/identity.age")
    for pc in ("pc3","pc2"):remote(c,pc,"mkdir -m700 /root/recovery-input")
    c["copy"]("pc4",src,"pc3",dest,y)
    c["copy"]("pc3",dest,"pc2",dest,y)
    lines=run(c,"pc2","317",dict(G=g,TWO=two,FOUR=four,A=x,B=y,FROM=dest,DEST="none"),confirm_target("PC2")+[response])
    require(lines.count(four)==1,"escrow public")
    c["recovery_public"]=four

def bind(c):
    from db_stages import pin
    db=c["private"]/"new-base.json"
    steps=[("조직 UUID ",c["tenant"]),("승인된 issuer ",c["issuer"]),("운영자 OWNER_ID ",c["login_owner"])]+confirm_target("PC3")
    lines=run(c,"pc3","318",dict(PIN=c["admin_pin"],DBFILE=db,DBPIN=pin(db)),steps)
    row,=[r for r in lines if re.fullmatch("REQUESTER_BOUND (issue|reuse) [a-f0-9]{64}",r)]
    c["requester_pin"]=row.split()[-1]

def show(c):
    x,=[r for r in run(c,"pc3","319",dict(PIN=c["requester_pin"])) if re.fullmatch("[0-9a-f-]{36}",r)]
    return x

def move(c,step):
    fields=dict.fromkeys(("DB","DB_NAME","OUT","PIN"),"none")
    steps=[]
    if step=="old":
        fields.update(DB=c["old_args"]["DB"],DB_NAME=c["old_args"]["DB_NAME"])
        steps=[("옛 DB의 postgres 암호(화면에 나오지 않음): ",c.pop("fixture_old_answer")())]
    elif step=="new":fields.update(OUT=c["env_file"].parent,PIN=c["data_services_pin"])
    rows=run(c,"pc3","323",dict(fields,STEP=step),steps)
    name=step.removeprefix("close-")
    if name!=step:
        require("MOVE_DB_CLOSED "+name in rows,"close move")
        return
    require(any(x.startswith("MOVE_DB_OPEN "+name+" ") for x in rows),"open move")
    for item in ("service","pass"):
        path=Path("/run/sv-move-db")/name/item
        require(item+"='"+str(path)+"'" in rows,"move path")
        c["targets"][name][item]=path

def restore(c,step):
    args=dict(NAME="sv-move-check-1",STEP=step,PACKAGE=c["restore_package"],OLD_DB_BYTES=c["source_size"])
    rows=run(c,"pc4","328",args)
    require("PC4_MOVE_DB_"+("READY" if step=="up" else "STOPPED")+" "+args["NAME"] in rows,"restore DB")

def wal(c,home,recipient,host,top):
    fields=dict(WHO="runner",TOP=home,RECIPIENT=recipient,MIN_FREE=2,FAR_HOST=host,FAR_TOP=top)
    body=c["parts"]["324",1]
    require(body.count("sv-archive@<")==1,"offsite field")
    from ipaddress import IPv4Address
    ip=str(IPv4Address(host.split("@")[1]))
    require(host=="sv-archive@"+ip,"address")
    fields.pop("FAR_HOST")
    c["phase"]("NB-324-pc3")
    t=c["db_blocks"]["T0"]+"\n"+render(c["db_blocks"]["T1"],REPO=c["repo"],PRIVATE=c["private"],APPROVED_SHA=c["product"])+"\n"
    rc,out=c["prompt"]("pc3",t+render(body,**fields).replace("sv-archive@<PC4의 주소>",host),())
    require(rc==0 and "BACKUP_FOLDERS_READY runner" in out.splitlines() and "종료 코드 0" in out.splitlines(),"backup inputs")

def receipt(c,store):
    rows=run(c,"pc4","326",dict(DISK=store.parent.parent,USE=store.name))
    require("RECEIPT_STORE_READY "+store.name in rows and "STORE='"+str(store)+"'" in rows,"receipt store")


def before_stop(c):
    body=c["parts"]["276a",1]
    body=body[:body.index('SYNC="$(timedatectl')]+"SYNC=yes AUTO=yes\n"+body[body.index('[ "$SYNC $AUTO"'):]
    c["surrogates"].append("NB-276 shared hosted kernel clock, Linux free space only")
    for pc in ("pc3","pc4","pc1","pc2"):
        c["phase"]("NB-276a-clock-surrogate-"+pc)
        script=render(body,PC=pc.upper(),OLD=c["old_args"]["DB"] if pc=="pc3" else "-",BYTES=c["source_size"] if pc=="pc4" else "-")
        rc,out=c["prompt"](pc,c["db_blocks"]["T0"]+"\n"+script,())
        require(rc==0 and "BEFORE_STOP_OK "+pc.upper()+" " in out and "종료 코드 0" in out.splitlines(),"before stop")
        if pc=="pc3":c["source_size"],=re.findall(r"(?m)^OLD_DB_BYTES ([1-9]\d{5,13})\r?$",out)
    require(int(remote(c,"pc5","df -B1 --output=avail /root | tail -1"))>=5*2**30,"PC5 trial space")

def clock(c):
    c["phase"]("NB-279-shared-clock-surrogate")
    readings=[int(remote(c,pc,"date +%s")) for pc in ("pc1","pc2","pc3","pc4","pc5")]
    require(max(readings)-min(readings)<=10,"trial clock spread")

def h2(c,params,first,step,cid=None,pin=None):
    from db_stages import pin as digest
    c["phase"]("NB-333-trial-pin" if step=="initial" else "NB-334-"+step)
    origin=c["parts"]["333",1]
    env=dict(params)
    if cid:env.update(IDP_ID=cid,S0_LOGIN_ID=cid)
    if step=="initial":
        original="1b3d91d81253c994d91fcc34b8accd80c4f7886b79914d1a3773e4ea230467a1"
        require(origin.count(original)==1 and first["pin"]==digest(Path("/opt/saintvision/r7.sha256")),"synthetic R7 pin")
        body=origin.replace(original,first["pin"])
        steps=[("S1 JOB 절대 경로 ",str(first["job"])),("NB-156c META ",digest(first["job"]/"cipher.sha256")),("NB-332 PLAIN ",first["restored"]),("LOGIN_BACKUP_OK 옛 번호 ",first["container"]),("격리 복원과 정리 완료 때만 ISOLATED_OK ","ISOLATED_OK"),("변경 동결 확인 때만 YES ","YES")]
        name,expected="H2_CIPHER",params["H2_CIPHER"]
    else:
        body=origin[origin.index("sv_h2_input()"):origin.index("sv_h2_initial()")]+render(c["parts"]["334",1],STEP=step)
        if step=="plan":
            name,expected="H2_PLAN",params["H2_PLAN"]
            steps=[("H2_READY 해시 ",expected)]
        elif step=="package":
            name,expected="H2_R8_SHA",pin
            steps=[("새 번호 ",cid),("승인한 8판 해시 ",pin)]
        else:
            name,expected="H2_LOGIN_VERIFIED",cid
            steps=[(step+" 번호 ",cid),("로그인 및 종료 확인 때만 LOGIN_OK ","LOGIN_OK")]
    env.pop(name,None)
    prefix=c["db_blocks"]["T0"]+"\n"+"".join("export "+k+"="+shlex.quote(str(v))+"\n" for k,v in env.items())
    rc,out=c["prompt"]("pc3",prefix+body+'[ "$?" = 0 ] && [ "$'+name+'" = '+shlex.quote(expected)+' ]\n',steps)
    marker="H2_INPUT_OK"+("" if step=="initial" else " "+step)
    require(rc==0 and out.count(marker)==1 and out.split(steps[-1][0])[-1].lstrip("\r\n").splitlines()[:1]==[marker],"H2 export "+step)

