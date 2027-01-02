# NB-347. 컨테이너가 생기기 전 자리의 전달 폴더 보관

86번 NB-340에서 앞 창설 switched를 읽은 뒤, NB-220a 전이다. 총괄의 별도 지시와 사용자 고지 뒤에만 진행한다. 기존 컨테이너와 기동 기록이 있는 자리는 42번을 쓴다. 다섯 자리를 동시에 확인할 때도 carry와 노드 생성, 기동, 볼륨 변경, 다른 창의 보관 작업은 중지한다. 모든 화면 값은 비공개로 둔다.

1. PC3에서 42번 NB-206을 통과하고 아래 만료 확인을 한다. 서버 정지·배정 차단과 실제 DB 시각을 읽는다. 다섯 GATE 줄은 사람이 PC3 화면에서 바로 옮긴다. 마지막 해시는 오타를 잡는다. 화면을 보지 않고 받은 값은 쓰지 않는다. 10분이 지나면 PC3에서 새로 읽는다.
2. PC5 Docker Desktop의 Linux 엔진을 사용할 수 있어야 한다. 네 Linux PC와 PC5에서 각각 아래 자기 블록을 look으로 먼저 붙여 다섯 결과를 한 표에 적는다. NB-347과 FILES_SHA256이 나오면 생성 전 자리다. use NB-207 또는 use NB-208이면 이 블록의 keep은 금지한다. 해당 자리의 42번 stop과 keep을 차례로 한다. ALREADY_KEPT이면 RECOVERY_KEPT 줄과 kept-작업번호-자리 폴더를 확인한 뒤 42번 names를 쓴다. KEEP_PENDING이면 기존 NB-207 또는 NB-208 keep을 같은 값으로 다시 한다. 이 두 표시는 NB-347 keep 대상이 아니다. PC5 볼륨 안의 보관 도중 기록은 이 블록에서 볼 수 없다. PC5에서 creation trace only가 나와도 NB-208 keep을 시작한 기록이 있으면 같은 값으로 NB-208 keep을 다시 한다. 시작 기록이 없으면 멈추고 알린다. creation trace only는 컨테이너 없이 기록·임시 폴더·볼륨만 남은 경우다. 지금은 이 경우를 잇는 절차가 없다. 위 PC5 재개 조건을 제외하고 이 표시가 나오거나 다른 오류로 판단할 수 없으면 모두 멈추고 알린다. 이 검사로 이미 없어진 과거의 흔적까지 증명할 수 없으므로 작업 기록에도 생성 이력이 없어야 한다.
3. 생성된 자리 전부 RECOVERY_KEPT를 본 뒤 PC3에서 만료 확인을 다시 한다. 생성된 자리에는 NB-207 또는 NB-208 names, 생성 전 자리에는 새 GATE와 자기 look의 FILES_SHA256으로 아래 keep을 쓴다. plan-full, history-full, bundles 중 그 자리에 있는 것만 handover-kept/앞 작업 번호 아래로 옮긴다. limits는 옮기지 않는다. 중간에 창이 끊기면 PC3에서 재확인하고 처음 적은 FILES_SHA256으로 계속한다. 다른 해시를 대신 넣지 않는다.
4. 다섯 RECOVERY_NAMES_FREE와 앞 작업 번호, 옮기기 전후 같은 해시를 확인한다. PC5 carry가 CARRIED 0이어야 한다. NB-340을 다시 읽어 앞 창설 switched와 새 계획 없음을 보고 45번으로 간다. 승계 후에 PC5가 생성 전 자리였다면 NB-209가 아니라 S12의 첫 PC5 생성 절차를 쓴다.

### PC3 만료 확인 (root, NB-T0·T1, NB-256 조회 창을 닫고)

```bash
( start || exit
PREVIOUS='<NB-206 앞 원문 경로>'
PIN='<NB-206 앞 원문 SHA256>'
files "$PREVIOUS"; filled "$PIN"
cd -P -- "${REPO:?}"
[[ $(id -u) = 0 && $PWD = "$REPO" && ${APPROVED_SHA:?} = 825de23c349467ee959921bf426ded0194bdb7a8 && $(git rev-parse HEAD) = "$APPROVED_SHA" ]] || { echo '중단: root와 승인 제품 폴더를 확인하세요'; exit 2; }
dirty=$(git status --porcelain --untracked-files=all --ignored -- . ':(top,exclude)fieldtrial')
flags=$(git ls-files -v)
if [[ -n $dirty || -z $flags || $flags =~ (^|$'\n')[^H] ]]; then echo '중단: 제품 변경'; exit 2; fi
env -i PATH=/usr/bin:/bin PYTHONPATH="$REPO:$REPO/tools:$REPO/services/control-plane/src:$REPO/src:$REPO/deploy/lan" PYTHONDONTWRITEBYTECODE=1 "${PYTHON_BIN:?}" -B - "$PREVIOUS" "$PIN" <<'PY'
import sys, json, hashlib, time, subprocess
from pathlib import Path
from uuid import UUID
from datetime import datetime
from node_transition_approval import secure, TRUST, require, unique
from node_writer_evidence import evidence
from node_authority import lock_mode,SINGLE
from node_overlap_authorization import utc
import psycopg
def sha(b): return hashlib.sha256(b).hexdigest()
def read(p):
    m=secure(p).stat()
    require(p.is_file() and m.st_nlink==1 and not m.st_mode&0o077,"protected file")
    return p.read_bytes()
def load(b): return json.loads(b,object_pairs_hook=unique)
def gate():
    old,expected=Path(sys.argv[1]),sys.argv[2]
    dsn=Path("/etc/saintvision/founding-server/admin.dsn")
    raw=read(old)
    require(sha(raw)==expected,"founding pin")
    doc=load(raw)
    op=doc["operation"]
    require(str(UUID(op))==op,"operation")
    plan=read(TRUST/"founding"/op/"plan.json")
    require(sha(plan)==doc["planDigest"] and load(plan)["operation"]==op,"plan pin")
    subprocess.run([sys.executable,"-B","tools/node_founding_status.py","--approval",old,"--dsn-file",dsn,
        "--expect","switched","--json"],check=True,capture_output=True,stdin=subprocess.DEVNULL)
    with psycopg.connect(read(dsn).decode().strip(),connect_timeout=5) as db:
        report=evidence(db,doc["tenant"])
        require(report["epoch"]==doc["epoch"],"epoch")
        with db.transaction(force_rollback=True):
            db.execute("SELECT set_config('inv.tenant_id',%s,true)",(doc["tenant"],))
            mode=lock_mode(db,doc["tenant"])
            (version,key,kind,num,now),=db.execute("SELECT gate_version,approval_id::text,gate_mode,gate_mode_version,clock_timestamp() FROM sv_transition.approved_kill(%s,%s)",(doc["tenant"],doc["epoch"])).fetchall()
            require(mode==(kind,num) and kind==SINGLE and [version,key]==doc["kill"],"changed approval")
    receipt=load(read(TRUST/"founding"/op/"plan-signatures.json"))["receipt"]
    end=min(utc(doc["expires"]),utc(load(plan)["expires"]),utc(receipt["expires"]))
    print("DB_TIME",now.isoformat(),"EXPIRES",end.isoformat())
    if now<end: raise SystemExit("NOT_EXPIRED")
    require(read(old)==raw and abs(now.timestamp()-time.time())<=60,"time or document changed")
    print("STOPPED BLOCKED EXPIRED",op)
    for i in range(1,6):
        slot="node"+str(i)
        row=".".join([slot,op,expected,sha(plan),doc["members"][slot]["id"],str(int(now.timestamp())),str(int(end.timestamp()))])
        print("GATE",slot,row+"."+sha(row.encode()))
try: gate()
except Exception as exc: raise SystemExit("STOP switched / stop / approved kill / DB time / files: "+type(exc).__name__) from None
PY
)
```

DB_TIME이 EXPIRES 이상, STOPPED BLOCKED EXPIRED와 다섯 GATE, 종료 코드 0을 본다. NOT_EXPIRED이면 아무것도 옮기지 않는다. 각 GATE 줄에서 자리 이름 다음의 점으로 이어진 한 덩어리만 쓴다.

### Linux 자리마다 (root, NB-T0·T1)

```bash
( start || exit
STEP='<look 또는 keep>'
GATE='<PC3의 이 자리 GATE>'
EXPECT='<look이면 none, keep이면 처음 FILES_SHA256>'
filled "$STEP" "$GATE" "$EXPECT"
"${PYTHON_BIN:?}" -I -B -X utf8 - "${REPO:?}" "$STEP" "$GATE" "$EXPECT" <<'PY'
import os,sys,json,stat,hashlib,time,ctypes,re,subprocess,tarfile,io
from pathlib import Path
from uuid import UUID
repo,step,ticket,want=sys.argv[1:]
repo=Path(repo)
def need(ok,msg):
    if not ok: raise SystemExit("STOP "+msg)
def sha(b): return hashlib.sha256(b).hexdigest()
def run(*a):
    return subprocess.run(a,stdin=subprocess.DEVNULL,capture_output=True,check=True,timeout=45).stdout
def git(*a): return run("git","-C",str(repo),*a).strip()
need(repo.is_absolute() and repo.resolve()==repo and Path(git("rev-parse","--show-toplevel").decode())==repo and
     git("rev-parse","HEAD")==b"825de23c349467ee959921bf426ded0194bdb7a8" and
     not git("status","--porcelain","--untracked-files=all","--ignored","--","tools") and
     all(x.startswith(b"H ") for x in git("ls-files","-v","--","tools").splitlines()),"product checkout")
sys.path.insert(0,str(repo/"tools"))
from pc5_manager import engine,VOLUME
from node_transition_approval import unique,NODE
win=os.name=="nt"
if win:
    from node_bootstrap_windows import secure,TRUST as root
else:
    from node_transition_approval import secure
    need(os.geteuid()==0,"root")
    root=Path("/etc/saintvision")
os.umask(0o077)
have=os.path.lexists
def check(p,d=False,bundle=False):
    m=secure(p).lstat()
    need((stat.S_ISDIR(m.st_mode) if d else stat.S_ISREG(m.st_mode) and m.st_nlink==1 and m.st_size<=16777216)
        and (win or m.st_gid==0 and (not m.st_mode&0o022 if bundle else stat.S_IMODE(m.st_mode)==(0o700 if d else 0o600))),"owner / mode / link")
    return p
def load(b): return json.loads(b,object_pairs_hook=unique)
def docker(*a): return run(*engine(),*a)
def fresh():
    need(end<=issued and -60<=time.time()-issued<=600,"expired or invalid gate, repeat PC3")
def clear():
    reason="use NB-208" if win else "use NB-207"
    marker=root/"node5" if win else Path("/srv/saintvision-node")/slot
    top=marker.parent
    trace=done=False
    if have(top):
        secure(top) if win else None
        if not win:
            for path in [top.parent,top]:
                m=path.lstat()
                need(stat.S_ISDIR(m.st_mode) and m.st_uid==0 and not m.st_mode&0o022,"node directory")
        kept=top/("kept-"+op+"-"+slot)
        partial=top/(".keeping-"+op+"-"+slot)
        need(not (have(kept) and have(partial)),"both archive paths exist, notify coordinator")
        if have(kept):
            check(kept,True)
            need(not have(marker),"KEEP_PENDING repeat "+reason+" keep")
            done=True
        if have(partial):
            check(partial,True)
            raise SystemExit("KEEP_PENDING repeat "+reason+" keep")
        trace=have(marker) or any(p.name.startswith(("node5.new-","kept-"+op+"-node5")) if win else
             p.name.startswith((".new.",".keeping-"+op+"-","kept-"+op+"-")) for p in top.iterdir())
    volumes=docker("volume","ls","--format","{{.Name}}").decode().splitlines()
    trace=trace or VOLUME in volumes
    for name in volumes:
        (volume,)=load(docker("volume","inspect",name))
        need(volume["Name"]==name,"volume identity")
        device=(volume.get("Options") or {}).get("device","")
        trace=trace or (volume.get("Labels") or {}).get("saintvision.founding")==approval or (device and not win and overlap(device,marker))
    blocked="KEEP_PENDING repeat "+reason+" keep" if done else reason
    for cid in docker("container","ls","-aq","--no-trunc").decode().split():
        row,=load(docker("container","inspect",cid))
        need(row["Id"]==cid,"container identity")
        command=(row["Config"]["Cmd"] or [])+(row["Config"]["Entrypoint"] or [])
        need(not any(node in s for s in command) and node not in row["Name"] and
             (row["Config"].get("Labels") or {}).get("saintvision.founding")!=approval,blocked+" / container")
        for m in row["Mounts"]:
            need(m.get("Name")!=VOLUME and (win or not overlap(m.get("Source"),marker)),blocked+" / mount")
    if done: raise SystemExit("ALREADY_KEPT check RECOVERY_KEPT then "+reason+" names")
    need(not trace,"creation trace only: stop and notify coordinator")
def overlap(source,p):
    if not source or not Path(source).is_absolute(): return False
    q=Path(source).resolve()
    return q==p or q in p.parents or p in q.parents
def snapshot():
    for d in (src,dst.parent,dst):
        if have(d): check(d,True)
    if have(dst): need({p.name for p in dst.iterdir()}<=set(names),"unknown archive entry")
    records={}
    items={}
    for name in names:
        found=[d/name for d in (src,dst) if have(d/name)]
        need(len(found)<2,"duplicate "+name)
        if not found: continue
        p=items[name]=check(found[0],True)
        records[name+"/"]=""
        def walk(at):
            for child in at.iterdir():
                if child.is_dir(): walk(check(child,True)); continue
                b=check(child,bundle=name=="bundles" and child.suffix==".tar").read_bytes()
                records[child.relative_to(p.parent).as_posix()]=sha(b)
                if name=="bundles" and child.suffix==".tar":
                    need(re.fullmatch(r"node[1-5]",child.stem),"bundle name")
                    with tarfile.open(fileobj=io.BytesIO(b),mode="r:") as t:
                        candidates=[m for m in t if m.name==child.stem+"/founding.json"]
                        need(len(candidates)==1 and candidates[0].isfile() and candidates[0].size<=65536
                             and sha(t.extractfile(candidates[0]).read())==approval,"bundle identity")
                if name=="bundles" and child.name=="founding.json": need(sha(b)==approval,"bundle original")
        walk(p)
    if "plan-full" in items: need(records.get("plan-full/plan.json")==plan,"other plan")
    need("history-full" not in items or "plan-full" in items,"unbound history")
    if "bundles" in items: need(any(k.startswith("bundles/") and k.endswith(".tar") for k in records),"incomplete bundles")
    return items,sha(json.dumps([op,slot,records],sort_keys=True,separators=(",",":")).encode())
def sync(d):
    if not win:
        fd=os.open(d,os.O_DIRECTORY)
        try: os.fsync(fd)
        finally: os.close(fd)
def move(p,q):
    if win:
        need(ctypes.windll.kernel32.MoveFileExW(ctypes.c_wchar_p(str(p)),ctypes.c_wchar_p(str(q)),8),"exclusive move")
    else:
        need(ctypes.CDLL(None).renameat2(-100,os.fsencode(p),-100,os.fsencode(q),1)==0,"exclusive rename")
    sync(p.parent); sync(q.parent)
def main():
    global slot,op,approval,plan,node,issued,end,src,dst,names
    slot,op,approval,plan,node,issued,end,digest=ticket.split(".")
    need(sha(ticket.rsplit(".",1)[0].encode())==digest and str(UUID(op))==op and NODE.fullmatch(node)
         and re.fullmatch("node5" if win else "node[1-4]",slot) and re.fullmatch("[0-9a-f]{128}",approval+plan)
         and len(approval)==64 and step in ("look","keep"),"wrong gate / slot / action")
    issued,end=int(issued),int(end)
    fresh()
    check(root,True) if win else secure(root)
    need(load(check(root/"founding-node/public"/(slot+".json")).read_bytes())["id"]==node,"wrong PC")
    src=root/"handover"
    dst=root/"handover-kept"/op
    names=("plan-full","history-full","bundles")
    clear()
    items,before=snapshot()
    print("NB-347",slot,op,"FILES_SHA256",before,*items)
    if step=="look": return
    need(want==before,"changed since look")
    for p in (dst.parent,dst):
        if not have(p): p.mkdir(); sync(p.parent)
        check(p,True)
    for name,p in items.items():
        if p.parent==dst: continue
        fresh(); clear()
        need(snapshot()[1]==before,"changed before rename")
        move(p,dst/name)
        need(snapshot()[1]==before,"changed after rename")
    result,after=snapshot()
    need(all(p.parent==dst for p in result.values()) and before==after,"incomplete")
    print("RECOVERY_NAMES_FREE",slot,op,after)
try: main()
except Exception as exc: raise SystemExit("STOP file, ACL, engine or gate: "+type(exc).__name__) from None
PY
)
```

### PC5 (Windows PowerShell 5.1, 사용자의 창)

```powershell
& {
$ErrorActionPreference = 'Stop'
$python = '<NB-151c에 쓰는 승인 Python 절대 경로>'
$repo = '<후보 저장소 절대 경로>'
$step = '<look 또는 keep>'
$gate = '<PC3의 node5 GATE>'
$expect = '<look이면 none, keep이면 처음 FILES_SHA256>'
if (($python+$repo+$step+$gate+$expect) -match '[<>]' -or -not [IO.Path]::IsPathRooted($python) -or -not (Test-Path -LiteralPath $python -PathType Leaf)) { throw '중단: 입력과 Python을 확인하세요' }
$OutputEncoding = [Text.UTF8Encoding]::new($false)
@'
import os,sys,json,stat,hashlib,time,ctypes,re,subprocess,tarfile,io
from pathlib import Path
from uuid import UUID
repo,step,ticket,want=sys.argv[1:]
repo=Path(repo)
def need(ok,msg):
    if not ok: raise SystemExit("STOP "+msg)
def sha(b): return hashlib.sha256(b).hexdigest()
def run(*a):
    return subprocess.run(a,stdin=subprocess.DEVNULL,capture_output=True,check=True,timeout=45).stdout
def git(*a): return run("git","-C",str(repo),*a).strip()
need(repo.is_absolute() and repo.resolve()==repo and Path(git("rev-parse","--show-toplevel").decode())==repo and
     git("rev-parse","HEAD")==b"825de23c349467ee959921bf426ded0194bdb7a8" and
     not git("status","--porcelain","--untracked-files=all","--ignored","--","tools") and
     all(x.startswith(b"H ") for x in git("ls-files","-v","--","tools").splitlines()),"product checkout")
sys.path.insert(0,str(repo/"tools"))
from pc5_manager import engine,VOLUME
from node_transition_approval import unique,NODE
win=os.name=="nt"
if win:
    from node_bootstrap_windows import secure,TRUST as root
else:
    from node_transition_approval import secure
    need(os.geteuid()==0,"root")
    root=Path("/etc/saintvision")
os.umask(0o077)
have=os.path.lexists
def check(p,d=False,bundle=False):
    m=secure(p).lstat()
    need((stat.S_ISDIR(m.st_mode) if d else stat.S_ISREG(m.st_mode) and m.st_nlink==1 and m.st_size<=16777216)
        and (win or m.st_gid==0 and (not m.st_mode&0o022 if bundle else stat.S_IMODE(m.st_mode)==(0o700 if d else 0o600))),"owner / mode / link")
    return p
def load(b): return json.loads(b,object_pairs_hook=unique)
def docker(*a): return run(*engine(),*a)
def fresh():
    need(end<=issued and -60<=time.time()-issued<=600,"expired or invalid gate, repeat PC3")
def clear():
    reason="use NB-208" if win else "use NB-207"
    marker=root/"node5" if win else Path("/srv/saintvision-node")/slot
    top=marker.parent
    trace=done=False
    if have(top):
        secure(top) if win else None
        if not win:
            for path in [top.parent,top]:
                m=path.lstat()
                need(stat.S_ISDIR(m.st_mode) and m.st_uid==0 and not m.st_mode&0o022,"node directory")
        kept=top/("kept-"+op+"-"+slot)
        partial=top/(".keeping-"+op+"-"+slot)
        need(not (have(kept) and have(partial)),"both archive paths exist, notify coordinator")
        if have(kept):
            check(kept,True)
            need(not have(marker),"KEEP_PENDING repeat "+reason+" keep")
            done=True
        if have(partial):
            check(partial,True)
            raise SystemExit("KEEP_PENDING repeat "+reason+" keep")
        trace=have(marker) or any(p.name.startswith(("node5.new-","kept-"+op+"-node5")) if win else
             p.name.startswith((".new.",".keeping-"+op+"-","kept-"+op+"-")) for p in top.iterdir())
    volumes=docker("volume","ls","--format","{{.Name}}").decode().splitlines()
    trace=trace or VOLUME in volumes
    for name in volumes:
        (volume,)=load(docker("volume","inspect",name))
        need(volume["Name"]==name,"volume identity")
        device=(volume.get("Options") or {}).get("device","")
        trace=trace or (volume.get("Labels") or {}).get("saintvision.founding")==approval or (device and not win and overlap(device,marker))
    blocked="KEEP_PENDING repeat "+reason+" keep" if done else reason
    for cid in docker("container","ls","-aq","--no-trunc").decode().split():
        row,=load(docker("container","inspect",cid))
        need(row["Id"]==cid,"container identity")
        command=(row["Config"]["Cmd"] or [])+(row["Config"]["Entrypoint"] or [])
        need(not any(node in s for s in command) and node not in row["Name"] and
             (row["Config"].get("Labels") or {}).get("saintvision.founding")!=approval,blocked+" / container")
        for m in row["Mounts"]:
            need(m.get("Name")!=VOLUME and (win or not overlap(m.get("Source"),marker)),blocked+" / mount")
    if done: raise SystemExit("ALREADY_KEPT check RECOVERY_KEPT then "+reason+" names")
    need(not trace,"creation trace only: stop and notify coordinator")
def overlap(source,p):
    if not source or not Path(source).is_absolute(): return False
    q=Path(source).resolve()
    return q==p or q in p.parents or p in q.parents
def snapshot():
    for d in (src,dst.parent,dst):
        if have(d): check(d,True)
    if have(dst): need({p.name for p in dst.iterdir()}<=set(names),"unknown archive entry")
    records={}
    items={}
    for name in names:
        found=[d/name for d in (src,dst) if have(d/name)]
        need(len(found)<2,"duplicate "+name)
        if not found: continue
        p=items[name]=check(found[0],True)
        records[name+"/"]=""
        def walk(at):
            for child in at.iterdir():
                if child.is_dir(): walk(check(child,True)); continue
                b=check(child,bundle=name=="bundles" and child.suffix==".tar").read_bytes()
                records[child.relative_to(p.parent).as_posix()]=sha(b)
                if name=="bundles" and child.suffix==".tar":
                    need(re.fullmatch(r"node[1-5]",child.stem),"bundle name")
                    with tarfile.open(fileobj=io.BytesIO(b),mode="r:") as t:
                        candidates=[m for m in t if m.name==child.stem+"/founding.json"]
                        need(len(candidates)==1 and candidates[0].isfile() and candidates[0].size<=65536
                             and sha(t.extractfile(candidates[0]).read())==approval,"bundle identity")
                if name=="bundles" and child.name=="founding.json": need(sha(b)==approval,"bundle original")
        walk(p)
    if "plan-full" in items: need(records.get("plan-full/plan.json")==plan,"other plan")
    need("history-full" not in items or "plan-full" in items,"unbound history")
    if "bundles" in items: need(any(k.startswith("bundles/") and k.endswith(".tar") for k in records),"incomplete bundles")
    return items,sha(json.dumps([op,slot,records],sort_keys=True,separators=(",",":")).encode())
def sync(d):
    if not win:
        fd=os.open(d,os.O_DIRECTORY)
        try: os.fsync(fd)
        finally: os.close(fd)
def move(p,q):
    if win:
        need(ctypes.windll.kernel32.MoveFileExW(ctypes.c_wchar_p(str(p)),ctypes.c_wchar_p(str(q)),8),"exclusive move")
    else:
        need(ctypes.CDLL(None).renameat2(-100,os.fsencode(p),-100,os.fsencode(q),1)==0,"exclusive rename")
    sync(p.parent); sync(q.parent)
def main():
    global slot,op,approval,plan,node,issued,end,src,dst,names
    slot,op,approval,plan,node,issued,end,digest=ticket.split(".")
    need(sha(ticket.rsplit(".",1)[0].encode())==digest and str(UUID(op))==op and NODE.fullmatch(node)
         and re.fullmatch("node5" if win else "node[1-4]",slot) and re.fullmatch("[0-9a-f]{128}",approval+plan)
         and len(approval)==64 and step in ("look","keep"),"wrong gate / slot / action")
    issued,end=int(issued),int(end)
    fresh()
    check(root,True) if win else secure(root)
    need(load(check(root/"founding-node/public"/(slot+".json")).read_bytes())["id"]==node,"wrong PC")
    src=root/"handover"
    dst=root/"handover-kept"/op
    names=("plan-full","history-full","bundles")
    clear()
    items,before=snapshot()
    print("NB-347",slot,op,"FILES_SHA256",before,*items)
    if step=="look": return
    need(want==before,"changed since look")
    for p in (dst.parent,dst):
        if not have(p): p.mkdir(); sync(p.parent)
        check(p,True)
    for name,p in items.items():
        if p.parent==dst: continue
        fresh(); clear()
        need(snapshot()[1]==before,"changed before rename")
        move(p,dst/name)
        need(snapshot()[1]==before,"changed after rename")
    result,after=snapshot()
    need(all(p.parent==dst for p in result.values()) and before==after,"incomplete")
    print("RECOVERY_NAMES_FREE",slot,op,after)
try: main()
except Exception as exc: raise SystemExit("STOP file, ACL, engine or gate: "+type(exc).__name__) from None
'@ | & $python -I -B -X utf8 - $repo $step $gate $expect
if ($LASTEXITCODE -ne 0) { throw '중단: 위 사유를 확인하고 지우지 않은 채 알리세요' }
'종료 코드 0'
}
```
