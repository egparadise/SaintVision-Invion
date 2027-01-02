"""Disposable GitHub-hosted PC3. Exercise exact Python payloads with simulated DB/TTY and real Linux publication."""
from pathlib import Path
import os,sys,hashlib,json,subprocess,signal,io,re,contextlib
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4
assert os.geteuid()==0 and os.environ["RUNNER_ENVIRONMENT"]=="github-hosted" and os.environ["GITHUB_REF"] in ("refs/heads/ci/codex/s4-cut","refs/heads/ci/codex/s4-grants")
base=Path(__file__).resolve().parent
import shutil
product=Path("/root/s4-test-repo")
shutil.copytree("product-source",product,ignore=shutil.ignore_patterns(".git"),copy_function=shutil.copyfile)
for path in product.rglob("*"):path.chmod(0o700 if path.is_dir() else 0o600)
product.chmod(0o700)
os.chdir(product)
os.umask(0o077)
private=Path("/root/s4-cut-only")
private.mkdir()
def digest(raw):return hashlib.sha256(raw).hexdigest()
def put(path,value):
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    data=value if isinstance(value,bytes) else json.dumps(value).encode()
    with path.open("xb") as f:f.write(data)
    return digest(data)
def code(n):
    raw=(base/f"{n}.1").read_bytes()
    assert digest(raw)==json.loads((base/"pins.json").read_bytes())[f"{n}.1"]
    return raw.decode().split("<<'PY'\n")[1].split("\nPY\n")[0]
rev="825de23c349467ee959921bf426ded0194bdb7a8"
os.environ.update(PRIVATE=str(private),REPO=str(product),PYTHON_BIN=sys.executable,APPROVED_SHA=rev,INV_PROVISION_DSN="fixture")
sys.path.insert(0,str(product/"tools"))
import node_founding_backup, psycopg
tenant,op,person,epoch=[str(uuid4()) for _ in range(4)]
trust=Path("/etc/saintvision/node-transition-approval")
state=trust.parent/"founding-server"
uid="usr_"+"0"*26
put(state/"operator.id",(uid+"\n").encode())
put(state/"requester.uuid",(person+"\n").encode())
args={k:"1"*64 for k in re.findall(r"^([A-Z0-9_]+)='<",(base/"296.1").read_text(),re.M)}
for name in ["NEW_ENV","OLD_API","SPACE_RECORD","CP_FILE","FROZEN_DIR","DIR","RECEIPT"]:args[name]=str(private/name)
args.update(MOVE_SYSTEM="88",MOVE_OID="99",TEMP_OPERATION=op,SCREEN_KEY_PIN="SHA256:"+"Z"*43,
 MANIFEST_SHA256=put(Path("/root/c19-inputs/candidate/candidate.json"),dict(sourceSha=rev,alembicVersion="0091_single_operator_approval",controlEpoch=epoch,services={n:dict(imageId="sha256:"+"1"*64) for n in ("control-plane","worker","observer")})),
 LISTEN_PIN=digest(json.dumps([["*:22",["sshd"]]]).encode()),
 OLD_API_PIN=put(private/"OLD_API",dict(identity=dict(tenant_id=tenant,issuer="https://example.invalid/login"))),
 INSTALL_PIN=put(trust/"issuance/bootstrap"/tenant/"installation.json",dict(epoch=epoch,systemIdentifier="88",tenant=tenant)),
 TEMP_PIN=put(trust/"founding"/op/"plan.json",dict(operation=op,tenant=tenant,epoch=epoch,requester=person)),
 HISTORY_PIN=put(trust.parent/"handover/history-issued/history.json",dict(history=[dict(request={"slot":"CP"},result="done")])),
 ENV_PIN=put(private/"NEW_ENV",b"fixture"),SPACE_PIN=put(private/"SPACE_RECORD",{}),CP_PIN=put(private/"CP_FILE",b"cp"),FROZEN_PIN=put(private/"FROZEN_DIR/manifest.json",{}))
class DB:
    def __enter__(self):return self
    def __exit__(self,*a):pass
    def execute(self,q,*a):
        if "system_identifier" in q:self.row=("88","99")
        elif "version_num" in q:self.row=("0074_device_withdrawal" if small else "0091_single_operator_approval",)
        elif "tenant_id::text" in q:self.row=(tenant,)
        elif "ledger_operator" in q:self.row=("founder",)
        elif "rolcanlogin" in q:self.row=(True,)
        elif "public.users" in q:self.row=(uid,)
        else:assert q=="SET TRANSACTION READ ONLY"
        return self
    def fetchall(self):return [self.row]
listener='LISTEN 0 1 *:22 *:* users:(("sshd",pid=1,fd=3))\n'
def run(n,answer="MAKE",bad=False,runner=lambda *a,**k:None,pin=None,expected=None):
    global small
    small=n<=296
    cmd=[str(n),*args.values()] if small else [str(n),pin or digest((private/"candidate.card").read_bytes())]
    dst=io.StringIO()
    with patch.object(sys,"argv",cmd),patch.object(sys,"excepthook"),patch.object(psycopg,"connect",return_value=DB()),patch.object(subprocess,"run",side_effect=runner),patch.object(subprocess,"check_output",return_value=listener),contextlib.redirect_stdout(dst):
        try:exec(compile(code(n),str(n),"exec"),{"open":lambda f:io.StringIO(answer+"\n")})
        except SystemExit as exc:
            assert bad and str(exc).startswith("STOP "),str(exc)
            if expected:assert str(exc)==expected
            return
        assert not bad,(n,"accepted")
    return dst.getvalue()
assert args["LISTEN_PIN"] in run(295)
listener=listener.replace(":22",":8080")
run(295,bad=True)
listener=listener.replace(":8080",":22")
for name in ["LISTEN_PIN","HISTORY_PIN","CP_PIN","FROZEN_PIN","TEMP_PIN","MANIFEST_SHA256","MOVE_SYSTEM"]:
    with patch.dict(args,{name:"0"*64}):run(296,bad=True)
run(296,"no",True)
print("LISTENER_AND_CARD_REFUSALS_OK",flush=True)
targets=["migrate","audit","candidate.card"]
for name in targets:
    for side in ("before","after"):
        child=os.fork()
        if child==0:
            link=os.link
            def stop(src,dst,**kw):
                if dst==name and side=="before":os.kill(os.getpid(),signal.SIGKILL)
                link(src,dst,**kw)
                if dst==name and side=="after":os.kill(os.getpid(),signal.SIGKILL)
            with patch.object(os,"link",stop):run(296)
            os._exit(3)
        assert os.waitpid(child,0)[1]==signal.SIGKILL
        assert (private/name).exists()==(side=="after")
        assert "CARD_READY" in run(296)
        assert all((private/x).stat().st_nlink==1 and (private/x).stat().st_mode==0o100600 for x in targets)
        for x in targets:(private/x).unlink()
        print("KILL_RESUME_OK",name,side,flush=True)
    path=private/name
    put(path,b"different")
    run(296,bad=True)
    assert path.read_bytes()==b"different" and sum((private/x).exists() for x in targets)==1
    path.unlink()
    path.symlink_to(private/"CP_FILE")
    run(296,bad=True)
    assert path.is_symlink()
    path.unlink()
assert run(296)==run(296)
for n in (297,298,299):run(n,bad=True,pin="bad")
doc=(product/"deploy/lan/transition/SUCCESSION.md").read_text()
expected=re.search(r"(?m)^(execution_deliveries\|node_id,phase,tenant_id\n[\s\S]+?)^"+chr(96)*3,doc)[1]
def sql(cmd,**kw):
    assert kw["input"] in doc and "--single-transaction" in cmd and "ON_ERROR_STOP=1" in cmd
    return SimpleNamespace(stdout=expected if "operator check" in kw["input"] else "")
assert "TRANSITION_RIGHTS_OK" in run(297,"founder",runner=sql)
run(297,"wrong",True,sql)
run(297,"founder",True,lambda *a,**k:SimpleNamespace(stdout="other|extra\n"))
def audit(cmd,**kw):
    assert kw["env"]["INV_AUDIT_DSN"]=="fixture"
    return SimpleNamespace(stdout=json.dumps(dict(status=status)))
status="requires_review"
run(298,bad=True,runner=audit)
status="matches_reviewed_policy"
assert "TRANSITION_PROFILE_OK" in run(298,runner=audit)
flags=set()
def grant(cmd,**kw):
    a=json.loads(kw["input"])
    assert a[a.index("--user-id")+1]==uid and a[a.index("--person-id")+1]==person
    item=a[a.index("--grant")+1]
    preview=dict(active=True,personBound=bool(flags),operatorEnabled=bool(flags),before=sorted(flags),after=sorted(flags|{item}),approvalMode="independent-two",warnings=["CONTAINMENT_NEEDS_TWO_OTHER_APPROVERS"] if (flags|{item}) & {"can_contain","can_resume"} else [],confirm=None if item in flags else "UNPRINTABLE")
    if "--apply" in a:
        assert item not in flags and a[-1]=="UNPRINTABLE"
        flags.add(item);preview.update(applied=True)
    return SimpleNamespace(returncode=0,stdout=json.dumps(preview))
for label in ("PERSON_MISMATCH","PERSON_ALREADY_BOUND","CHECK_AGAIN","SENSITIVE_PLACEHOLDER"):
    def refuse(*a,**k):return SimpleNamespace(returncode=2,stdout=json.dumps({"refused":label}))
    run(299,uid,True,refuse,expected="STOP "+("GRANT_REFUSED" if label=="SENSITIVE_PLACEHOLDER" else label))
def unexpected(*a,**k):
    v=json.loads(grant(*a,**k).stdout)
    v.update(warnings=["RELEASE_NEEDS_ANOTHER_ACCEPTOR"])
    return SimpleNamespace(returncode=0,stdout=json.dumps(v))
run(299,uid,True,unexpected,expected="STOP warnings")
print("WARNING_AND_REFUSAL_CODES_OK")
run(299,"wrong",True,grant)
assert not flags
for _ in range(2):
    out=run(299,uid,runner=grant)
    assert "UNPRINTABLE" not in out and out.count("GRANT_OK ")==3
assert flags=={"can_approve","can_contain","can_resume"}
(state/"requester.uuid").write_text(str(uuid4())+"\n")
run(299,uid,True,grant)
print("S4_GUARDS_OK PRODUCT_STORE_REAL DB_TTY_MOCK")
