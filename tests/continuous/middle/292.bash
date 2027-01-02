( start || exit
umask 077
[ "$(id -u)" = 0 ]
[ "$APPROVED_SHA" = 825de23c349467ee959921bf426ded0194bdb7a8 ]
tooldir "$REPO"
TENANT='<S4 조직 UUID>'
MEASUREMENT='<로그인 확인 번호>'
RESULT='<로그인 결과 해시>'
PRODUCT_DIR='<NB-145 OUT>'
filled "$TENANT" "$MEASUREMENT" "$RESULT" "$PRODUCT_DIR"
usedb install
"$PYTHON_BIN" -IB - "$TENANT" "$MEASUREMENT" "$RESULT" "$PRODUCT_DIR" "$PRIVATE" <<'PY'
from pathlib import Path
from hashlib import sha256
import os, sys, stat
def stopped(kind,error,tb):
    print("중단: 입력이나 연결, 파일과 서명을 확인하세요. 상태 확인 전에는 다시 적용하지 않습니다.",file=sys.stderr)
sys.excepthook=stopped
def need(ok, why):
    if not ok: raise SystemExit("중단: "+why)
def folder(p,create=False):
    if create: p.mkdir(mode=0o700,exist_ok=True)
    st=p.lstat()
    need(p.is_absolute() and p.resolve()==p and st.st_uid==0 and st.st_mode==0o40700,"폴더 권한 또는 경로")
    return p
def read(p):
    st=p.lstat()
    need(st.st_uid==0 and st.st_nlink==1 and st.st_mode==0o100600,"파일 권한 또는 형식")
    return p.read_bytes()
def publish(p,write):
    import ctypes,tempfile
    if not os.path.lexists(p):
        with tempfile.TemporaryDirectory(dir=p.parent,prefix=".s6-") as td:
            q=Path(td)/p.name
            write(q)
            read(q)
            with q.open("rb") as f: os.fsync(f.fileno())
            move=ctypes.CDLL(None,use_errno=True).renameat2
            if move(-100,os.fsencode(q),-100,os.fsencode(p),1):
                raise SystemExit("중단: 새 이름으로만 게시합니다")
    fd=os.open(p.parent,os.O_DIRECTORY|os.O_RDONLY)
    try: os.fsync(fd)
    finally: os.close(fd)
def put(p,b):
    publish(p,lambda q:q.write_bytes(b))
    need(read(p)==b,"기존 파일과 다름")
def pin(b): return sha256(b).hexdigest()
home=folder(Path("/etc/saintvision/handover"))
import json,subprocess
sys.path.insert(0,str(Path.cwd()/"tools"))
import approval_mode as mode
def call(action,*args):
    r=subprocess.run([sys.executable,"-IB","tools/approval_mode.py",action,"--tenant",tenant,*map(str,args)],capture_output=True)
    if r.returncode:
        try: print(json.loads(r.stdout)["refused"])
        except Exception: pass
        raise SystemExit("중단: "+action+" 실패. 상태부터 확인")
    return json.loads(r.stdout)
tenant,measurement,result,source,private=sys.argv[1:]
mode.uuid(tenant)
mode.uuid(measurement)
need(mode.HEX.fullmatch(result),"결과 해시")
spki=mode.public_key(mode.TRUST/"issuance","product.pub","product.spki-sha256")[1]
need(read(folder(Path(source))/"product.spki-sha256").decode("ascii").strip()==spki,"NB-145와 NB-147a 불일치")
with mode.psycopg.connect(os.environ["INV_PROVISION_DSN"],autocommit=True) as db:
    with mode.installer(db,tenant,read_only=True):
        rows=db.execute("""SELECT u.user_id,q.operator_person_id::text,q.operator_subject,q.operator_client_id
          FROM inv.login_measurements q
          JOIN inv.business_subjects b ON b.tenant_id=q.tenant_id AND b.subject_id=q.operator_subject AND b.enabled
          JOIN public.users u ON u.tenant_id=b.tenant_id AND u.user_id=b.user_id AND u.status='active'
          JOIN inv.operator_grants g ON g.tenant_id=q.tenant_id AND g.person_id=q.operator_person_id
            AND g.subject_id=q.operator_subject AND g.enabled AND g.can_approve
          WHERE q.tenant_id=%s AND q.measurement_id=%s AND q.result_sha256=%s AND q.passed""",
          (tenant,measurement,result)).fetchall()
need(len(rows)==1,"측정과 일치하는 활성 승인 사용자 한 명이 필요합니다")
uid,person,subject,client=rows[0]
state=call("status")
need(state["historyIntact"] and state["firstCertificatePathClosedAt"] and state["mode"]=="independent-two","S5와 현재 방식 확인")
print("TENANT",tenant,"USER_ID",uid,"PERSON",person,"RECEIPT_SPKI",spki,flush=True)
with open("/dev/tty","r",encoding="utf-8") as tty:
    def ask(q):
        print(q,flush=True)
        value=tty.readline().strip()
        need(value,"적지 않아 멈췄습니다. 아무것도 만들지 않았습니다")
        return mode.sentence(value)
    decision=ask("소유자의 결정문 한 줄을 적으세요")
    reason=ask("그 결정의 사유 한 줄을 적으세요")
    need(ask("한 사람 방식을 켜기로 결정했을 때만 위 USER_ID를 적으세요")==uid,"소유자 확인 없음")
folder1=folder(folder(Path(private))/"s6-owner",True)
d=folder1/"decision.txt"
put(d,(decision+chr(10)).encode())
p=folder(home/"mode-enable",True)/"enable.json"
def prepare(q):
    report=call("prepare-enable","--user-id",uid,"--measurement",measurement,"--receipt-spki",spki,
                "--decision",d,"--reason",reason,"--out",q)
    need(report["documentSha256"]==pin(read(q)),"생성 지문")
publish(p,prepare)
raw=read(p)
doc=mode.parse(raw)
from datetime import datetime,timezone
need(mode.utc(doc["expires"])>datetime.now(timezone.utc) and
     [doc[k] for k in "tenant previousVersion operatorPersonId operatorSubject operatorClientId measurementId measurementResultSha256 receiptSpki decisionSha256 reason".split()]
     ==[tenant,state["version"],person,subject,client,measurement,result,spki,pin(read(d)),reason],"기존 서명 문서의 값 또는 기한")
print("DECISION_SHA",pin(read(d)))
print("ENABLE_READY",pin(raw))
PY
)
