import sys,os,subprocess,json,hashlib,re,uuid,contextlib,io
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from node_authority import canonical
import node_approval_server as server
root=Path("/etc/saintvision")
run=Path("/run/sv-install-db")
plan=root/"handover/plan-full"
state=root/"founding-server"
evidence=root/"evidence"
old=root/"previous.json"
ledger=root/"ledger"
def put(p,b):
    p.parent.mkdir(parents=True,exist_ok=True)
    p.write_bytes(b if isinstance(b,bytes) else canonical(b))
def digest(p): return hashlib.sha256(p.read_bytes()).hexdigest()
def data(p): return json.loads(p.read_bytes())
def save(): put(ledger,L)
def arg(a,k): return Path(a[a.index("--"+k)+1])
def fake(a,**kw):
    tool=Path(a[2]).stem
    action=a[3]
    assert a[1]=="-B" and arg(a,"dsn-file")==state/"admin.dsn" if "--dsn-file" in a else a[1]=="-B"
    rc=0
    out={}
    if tool=="node_founding_status":
        assert "--expect" in a and "switched" in a
        rc=int((arg(a,"approval")==old)==L["done"])
    elif tool=="node_approval_server":
        if action=="target":
            assert arg(a,"approval")==old
            doc=arg(a,"document")
            put(arg(a,"out"),dict(operation=op,purpose=A if doc==plan/"plan.json" else B,documentDigest=digest(doc)))
        elif action=="start":
            t=data(arg(a,"target"))
            put(server.LATEST,dict(operation=op,purpose=t["purpose"],target=t,stopped=None,started=[1],main=[2]))
            L["start"]+=1
            if L.get("interrupt")=="health":
                j=data(server.LATEST)
                j["stopped"]=[2]
                put(server.LATEST,j)
                L["stop"]+=1
                save()
                os._exit(44)
        elif action=="stop":
            j=data(server.LATEST)
            j["stopped"]=[2]
            put(server.LATEST,j)
            L["stop"]+=1
        else: raise AssertionError
    elif tool=="node_authority":
        doc=arg(a,"document")
        assert a[a.index("--confirm")+1]==digest(doc)
        out={"sha256":digest(doc)}
        if action=="register":
            assert doc==new and not L["registered"]
            L["registered"]=True
        elif action=="export-issuance":
            assert not L["used"]
            L["used"]=True
        else: raise AssertionError
    elif tool=="founding_prepare":
        assert action=="assemble" and arg(a,"previous")==old and arg(a,"public")==public and arg(a,"evidence")==evidence
        put(arg(a,"out")/"founding.json",dict(data(plan/"plan.json"),purpose="saintvision/node-fleet-founding/v1/succeed",planDigest=sha,predecessor={"digest":digest(old)}))
    elif tool=="node_fleet_founding":
        assert action in ("succeed","resume") and arg(a,"approval")==new and arg(a,"state")==state
        assert (action=="resume")==L["done"]
        L["done"]=True
        active=state/"private-state.json"
        put(active,dict(operation="previous",approvalDigest=digest(old)))
        content=canonical(dict(operation=op,approvalDigest=digest(new)))
        files={"private-state.json":content,"control-cert.pem":b"control","peer-policy.json":b"policy","ca.pem":b"chain"}
        put(state/"founding"/op/"publication.json",dict(approval=digest(new),files={k:hashlib.sha256(v).hexdigest() for k,v in files.items()}))
        if action=="resume":
            for k,b in files.items(): put(state/k,b)
            L["resumed"]=True
    else: raise AssertionError
    save()
    if L.get("interrupt")==action: os._exit(44)
    return SimpleNamespace(returncode=rc,stdout=canonical(out))
class DB:
    def __enter__(self): return self
    def __exit__(self,*a): pass
    def execute(self,s,params=None):
        assert s.startswith(("SET TRANSACTION READ ONLY","SELECT "))
        self.params=params
        return self
    def fetchall(self):
        purpose=self.params[-1]
        if purpose==B and not L["registered"]: return []
        doc=plan/"plan.json" if purpose==A else new
        return [(doc.read_bytes(),1,2,3,4,"approve" if L[purpose] else None,L["used"] if purpose==A else L["done"])]
os.umask(0o077)
A,B="leaf-issuance","founding-succeed"
if len(sys.argv)>1:
    L=data(ledger)
    op=L["op"]
    sha=digest(plan/"plan.json") if plan.exists() else None
    public=root/("founding-public-successor-"+op)
    new=root/"founding-plans"/op/"successor/founding.json"
    sys.modules["node_issuance_authority"]=SimpleNamespace(verify_issuance=lambda *a:True)
    sys.modules["psycopg"]=SimpleNamespace(connect=lambda **kw:DB())
    assert sys.argv[1:3]==["-B","-"]
    sys.argv=sys.argv[2:]
    if L.get("interrupt")=="publish":
        import ctypes
        ctypes.CDLL=lambda *a,**kw:SimpleNamespace(renameat2=lambda *a:os._exit(44))
    with patch.object(server,"stopped",return_value=[2]),patch.object(server,"inspect_stopped",return_value=[1]),patch.object(server,"docker",return_value=json.dumps(dict(approvalOnly=True,status="ok"))),patch.object(subprocess,"run",fake):
        exec(compile(sys.stdin.read(),"block","exec"),{})
    sys.exit()
assert not root.exists() and not run.exists()
op=str(uuid.uuid4())
L=dict(op=op,done=False,registered=False,used=False,start=0,stop=0)
L.update({A:False,B:False})
save()
put(old,dict(operation=str(uuid.uuid4())))
put(state/"admin.dsn",b"x")
put(evidence/"confirmed.json",{})
for k in ("pass","service.conf"): put(run/k,b"x")
for k in ("CP.json","signer.pub"): put(root/"founding-public"/k,b"x")
for k in ("chain.pem","root.pem","history.json","plan.json"): put(root/"founding-public-full"/k,b"old")
(server.TRUST/"founding").mkdir(parents=True)
put(plan/"plan.json",dict(operation=op,tenant=str(uuid.uuid4()),approvalMode="single-operator",approvalModeVersion=1,purpose="saintvision/node-fleet-founding/issuance/v1"))
for k in ("legacy.json","use01b.json"): put(plan/k,{})
work=root/"founding-plans"/op
put(work/"receipt.json",dict(published={p.name:digest(p) for p in plan.iterdir()}))
sha=digest(plan/"plan.json")
public=root/("founding-public-successor-"+op)
new=work/"successor/founding.json"
here=Path(__file__).resolve().parent
shim=here/"launcher"
shim.write_text("#!/bin/bash\nexec /usr/bin/python3 -B "+str(Path(__file__).resolve())+' "$@"\n')
shim.chmod(0o700)
blocks=re.findall(r"```bash\n(.*?)```",(here/"blocks.md").read_text(),re.S)
assert len(blocks)==8
blocks.append(blocks.pop(4))
head=(here/"t0").read_text()+"\n"+blocks[0].split("\nsv_succession look")[0]+"\n"
for v in (str(old),digest(old),str(evidence)): head=re.sub(r"'<[^']+>'","'"+v+"'",head,count=1)
def test(n,marker="",fail=False,interrupt="",purpose=A,wrong=False):
    global L
    L["interrupt"]=interrupt
    save()
    command="sv_succession look" if n==0 else blocks[n]
    for v in ([purpose] if n==3 else ["x" if wrong else sha,digest(plan/"plan-signatures.json") if n==7 else digest(new) if new.exists() else "x"]):
        command=re.sub(r"'<[^']+>'","'"+v+"'",command,count=1)
    r=subprocess.run(["bash","-c",head+command],capture_output=True,text=True,env=dict(PATH="/usr/bin:/bin",REPO=str(Path.cwd()),APPROVED_SHA=subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip(),PYTHON_BIN=str(shim)))
    L=data(ledger)
    if (r.returncode!=0)!=fail or (interrupt and r.returncode!=44) or marker not in r.stdout+r.stderr:
        print("FAIL",n,r.returncode,re.sub("[0-9a-f-]{16,}","...",(r.stdout+r.stderr)[-350:]))
        raise SystemExit(1)
put(Path.cwd()/"fieldtrial/installed",b"code")
test(0,"leaf-issuance")
test(1,"계획 해시 불일치",True,wrong=True)
put(public/"CP.json",b"bad")
test(1,"다른 내용",True)
assert (public/"CP.json").read_bytes()==b"bad"
(public/"CP.json").rename(public.parent/"conflict")
(public/"CP.json").symlink_to(old)
test(1,fail=True)
(public/"CP.json").rename(public.parent/"linked")
test(1,fail=True,interrupt="publish")
test(1,fail=True,interrupt="health")
test(1,fail=True,interrupt="start")
test(1,"APPROVAL_ONLY_READY")
test(3,"다른 승인",True,purpose=B)
test(2,"발급 승인이",True)
L[A]=True
test(2,fail=True,interrupt="export-issuance")
test(2,"ISSUANCE_USED")
test(3,fail=True,interrupt="stop")
test(3,"APPROVAL_ONLY_STOPPED")
test(1,"APPROVAL_ONLY_READY")
test(3,"APPROVAL_ONLY_STOPPED")
print("PASS copy conflict symlink wrong-pin wrong-stop approval and start/export/stop reentry")
put(plan/"plan-signatures.json",{})
test(7,"PLAN_READY full")
test(7,"PLAN_READY full")
for k in ["CP"]+["node"+str(i) for i in range(1,6)]:
    put(plan/(k+".pem"),k.encode())
    put(public/(op+"-"+k+".pem"),k.encode())
put(public/(op+"-CP.pem"),b"bad")
test(4,"인증서 불일치",True)
put(public/(op+"-CP.pem"),b"CP")
test(4,"SUCCESSOR_ASSEMBLED")
test(4,"SUCCESSOR_ASSEMBLED")
test(5,fail=True,interrupt="register")
test(0,"founding-succeed")
test(5,"APPROVAL_ONLY_READY")
test(5,"APPROVAL_ONLY_READY")
L[B]=True
test(3,"APPROVAL_ONLY_STOPPED",purpose=B)
test(6,"close",True)
run.rename(run.parent/"closed-succession-test")
test(6,fail=True,interrupt="succeed")
test(0,"PUBLICATION_PENDING")
test(6,"SUCCESSOR_SWITCHED")
test(6,"SUCCESSOR_SWITCHED")
test(0,"SUCCESSOR_SWITCHED")
assert L["start"]==L["stop"]==4 and L["resumed"] and L["done"] and (root/"founding-public-full/plan.json").read_bytes()==b"old"
print("PASS six certificates assemble register interruption two servers succeed interruption switched original preserved")
print("PASS interrupted copy health restart proof restart fieldtrial post-commit resume publication")
