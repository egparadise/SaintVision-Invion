"""Disposable fixture. Never invoke an engine or product service."""
from pathlib import Path
import json,sys,os,time,hashlib,subprocess,re,uuid,contextlib,io,ctypes,tarfile,tempfile
from types import SimpleNamespace as NS
from unittest.mock import patch
from datetime import datetime,timezone,timedelta
here=Path(__file__).resolve().parent
if not os.name=="nt": sys.path.insert(0,str(Path.cwd()/"tools"))
win=os.name=="nt"
sys.stdout.reconfigure(encoding="utf-8",errors="backslashreplace")
revision="825de23c349467ee959921bf426ded0194bdb7a8"
doc=(here/"before.md").read_text(encoding="utf8")
gate,linux,windows=re.findall(r"```(?:bash|powershell)\n(.*?)```",doc,re.S)
body=linux.split("<<'PY'\n")[1].split("\nPY\n")[0]
assert body==windows.split("@'\n")[1].split("\n'@ |")[0]
def sha(b): return hashlib.sha256(b).hexdigest()
def put(p,b):
    p.parent.mkdir(parents=True,exist_ok=True)
    p.write_bytes(b if isinstance(b,bytes) else json.dumps(b).encode())
def data(p): return json.loads(p.read_bytes())
def need(v,msg):
    if not v: raise ValueError(msg)
os.umask(0o077)
if len(sys.argv)>1:
    case=Path(sys.argv[1])
    meta=data(case/"meta")
    stage=meta["stage"]
    root=case/"data" if win else Path("/etc/saintvision")
    if win:
        sys.argv=sys.argv[sys.argv.index("-"):]
        source=sys.stdin.read().removeprefix("\ufeff")
        assert source.strip()==body.strip()
        sys.modules["node_bootstrap_windows"]=NS(TRUST=root,secure=lambda p:p)
        sys.modules["node_transition_approval"]=NS(NODE=re.compile("nod_[A-Z0-9]{26}"),unique=dict)
        sys.modules["pc5_manager"]=NS(engine=lambda:["fixture"],**{"VOLUME":str(uuid.uuid4())})
    else:
        source=sys.stdin.read()
        sys.argv=sys.argv[sys.argv.index("-"):]
        from node_transition_approval import TRUST
        from pc5_manager import VOLUME
    if stage=="gate":
        import psycopg
        def evidence(*a):
            if meta["reject"]=="blocked":
                print("TEST_STOP_BLOCKED",flush=True)
                raise ValueError("stop / block")
            return {"epoch":"current"}
        sys.modules["node_writer_evidence"]=NS(evidence=evidence)
        sys.modules["node_overlap_authorization"]=NS(utc=datetime.fromisoformat)
    def fake(a,**kw):
        if a[0]=="git":
            if not win: return original(a,**kw)
            return NS(stdout={"--show-toplevel":str(here),"HEAD":revision,"tools":"H tools/tool" if "ls-files" in a else ""}[a[-1]].encode())
        if stage=="gate":
            assert "--expect" in a and "switched" in a
            return NS(stdout=b"")
        assert "ls" in a or "inspect" in a
        kind=meta["reject"]
        out=b""
        if "volume" in a and kind=="volume":
            name=sys.modules["pc5_manager"].VOLUME
            out=json.dumps([dict(Name=name)]).encode() if "inspect" in a else (name+"\n").encode()
        if "container" in a and kind=="container":
            out=b"test" if "ls" in a else json.dumps([dict(Id="test",Name="/test",Config={"Cmd":[meta["node"]],"Entrypoint":[]},Mounts=[])]).encode()
        return NS(stdout=out)
    original=subprocess.run
    if meta["reject"]=="interrupt":
        if win:
            move=ctypes.windll.kernel32.MoveFileExW
            def crash(*a):
                assert move(*a)
                os._exit(44)
            ctypes.windll.kernel32.MoveFileExW=crash
        else:
            move=ctypes.CDLL(None).renameat2
            def crash(*a):
                assert move(*a)==0
                os._exit(44)
            ctypes.CDLL=lambda *a,**kw:NS(renameat2=crash)
    with patch.object(subprocess,"run",fake):
        exec(compile(source,"field","exec"),{})
    sys.exit()
case=Path(tempfile.mkdtemp(dir=here))
root=case/"data" if win else Path("/etc/saintvision")
if not win:
    assert not root.exists()
    from node_transition_approval import TRUST
slot="node5" if win else "node3"
node="nod_"+"A"*26
op=str(uuid.uuid4())
old=root/"previous.json"
state=root/"founding-server"
src=root/"handover"
plan=src/"plan-full/plan.json"
put(plan,dict(operation=op,expires=(datetime.now(timezone.utc)-timedelta(hours=1)).isoformat()))
put(old,dict(operation=op,planDigest=sha(plan.read_bytes()),members={"node"+str(i):dict(id=node) for i in range(1,6)},epoch="current",tenant="test",kill=[1,"key"],expires=data(plan)["expires"]))
put(root/"founding-node/public"/(slot+".json"),{"id":node})
put(src/"limits"/"keep.json",{})
put(src/"history-full/history.json",{})
if not win:
    import psycopg
    from psycopg.conninfo import make_conninfo
    dsn=make_conninfo(**{k.lower()[2:]:os.environ[k] for k in ["PGHOST","PGPORT","PGUSER","PGPASSWORD"] if k in os.environ},**{"dbname":os.environ.get("PGDATABASE",os.environ["PGUSER"])})
    put(state/"admin.dsn",dsn.encode())
    with psycopg.connect(dsn) as db:
        db.execute("CREATE SCHEMA sv_transition")
        db.execute("CREATE SCHEMA inv")
        db.execute("""CREATE FUNCTION inv.lock_approval_mode(text) RETURNS TABLE(mode text,version bigint) LANGUAGE sql AS $$ SELECT 'single-operator'::text,1::bigint $$""")
        db.execute("""CREATE FUNCTION sv_transition.approved_kill(text,text) RETURNS TABLE(gate_version int,approval_id text,gate_mode text,gate_mode_version bigint) LANGUAGE sql AS $$ SELECT 1,'key'::text,'single-operator'::text,1::bigint $$""")
put(root/"evidence/confirmed.json",{})
pin=sha(old.read_bytes())
if not win:
    put(TRUST/"founding"/op/"plan.json",plan.read_bytes())
    put(TRUST/"founding"/op/"plan-signatures.json",dict(receipt=dict(expires=(datetime.now(timezone.utc)+timedelta(hours=2)).isoformat())))
    put(root/"ledger",{"op":op,"done":False})
if win:
    with tarfile.open(src/(slot+".tar"),"w") as t:
        row=tarfile.TarInfo(slot+"/founding.json")
        row.size=old.stat().st_size
        t.addfile(row,io.BytesIO(old.read_bytes()))
    (src/"bundles").mkdir()
    (src/(slot+".tar")).rename(src/"bundles"/(slot+".tar"))
shim=case/("python-fixture.cmd" if win else "python-fixture")
if win:
    shim.write_text('@echo off\n"'+sys.executable+'" -I -B -X utf8 "'+str(Path(__file__).resolve())+'" "'+str(case)+'" %*\n',encoding="ascii")
else:
    shim.write_text('#!/bin/bash\nexec "'+sys.executable+'" -B "'+str(Path(__file__).resolve())+'" "'+str(case)+'" "$@"\n')
    shim.chmod(0o700)
def fill(s,*values):
    for v in values:s=re.sub("'<[^']+>'",lambda m:"'"+str(v)+"'",s,count=1)
    return s
def exercise(step,fail="",expect="none",marker="",ticket=None):
    put(case/"meta",dict(stage=step,reject=fail,node=node))
    if win:
        script=case/"field.ps1"
        cp=int(os.environ.get("TRIAL_CP","65001"))
        script.write_text(f"[Console]::InputEncoding=[Text.Encoding]::GetEncoding({cp})\n[Console]::OutputEncoding=[Text.Encoding]::GetEncoding({cp})\nif ([Console]::InputEncoding.CodePage -ne {cp}) {{throw 'code page'}}\nif ($PSVersionTable.PSVersion.Major -ne 5 -or $PSVersionTable.PSVersion.Minor -ne 1) {{ throw '5.1' }}\n"+fill(windows,shim,here,step,ticket,expect),encoding="utf-8-sig")
        cmd=[str(Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0/powershell.exe"),"-NoProfile","-NonInteractive","-File",script]
    else:
        text=fill(gate,old,pin) if step=="gate" else fill(linux,step,ticket,expect)
        cmd=["bash","-c",(here/"t0").read_text()+"\n"+text]
    opts={}
    if win:
        si=subprocess.STARTUPINFO()
        si.dwFlags|=subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow=0
        opts.update(creationflags=subprocess.CREATE_NEW_CONSOLE,startupinfo=si)
    r=subprocess.run(cmd,capture_output=True,**opts,env=dict(os.environ,REPO=str(Path.cwd()),PYTHON_BIN=str(shim),APPROVED_SHA=revision))
    out=(r.stdout+r.stderr).decode("utf8","replace")
    if bool(r.returncode)!=bool(fail) or marker not in out:
        print("FAIL",step,fail,r.returncode,re.sub("[0-9a-f-]{16,}|nod_[A-Z0-9]+","...",out[-500:]) if not win else ascii(re.sub("[0-9a-f-]{16,}|nod_[A-Z0-9]+","...",out[:1300])))
        raise SystemExit(1)
    return out
if not win:
    from cryptography import x509
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding,PublicFormat
    key=Ed25519PrivateKey.generate()
    subject=x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME,"fixture")])
    now=datetime.now(timezone.utc)
    cert=x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key()).serial_number(42).not_valid_before(now-timedelta(days=1)).not_valid_after(now+timedelta(days=1)).sign(key,None)
    put(state/"signer.pub",key.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw))
    material=TRUST/"founding"/op/"material"
    put(material/"ca.pem",cert.public_bytes(Encoding.PEM))
    doc=data(old)
    doc.update(caDigest=sha(cert.public_bytes(Encoding.PEM)),signerSpki=sha(key.public_key().public_bytes(Encoding.DER,PublicFormat.SubjectPublicKeyInfo)))
    for label,row in doc["members"].items():
        put(material/label/"node-cert.pem",cert.public_bytes(Encoding.PEM))
        put(material/label/"peer-policy.json",b"{}")
        row.update(policy=sha(b"{}"),leaf=sha(cert.public_bytes(Encoding.DER)),executable="x",endpoint="https://localhost:8999")
    put(old,json.dumps(doc,sort_keys=True,separators=(",",":")).encode())
    pin=sha(old.read_bytes())
    text=fill((here/"nb149").read_text(),old,state,src/"bundles")
    result=subprocess.run(["bash","-c","umask 022\n"+(here/"t0").read_text()+"\n"+text],capture_output=True,env=dict(os.environ,REPO=str(Path.cwd()),PYTHON_BIN=sys.executable))
    if result.returncode: print("NB149 failure",result.stderr.decode().splitlines()[-1][:100])
    assert result.returncode==0 and b"NODE_BUNDLES_READY" in result.stdout
    assert (src/"bundles/node3.tar").stat().st_mode&0o777==0o644
    print("PASS actual NB149 umask 022 five bundles")
    assert "TEST_STOP_BLOCKED" in exercise("gate","blocked",marker="STOP switched")
    original=old.read_bytes()
    other=plan.read_bytes()
    expiry=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()
    put(TRUST/"founding"/op/"plan.json",dict(operation=op,expires=expiry))
    put(old,dict(data(old),expires=expiry,planDigest=sha((TRUST/"founding"/op/"plan.json").read_bytes())))
    pin=sha(old.read_bytes())
    exercise("gate","clock",marker="NOT_EXPIRED")
    put(old,original);put(TRUST/"founding"/op/"plan.json",other)
    pin=sha(original)
    lines=exercise("gate",marker="STOPPED BLOCKED EXPIRED")
    gates={line.split()[1]:line.split()[2] for line in lines.splitlines() if line.startswith("GATE ")}
    assert set(gates)=={"node"+str(i) for i in range(1,6)}
    ticket=gates[slot]
    print("PASS PostgreSQL before and after expiry, blocked stop, five gate lines")
else:
    now=int(time.time())
    a=".".join([slot,op,pin,sha(plan.read_bytes()),node,str(now),str(now-3600)])
    ticket=a+"."+sha(a.encode())
def archive(step,fail="",expect="none",marker="",value=ticket):
    return exercise(step,fail,expect,marker,value)
look=archive("look",marker="FILES_SHA256")
want=look.split("FILES_SHA256 ")[1].split()[0]
for why in ["volume","container"]:
    archive("keep",why,want,"use NB-20" if why=="container" else "creation trace only")
record=root/"node5" if win else Path("/srv/saintvision-node")/slot
put(record/"record/container",b"x")
archive("keep","record",want,"creation trace only")
record.rename(case/"saved" if win else record.parent/"fixture")
partial=record.parent/("node5.new-test" if win else ".new.test")
partial.mkdir()
archive("keep","partial",want,"creation trace only")
partial.rename(record.parent/"staged-test")
def change(i,v):
    a=ticket.split(".")[:-1]
    a[i]=v
    b=".".join(a)
    return b+"."+sha(b.encode())
archive("keep","late",want,"expired or invalid",change(5,str(int(time.time())-900)))
archive("keep","wrong",want,"wrong gate",change(0,"node1" if win else "node5"))
for prefix,message in [("kept-","ALREADY_KEPT"),(".keeping-","KEEP_PENDING")]:
    saved=record.parent/(prefix+op+"-"+slot)
    saved.mkdir()
    if prefix=="kept-":
        archive("look","container","none","KEEP_PENDING")
        archive("keep","container",want,"KEEP_PENDING")
        record.mkdir()
        archive("look","phase","none","KEEP_PENDING")
        archive("keep","phase",want,"KEEP_PENDING")
        record.rename(record.parent/"with-kept")
    archive("look","phase","none",message)
    archive("keep","phase",want,message)
    saved.rename(record.parent/("sample"+message))
archive("keep","changed","x","changed since look")
archive("keep","ticket",want,"wrong gate",ticket+"x")
archive("keep","interrupt",want)
assert not plan.exists() and (src/"bundles").exists()
archive("keep",expect=want,marker="RECOVERY_NAMES_FREE")
archive("keep",expect=want,marker="RECOVERY_NAMES_FREE")
assert (src/"limits/keep.json").exists() and not (src/"bundles").exists()
assert archive("look",marker="FILES_SHA256").split("FILES_SHA256 ")[1].split()[0]==want
if not win:
    absent=gates["node1"]
    put(root/"founding-node/public/node1.json",{"id":node})
    parked=root/"handover-kept"
    parked.rename(root/"pc3-evidence")
    empty=archive("look",marker="FILES_SHA256",value=absent).split("FILES_SHA256 ")[1].split()[0]
    archive("keep",expect=empty,marker="RECOVERY_NAMES_FREE",value=absent)
    for i,why,msg in [(2,"container","use NB-207"),(4,"volume","creation trace only")]:
        name="node"+str(i)
        put(root/"founding-node/public"/(name+".json"),{"id":node})
        archive("look",why,"none",msg,gates[name])
    print("PASS no carried folders and mixed slot decisions")
print("PASS", "Windows PowerShell 5.1 CP"+os.environ.get("TRIAL_CP","65001") if win else "Linux DB gate", "volume container record tamper interrupted rename reentry limits")
if not win:
    shell=re.search(r"```bash\n(.*?)```",(here/"blocks.md").read_text(),re.S)[1]
    text=fill(shell,old,pin,root/"evidence")
    launcher=case/"next"
    launcher.write_text('#!/bin/bash\nexec "'+sys.executable+'" -B "'+str(here/"trial.py")+'" "$@"\n')
    launcher.chmod(0o700)
    r=subprocess.run(["bash","-c",(here/"t0").read_text()+"\n"+text],capture_output=True,env=dict(os.environ,REPO=str(Path.cwd()),PYTHON_BIN=str(launcher),APPROVED_SHA=revision))
    if r.returncode: print("NB340 stopped",ascii(r.stderr.decode("utf8","replace")[-180:]))
    assert not r.returncode and "앞 창설 switched" in r.stdout.decode() and "새 계획 없음" in r.stdout.decode()
    print("PASS NB347 to NB340 switched after archive")
