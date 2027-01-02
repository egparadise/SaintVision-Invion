# 86. 창설 등록 뒤 4시간을 넘겼을 때 (PC3)

총괄이 사용자에게 알리고 승계를 지시한 경우만 쓴다. 서버 정지와 배정 차단을 유지한다. DB를 되돌리거나 노드를 켜지 않는다. prepared, complete, 기한 안의 switched에는 쓰지 않는다. 시간이 모자라도 기다림이나 검사를 줄이지 않는다. PC5에서 연 PC3 root 창에 붙인다. 새 PC5 명령은 없다.

## NB-340 현재 위치 읽기

NB-T0 → NB-T1 → NB-180 check. NB-256 state로 만든 뒤 교체한 admin.dsn을 그대로 쓴다. state를 다시 하지 않는다. 승인 표를 읽을 때만 NB-256 open(LEDGER는 S4의 창설 표 계정 포함, WHO는 none)을 먼저 하고 조회·명령 직후 close한다. 대기하거나 자리를 떠나기 전, 실패 때도 닫는다. 아래에서 **조회 창**은 이렇게 열고 닫는 구간이다. NB-340, 341, 342, 344, 345는 조회 창에서 한다. NB-343과 346은 닫고 한다. 한 창에서 아래 함수가 유지된다. 창을 잃으면 처음부터 같은 값으로 NB-340을 붙인다. 세 칸은 처음 조사한 자료의 기록에서 가져온다. 화면 값과 해시는 비공개로 보관한다.

```bash
sv_succession() (
start || exit
umask 077
PREVIOUS='<NB-206에 쓴 앞 창설 원문 절대 경로>'
PREVIOUS_SHA='<NB-206에서 대조한 앞 창설 SHA256>'
EVIDENCE='<NB-206에 쓴 증거 폴더 절대 경로>'
filled "$PREVIOUS" "$PREVIOUS_SHA" "$EVIDENCE" "$@"
files "$PREVIOUS" "$EVIDENCE/confirmed.json"
[[ $(id -u) = 0 && ${APPROVED_SHA:?} = 825de23c349467ee959921bf426ded0194bdb7a8 && $PREVIOUS_SHA =~ ^[0-9a-f]{64}$ ]] || { echo '중단: root, 제품 번호와 앞 원문 해시를 확인하세요' >&2; exit 2; }
cd -P -- "${REPO:?}"
[[ $PWD = "$REPO" && $(git rev-parse HEAD) = "$APPROVED_SHA" && $(git rev-parse --show-toplevel) = "$REPO" ]] || { echo '중단: 제품 폴더나 번호가 다릅니다' >&2; exit 2; }
dirty=$(git status --porcelain --untracked-files=all --ignored -- . ':(top,exclude)fieldtrial')
flags=$(git ls-files -v)
if [[ -n $dirty || -z $flags || $flags =~ (^|$'\n')[^H] ]]; then echo '중단: 제품 폴더의 파일이나 추적 상태가 다릅니다' >&2; exit 2; fi
env -i PATH=/usr/bin:/bin PYTHONPATH="$REPO:$REPO/tools:$REPO/services/control-plane/src:$REPO/src:$REPO/deploy/lan" PYTHONDONTWRITEBYTECODE=1 "${PYTHON_BIN:?}" -B - "$PREVIOUS" "$PREVIOUS_SHA" "$EVIDENCE" "$@" <<'PY'
import ctypes, sys, os, stat, json, subprocess, hashlib, fcntl, tempfile
from pathlib import Path
from uuid import UUID
sys.path.insert(0,str(Path.cwd()/"tools"))
import node_approval_server as server
from node_transition_approval import secure, TRUST, unique
from node_authority import identity
import psycopg

base=Path("/etc/saintvision")
state=base/"founding-server"
dsn=state/"admin.dsn"
old,oldpin,evidence,step,*args=sys.argv[1:]
old,evidence=Path(old),Path(evidence)
plan=base/"handover/plan-full/plan.json"
exists=os.path.lexists
def need(ok,msg):
    if not ok: raise SystemExit("중단: "+msg)
def check(p,folder=False):
    m=secure(p).lstat()
    need(m.st_gid==0 and p.resolve()==p and (stat.S_ISDIR(m.st_mode) and stat.S_IMODE(m.st_mode)==0o700 if folder else
        stat.S_ISREG(m.st_mode) and m.st_nlink==1 and stat.S_IMODE(m.st_mode)==0o600),
        "경로, 권한 또는 링크 확인 "+p.name)
    return p
def read(p): return check(p).read_bytes()
def data(p): return json.loads(read(p),object_pairs_hook=unique)
def pin(p): return hashlib.sha256(read(p)).hexdigest()
def folder(p):
    if not exists(p): secure(p.parent); p.mkdir(0o700)
    return check(p,True)
def sync(p):
    fd=os.open(p,os.O_DIRECTORY)
    try: os.fsync(fd)
    finally: os.close(fd)
def install(p,b):
    if not exists(p):
        with tempfile.TemporaryDirectory(dir=work) as tmp:
            t=Path(tmp)/"part"
            with t.open("xb") as f:
                f.write(b); f.flush(); os.fsync(f.fileno())
            rename=ctypes.CDLL(None,use_errno=True).renameat2
            need(rename(-100,os.fsencode(t),-100,os.fsencode(p),1)==0,"같은 이름이 생겼거나 파일 설치 실패 "+p.name)
        sync(p.parent)
    need(read(p)==b,"이미 다른 내용이 있습니다 "+p.name)
def call(tool,*argv,probe=False):
    r=subprocess.run([sys.executable,"-B","tools/"+tool+".py",*argv],capture_output=True,stdin=subprocess.DEVNULL)
    if probe: return r.returncode==0
    need(r.returncode==0,tool+" "+str(argv[0])+" 거절. NB-340으로 상태부터 확인하세요")
    return r.stdout
def switched(doc):
    return call("node_founding_status","--approval",doc,"--dsn-file",dsn,"--expect","switched","--json",probe=True)
def auth(action,doc):
    out=json.loads(call("node_authority",action,"--document",doc,"--confirm",pin(doc),"--dsn-file",dsn))
    need(out["sha256"]==pin(doc),"등록 또는 사용 해시 불일치")
def approval(doc,purpose):
    raw=read(doc)
    tenant,op,sha,_=identity(data(doc),raw,purpose)
    admin=Path("/run/sv-install-db")
    check(admin,True); check(admin/"pass")
    os.environ["PGSERVICEFILE"]=str(check(admin/"service.conf"))
    with psycopg.connect(service="sv_install",connect_timeout=5) as db:
        db.execute("SET TRANSACTION READ ONLY")
        db.execute("SELECT set_config('inv.tenant_id',%s,true)",(tenant,))
        rows=db.execute("""SELECT d.document,d.document_id,r.request_id,r.not_before,r.expires_at,
            (SELECT s.decision FROM inv.single_decisions s WHERE s.tenant_id=r.tenant_id AND s.request_id=r.request_id),
            EXISTS(SELECT 1 FROM inv.single_uses u WHERE u.tenant_id=d.tenant_id AND u.kind='document' AND u.ref=r.ref)
            FROM inv.single_documents d LEFT JOIN inv.single_requests r ON r.tenant_id=d.tenant_id
            AND r.kind='document' AND r.ref=d.purpose||'/'||d.operation::text AND r.digest=d.sha256
            AND r.approval_mode_version=d.approval_mode_version
            WHERE d.tenant_id=%s AND d.operation=%s AND d.purpose=%s""",(tenant,op,purpose)).fetchall()
    print(purpose,"SHA256",sha)
    if not rows:
        print("미등록")
        return None,False
    (stored,key,request,start,end,decision,used),=rows
    need(bytes(stored)==raw and request,"등록 원문이나 요청 불일치")
    print("documentId",key,"notBefore",start,"expires",end,"승인",decision,"사용",used)
    return decision or "pending",used
def journal():
    return data(server.LATEST) if exists(server.LATEST) else {}
def matches(j,purpose): return j.get("operation")==op and j.get("purpose")==purpose
def live(j,target):
    need(j.get("target")==data(target) and j.get("started") and
         j["started"]==server.inspect_stopped(server.NAME) and j["main"]==server.stopped(server.MAIN),
         "가동 기록과 서버가 다릅니다. 해당 NB-343으로 정지를 확인하세요")
    health=server.docker("exec",j["started"][0],"curl","-fsS","--noproxy","*","--max-time","2","http://"+server.PORT["8080/tcp"][0]["HostIp"]+":8080/healthz")
    need(json.loads(health)=={"approvalOnly":True,"status":"ok"},"제한 모드 확인 실패")
def stopped(purpose):
    j=journal()
    need(matches(j,purpose) and j.get("stopped") and j["stopped"]==server.stopped(server.NAME),
         "해당 제한 서버 정지를 확인하지 못했습니다")
    server.stopped(server.MAIN)
def start(doc,purpose):
    target=work/(purpose+".json")
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        t=Path(tmp)/"target"
        call("node_approval_server","target","--approval",old,"--document",doc,"--dsn-file",dsn,"--out",t)
        install(target,read(t))
    j=journal()
    if not j or j.get("stopped") or (matches(j,purpose) and j.get("started") is None):
        call("node_approval_server","start","--target",target)
    live(journal(),target)
    print("APPROVAL_ONLY_READY",purpose,target)
def copy_public():
    src=check(base/"founding-public",True)
    full=check(base/"founding-public-full",True)
    files={p.name:read(p) for p in src.iterdir()}
    need(all(b"PRIVATE KEY" not in v and 0<len(v)<=1048576 for v in files.values()),"공개 원본 파일의 종류나 크기 오류")
    need({"CP.json","signer.pub"}<=files.keys() and not names.intersection(files)
         and not any(k.endswith("-CP.pem") for k in files),"S3 공개 원본에 계획이 섞였거나 자료가 부족합니다")
    for k in ("chain.pem","root.pem","history.json"):
        b=read(full/k)
        need(files.get(k,b)==b,"본 계획 공개 자료와 충돌 "+k)
        files[k]=b
    folder(public)
    extra={p.name for p in public.iterdir()}-files.keys()-names
    need(not extra,"사본에 다른 파일이 있습니다")
    for k,b in files.items(): install(public/k,b)
    print("PUBLIC",public)
def published_state(new):
    marker=data(state/"founding"/op/"publication.json")
    latest=data(state/"private-state.json")
    need(marker["approval"]==pin(new),"게시 기록과 승인 해시 불일치")
    files=marker["files"]
    need({"private-state.json","control-cert.pem","ca.pem","peer-policy.json"}<=files.keys()
         and all(not Path(k).is_absolute() and ".." not in Path(k).parts for k in files),"게시 파일 목록 불일치")
    return latest["operation"]==op and latest["approvalDigest"]==pin(new) and all(
        exists(state/k) and pin(state/k)==v for k,v in files.items())
def main():
    global op,work,public,names
    check(state,True); check(dsn)
    lock=os.open(state,os.O_DIRECTORY)
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    need(pin(old)==oldpin,"앞 창설 원문 SHA256 불일치")
    before=data(old)["operation"]
    need(str(UUID(before))==before,"앞 작업 번호 오류")
    print("PREVIOUS",old,before,oldpin,"STATE",state,"EVIDENCE",evidence)
    current=switched(old)
    if current: print("앞 창설 switched")
    if not exists(plan) or data(plan)["operation"]==before:
        need(step=="look" and current,"앞 창설 조회 실패 또는 새 계획 없음")
        print("새 계획 없음. NB-206~208과 NB-220a 진행 기록을 확인하세요")
        return
    op=data(plan)["operation"]
    need(str(UUID(op))==op and UUID(op).version==4,"새 작업 번호 오류")
    work=base/"founding-plans"/op
    public=base/("founding-public-successor-"+op)
    home=TRUST/"founding"/op
    new=work/"successor/founding.json"
    print("OPERATION",op,"PUBLIC",public,"새 원문",new)
    if not current:
        need(exists(new) and data(new)["predecessor"]["digest"]==oldpin and data(new)["operation"]==op and data(new)["planDigest"]==pin(plan) and switched(new),
             "앞·새 원문 모두 switched 확인 실패. 다른 단계이거나 조회 실패입니다")
        if not published_state(new):
            if step=="look":
                print("PUBLICATION_PENDING 새 창설 switched. 조회 창을 닫고 NB-346으로 게시를 마치세요")
                return
            need(step=="succeed" and args==[pin(plan),pin(new)] and not exists(Path("/run/sv-install-db")),
                 "NB-256 close 뒤 같은 해시로 NB-346을 붙이세요")
            stopped("founding-succeed")
            call("node_fleet_founding","resume","--approval",new,"--state",state,"--dsn-file",dsn)
            need(switched(new) and published_state(new),"새 상태 게시·조회 실패")
        print("SUCCESSOR_SWITCHED",op,pin(new))
        return
    first,second="leaf-issuance","founding-succeed"
    j=journal()
    if j: print("제한 서버 기록",j["operation"],j["purpose"],"정지" if j["stopped"] else "정지 미확인")
    if step=="stop":
        purpose,=args
        need(purpose in (first,second) and matches(j,purpose),"다른 승인 단계의 서버입니다")
        if not j["stopped"]: call("node_approval_server","stop")
        stopped(purpose)
        print("APPROVAL_ONLY_STOPPED",purpose)
        return
    names={"plan.json","legacy.json","use01b.json"}
    published=data(work/"receipt.json")["published"]
    need(set(published)==names and all(pin(plan.parent/k)==published[k] for k in names),"NB-220a 원본 해시 불일치")
    if step=="succeed":
        need(exists(new) and args==[pin(plan),pin(new)] and data(new)["predecessor"]["digest"]==oldpin
             and data(new)["planDigest"]==pin(plan) and data(new)["operation"]==op,"승계 해시나 앞 창설 불일치")
        need(not exists(Path("/run/sv-install-db")),"NB-256 close부터 하세요")
        stopped(second)
        call("node_fleet_founding","succeed","--approval",new,"--state",state,"--dsn-file",dsn)
        need(switched(new) and published_state(new),"승계 후 조회 실패. NB-340부터 확인하세요")
        print("SUCCESSOR_SWITCHED",op,pin(new))
        return
    decision,used=approval(plan,first)
    if exists(new):
        doc=data(new)
        need(doc["planDigest"]==pin(plan) and doc["predecessor"]["digest"]==oldpin and doc["operation"]==op,
             "승계 원문과 앞 창설 또는 새 계획 불일치")
        vote,spent=approval(new,second)
        need(not spent,"승계 사용 기록과 앞 창설 상태가 다릅니다")
    if step=="look":
        print("PC3 서명 배치", "있음" if exists(public/"plan-signatures.json") else "없음")
        print("다음 확인", "NB-345 등록·승계 승인 또는 NB-343 정지와 새 증거" if exists(new) else
              "NB-343 발급 정지·NB-310 배치·NB-344 조립" if used else
              "NB-341 발급 승인 또는 NB-342 사용" if decision else "NB-220b 등록 여부")
        return
    need(args and args[0]==pin(plan),"NB-220a 계획 해시 불일치")
    if step=="issue":
        need(decision in ("pending","approve") and not exists(public/"plan-signatures.json") and not exists(new),"발급 등록·승인·사용 단계 확인")
        copy_public()
        folder(home)
        for k in sorted(names):
            install(home/k,read(plan.parent/k))
            install(public/k,read(plan.parent/k))
        start(plan,first)
        return
    need(decision=="approve","발급 승인이 없습니다")
    if step=="export":
        if not used:
            live(journal(),work/(first+".json"))
            auth("export-issuance",plan)
            need(approval(plan,first)[1],"발급 사용 미확인")
        print("ISSUANCE_USED",op)
        return
    need(used,"발급 사용 미확인")
    if step=="transfer":
        stopped(first)
        from node_issuance_authority import verify_issuance
        sig=plan.parent/"plan-signatures.json"
        need(args[1:]==[pin(sig)],"PC5 서명 해시 불일치")
        verify_issuance(data(plan),read(plan),read(sig),TRUST)
        for k in names:
            need(read(home/k)==read(public/k)==read(plan.parent/k),"발급 전 계획 불일치 "+k)
        for p in (home,public): install(p/sig.name,read(sig))
        print("PLAN_READY full",op,pin(plan),pin(sig))
        return
    if step=="assemble":
        stopped(first)
        check(evidence,True)
        for k in names|{"plan-signatures.json"}:
            need(read(home/k)==read(public/k)==read(plan.parent/k),"사본 불일치 "+k)
        for slot in ["CP"]+["node"+str(i) for i in range(1,6)]:
            need(read(public/(op+"-"+slot+".pem"))==read(plan.parent/(slot+".pem")),"인증서 불일치 "+slot)
        with tempfile.TemporaryDirectory(dir=work) as tmp:
            out=Path(tmp)/"out"
            call("founding_prepare","assemble","--previous",old,"--public",public,"--evidence",evidence,"--dsn-file",dsn,"--out",out)
            folder(new.parent)
            install(new,read(out/new.name))
        print("SUCCESSOR_ASSEMBLED",new,pin(new))
        return
    need(exists(new) and args[1:]==[pin(new)],"NB-344 원문 해시 불일치")
    if step=="register":
        if not vote:
            stopped(first)
            auth("register",new)
            vote,_=approval(new,second)
        need(vote in ("pending","approve"),"승계 요청 상태 확인")
        start(new,second)
        return
    need(False,"단계 이름이 다릅니다")
try: main()
except Exception as exc:
    raise SystemExit("중단: 경로·권한·잠금·DB 또는 제한 서버 기록 확인 "+type(exc).__name__) from None
PY
)
sv_succession look
```

앞 창설 switched와 종료 코드 0을 본다. 새 계획이 없으면 42번 NB-206의 APPROVAL_FROM이 지났음을 보고 NB-207·208 names까지 다섯 자리 모두 마친다. 컨테이너가 생긴 자리는 42번 정지와 보관을 먼저 마친다. 생성 전 자리는 NB-347의 조건을 모두 확인한다. 맞는 절차가 없으면 중단한다. carry가 CARRIED 0이어야 한다. NB-252b 등 45번의 점검을 지키고 NB-220a에는 위 PREVIOUS, EVIDENCE, S9에서 사용한 founding-public-full, 같은 요청자와 상태 폴더의 admin.dsn을 쓴다. 계획 검토 후 NB-220b. 이 두 블록이 끊기면 45번의 중단 규칙을 따른다.

다시 읽을 때 같은 창에서 `sv_succession look`을 쓴다. leaf-issuance는 발급, founding-succeed는 승계다. 미등록이면 등록 여부부터 확인한다. 승인 None은 대기, approve는 승인, 사용 True는 이미 사용이다. 정지 미확인이면 해당 단계의 가동 블록으로 상태를 대조한다. 승인 전에는 승인 화면을, 승인 뒤에는 다음 줄을 따른다. SUCCESSOR_SWITCHED이면 더 실행하지 않고 마지막 문단으로 간다. 오류나 종료 코드가 0이 아니면 다음 단계로 가지 않는다.

## NB-341 발급 대상과 사본 준비 후 제한 서버 켜기

NB-220a의 PLAN_SHA256을 아래와 이후 계획 칸에 쓴다. NB-220b 등록 번호와 조회 번호가 같아야 한다. S3의 founding-public 전체에 NB-283 본 계획의 체인·루트·이력만 더해 새 작업 번호별 사본을 만든다. 앞 founding-public-full에는 쓰지 않는다. 제품의 대상 검사가 먼저 읽는 신뢰 폴더에도 새 세 파일을 놓는다.

```bash
sv_succession issue '<계획 SHA256>'
```

APPROVAL_ONLY_READY leaf-issuance, PUBLIC과 종료 코드 0을 적는다. 조회 창을 닫는다. 10분과 notBefore를 모두 지키고 PC5 S08 운영 문서 승인에서 documentId, contentDigest, 여섯 만료를 S9와 같이 대조해 승인한다. 암호는 사용자가 로그인 화면에만 입력한다.

## NB-342 발급 사용 확정

```bash
sv_succession export '<계획 SHA256>'
```

ISSUANCE_USED와 종료 코드 0 뒤 조회 창을 닫는다. PC5에서 같은 문서를 열어 proof.json을 저장한다. 저장 전에는 서버를 끄지 않는다. 사용 True이면 export를 반복하지 않는다. 승인 전이나 proof.json 저장 전 제한 서버가 정지했다면 같은 해시로 NB-341을 다시 붙여 같은 문서를 연다. 승계 승인 전 정지했다면 NB-345를 같은 해시로 다시 붙인다.

## NB-343 제한 서버 끄기 (두 번)

발급 증명 저장 뒤에는 leaf-issuance, NB-345 승인 뒤에는 founding-succeed 하나만 넣는다. 중단 시에도 그때 켠 대상만 정지한다.

```bash
sv_succession stop '<leaf-issuance 또는 founding-succeed>'
```

APPROVAL_ONLY_STOPPED와 방금 넣은 대상, 종료 코드 0. 다른 대상·시작 기록 불일치면 직접 끄거나 지우지 말고 총괄에게 알린다.

발급 정지 뒤 S9의 NB-285 full과 carry → PC5 전달 서명 → carry를 한다. proof.json은 나르지 않는다. NB-282 full은 PC2·PC5에서만 한다. PC3에서는 조회 창을 열고 아래 **NB-342의 전달 확인**을 한다. 둘째 칸은 PC5에서 만든 plan-signatures.json의 SHA256이다.

```bash
sv_succession transfer '<계획 SHA256>' '<PC5 서명 SHA256>'
```

세 PC의 PLAN_READY full, 작업 번호와 계획 해시, 종료 코드 0을 대조하고 조회 창을 닫는다. PC2에서 NB-167 hold → 여섯 장 발급 → release → carry를 따른다. PC3에서 **NB-310b**를 한다. NB-341이 출력한 founding-public-successor-작업번호가 있어야 한다. 첫 계획용 full 배치를 반복하지 않는다. PC2의 각 발급 화면에서 적은 해시를 전달 결과와 한 장씩 대조한다. 다르면 멈춘다.

## NB-344 승계 원문 만들기

```bash
sv_succession assemble '<계획 SHA256>'
```

SUCCESSOR_ASSEMBLED의 원문 경로와 해시, 종료 코드 0을 적는다. 원문의 predecessor와 앞 작업, 다섯 자리의 신원·주소·배치, 새 계획 해시를 대조한다. 남은 시간이 10분 이하이면 멈춘다.

## NB-345 승계 등록과 둘째 제한 서버

```bash
sv_succession register '<계획 SHA256>' '<NB-344 원문 SHA256>'
```

새 documentId와 notBefore, APPROVAL_ONLY_READY founding-succeed, 종료 코드 0. 조회 창을 닫는다. 10분과 notBefore 뒤 PC5에서 이번 documentId와 NB-344 해시로 원문을 대조해 승인한다. 끊기면 조회 창에서 NB-340으로 등록·승인을 확인한다. 등록됐으면 같은 번호만 쓴다. 승인 approve를 보고 닫고 NB-343을 founding-succeed로 한다.

## NB-346 새 정지 증거 뒤 승계와 조회

제한 서버 정지 뒤 S11과 같은 방식으로 새 빈 보호 폴더를 OUT에 정해 NB-136b → NB-258a·b·c → NB-136d → NB-263a after를 한다. FOUNDING은 NB-344의 새 원문이다. 이미 begin 뒤라 capture와 begin은 쓰지 않는다. CONTINUE와 종료 코드 0일 때만 이어 간다. REDO_EVIDENCE면 새 OUT으로 증거부터 다시, EXPIRED면 서버를 켜지 않고 총괄에게 알린다. 앞 정지 증거를 쓰지 않는다. 승인한 새 원문과 새 계획의 기한, 증거의 한 시간 안에 즉시 붙인다. begin과 enroll은 다시 하지 않는다.

```bash
sv_succession succeed '<계획 SHA256>' '<NB-344 원문 SHA256>'
```

SUCCESSOR_SWITCHED와 새 작업 번호·원문 해시, 종료 코드 0을 모두 확인한다. 끊기면 NB-340부터 다시 읽는다. PUBLICATION_PENDING이면 DB만 전환됐다. 조회 창을 닫고 같은 해시로 NB-346을 다시 붙인다. 제품 resume이 남은 파일을 게시하며 새 작업 번호와 승인 해시, 설치 파일을 모두 대조한다. SUCCESSOR_SWITCHED이면 반복하지 않는다. 앞 원문만 switched이면 잠금과 증거를 총괄과 확인하고 같은 작업만 이어간다. 양쪽 모두 실패하면 그대로 멈춘다. 새 원문으로 42번 5번 다음 순서와 S12의 등록 뒤 절차로 돌아간다. 서버 정지와 차단은 그대로 둔다.

새 계획까지 만료되면 등록 전에는 새 문서를 등록하지 않고, 등록 뒤에는 사용·승인을 더 하지 않는다. 양쪽 모두 자료를 보존하고 총괄에게 알린다. 승계 뒤 게시가 끝났으면 새 원문을 기준으로 4.4절을 다시 판단한다. 게시 중 만료되거나 resume이 거절되면 총괄에게 알린다. 파일을 직접 맞추지 않는다.
