( start || exit
umask 077
[ "$(id -u)" = 0 ]
[ "$APPROVED_SHA" = 825de23c349467ee959921bf426ded0194bdb7a8 ]
tooldir "$REPO"
TENANT='<S4 조직 UUID>'
ENABLE_HASH='<ENABLE_READY의 64자>'
SIGNATURE_HASH='<SIGNATURE_READY의 64자>'
filled "$TENANT" "$ENABLE_HASH" "$SIGNATURE_HASH"
usedb install
"$PYTHON_BIN" -IB - "$TENANT" "$ENABLE_HASH" "$SIGNATURE_HASH" "$PRIVATE" <<'PY'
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
tenant,h,hs,private=sys.argv[1:]
mode.uuid(tenant)
d=folder(home/"mode-enable")
p,s=d/"enable.json",d/"enable.sig"
raw,sig=read(p),read(s)
need(pin(raw)==h and pin(sig)==hs,"전송 지문")
doc=mode.verify(raw,sig.decode("ascii"),mode.TRUST)
need(doc["tenant"]==tenant and doc["decisionSha256"]==pin(read(folder(folder(Path(private))/"s6-owner")/"decision.txt")),"조직 또는 결정문")
before=doc["previousVersion"]
def status():
    x=call("status")
    need(x["historyIntact"] and x["firstCertificatePathClosedAt"],"이력 또는 첫 발급 마감")
    return x
x=status()
if x["mode"]=="independent-two":
    need(x["version"]==before and x["unusedApprovals"]==0,"기존 판 또는 열린 승인")
    print("조직",tenant,"사람",doc["operatorPersonId"],"사유",doc["reason"],"문서",h,flush=True)
    print("적용하려면 위 조직 UUID를 적으세요",flush=True)
    with open("/dev/tty") as tty: need(tty.readline().strip()==tenant,"중단 요청")
    y=call("enable-single","--document",p,"--signature",s,"--confirm",h)
    need(y==dict(mode="single-operator",version=before+1,documentSha256=h),"응답 불일치. 재조회 필요")
    x=status()
need(x["mode"]=="single-operator" and x["version"]==before+1 and x["changes"],"상태")
a=x["changes"][-1]
need(a["version"]==x["version"] and a["mode"]==x["mode"] and a["documentSha256"]==h and
     a["operatorPersonId"]==doc["operatorPersonId"],"다른 변경")
print("SINGLE_ENABLED",x["version"],h)
PY
)
