"""A fresh Windows VM, synthetic material and an interactive console only."""
import os,sys,json,subprocess,secrets,uuid,hashlib,datetime as dt
from pathlib import Path
import winpty
from cryptography.hazmat.primitives import serialization
assert os.environ["RUNNER_ENVIRONMENT"]=="github-hosted" and os.name=="nt"
import ast
source=Path("owner/tests/field_c19/keys_windows.py")
fn,=[f for f in ast.parse(source.read_bytes()).body if isinstance(f,ast.FunctionDef) and f.name=="own_files"]
exec(compile(ast.Module(body=[fn],type_ignores=[]),str(source),"exec"))
own_files()
os.environ.pop("PSModulePath",None)
sys.path.insert(0,str(Path("tools").resolve()))
import node_writer_evidence as tool
from node_bootstrap_windows import TRUST, secure, CHECK
assert not TRUST.exists()
B=json.loads(Path(__file__).with_name("blocks.json").read_bytes())["136c"]
home=TRUST/tool.OPERATOR
folder=TRUST/"transfer"
for target in (TRUST,home,folder):
    target.mkdir()
    subprocess.run(["powershell.exe","-NoProfile","-Command",r"""
    $ErrorActionPreference='Stop'
    $me=[Security.Principal.WindowsIdentity]::GetCurrent().User
    $acl=[Security.AccessControl.DirectorySecurity]::new()
    $acl.SetOwner($me)
    $acl.SetAccessRuleProtection($true,$false)
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($me,'FullControl','ObjectInherit,ContainerInherit','None','Allow'))
    [IO.Directory]::SetAccessControl($env:TRIAL_DIR,$acl)
    $check=Get-Acl -LiteralPath $env:TRIAL_DIR
    if ($check.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $me.Value) {throw 'trial owner'}
    if (!$check.AreAccessRulesProtected -or $check.Access.Count -ne 1) {throw 'trial ACL'}
    """],check=True,env=dict(os.environ,TRIAL_DIR=str(target)))
    try:secure(target,owner_only=True)
    except ValueError:
        err=subprocess.run(["powershell.exe","-NoProfile","-NonInteractive","-Command",CHECK],
             env=dict(os.environ,SV_CHECK_PATH=str(target),SV_OWNER_ONLY="1"),capture_output=True).stderr
        print("TRIAL_CHECK",target.name,[s for s in ("parent owner","owner only","owner","ACL","NTFS","point","Get-Acl","SecurityDescriptor","denied") if s.encode() in err])
        raise
pwd=secrets.token_hex(16)
def paste(text,answers,success=True):
    script=Path(os.environ["RUNNER_TEMP"])/"trial.ps1"
    script.write_text(text+"\nexit $LASTEXITCODE\n",encoding="utf-8-sig")
    child=winpty.PtyProcess.spawn(["powershell.exe","-NoProfile","-Command","& ([scriptblock]::Create([IO.File]::ReadAllText($env:RUNNER_TEMP+'\\trial.ps1')))"],dimensions=(50,250))
    got=""
    complete=""
    while child.isalive():
        try:
            part=child.read(4096)
            got+=part
            complete+=part
        except EOFError:break
        if answers and answers[0][0] in got:
            child.write(answers.pop(0)[1]+"\r")
            got=""
    child.wait()
    print("CONSOLE",len(answers),child.exitstatus,"Writer window refused" in complete,"OK" in complete,flush=True)
    assert not answers and (child.exitstatus==0)==success and pwd not in complete
    return got
prompt="password: "
out=paste(B[0],[(prompt,pwd),(prompt,pwd)])
assert "keygen OK "+(home/"operator.spki-sha256").read_text().strip() in out
saved=(home/"operator.pk8").read_bytes()
paste(B[0],[],False)
assert saved==(home/"operator.pk8").read_bytes()
stamp=dt.datetime.now(dt.timezone.utc)
writers={n:[secrets.token_hex(32),"exited",0,False,False,(stamp-dt.timedelta(minutes=1)).isoformat(),stamp.isoformat(),0,"no"]
         for n in [tool.API,tool.WORKER,tool.OBSERVER]}
raw=tool.canonical(dict(purpose=tool.window.PURPOSE,tenant=str(uuid.uuid4()),epoch=str(uuid.uuid4()),
                         writers=writers,logins=["fixture"],expires=(stamp+dt.timedelta(minutes=10)).isoformat()))
tool.checked(raw)
(folder/"stopped.json").write_bytes(raw)
pin=hashlib.sha256(raw).hexdigest()
def sign(h):
    return B[1].replace("<전송 폴더의 절대 경로>",str(folder)).replace("<NB-136b가 낸 해시>",h)
paste(sign("0"*64),[],False)
assert not (folder/"stopped.sig").exists()
assert "sign OK "+pin in paste(sign(pin),[("with SIGN: ","SIGN"),(prompt,pwd)])
pub=serialization.load_pem_public_key((home/"operator.pub").read_bytes())
pub.verify((folder/"stopped.sig").read_bytes(),tool.window.PURPOSE.encode()+b"\0"+raw)
print("COMPLETE 136c",*(hashlib.sha256(b.encode()).hexdigest() for b in B))
