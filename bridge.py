"""Only synthetic public input and an enumerated, parsed public response cross hosted jobs."""
import os, sys, secrets, re, json, shutil, time, subprocess
from pathlib import Path
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from hashlib import sha256
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
sys.path.insert(0,str(Path('tools').resolve()))
import node_writer_evidence as ev
import node_writer_window as win

def require(v):
    if not v:raise ValueError('public bridge refused')
def sha(raw):return sha256(raw).hexdigest()
def create():
    now=datetime.now(timezone.utc).replace(microsecond=0)
    items={name:[secrets.token_hex(32),'exited',0,False,False,(now-timedelta(minutes=2)).isoformat(),
                 (now-timedelta(minutes=1)).isoformat(),0,'unless-stopped'] for name in (ev.API,ev.WORKER,ev.OBSERVER)}
    raw=ev.canonical(dict(purpose=win.PURPOSE,tenant=str(uuid4()),epoch=str(uuid4()),writers=items,
                    logins=['synthetic_writer'],expires=(now+timedelta(minutes=59)).isoformat()))
    ev.checked(raw)
    Path('input').mkdir()
    Path('input/stopped.json').write_bytes(raw)
    print('digest='+sha(raw))
def validate(folder,original,pin):
    raw=(folder/'stopped.json').read_bytes()
    require(raw==original and sha(raw)==pin)
    doc=ev.checked(raw)
    require(doc['logins']==['synthetic_writer'] and set(doc['writers'])=={ev.API,ev.WORKER,ev.OBSERVER})
    pub=(folder/'operator.pub').read_bytes()
    key=ser.load_pem_public_key(pub)
    require(isinstance(key,Ed25519PublicKey) and key.public_bytes(ser.Encoding.PEM,ser.PublicFormat.SubjectPublicKeyInfo)==pub)
    digest=sha(key.public_bytes(ser.Encoding.DER,ser.PublicFormat.SubjectPublicKeyInfo))
    require((folder/'operator.spki-sha256').read_bytes()==(digest+'\n').encode())
    sig=(folder/'stopped.sig').read_bytes()
    require(len(sig)==64)
    key.verify(sig,win.PURPOSE.encode()+b'\0'+raw)
    return doc
NAMES={'operator.pub','operator.spki-sha256','stopped.json','stopped.sig'}
def verify():
    src=Path('returned')
    require({p.name for p in src.iterdir()}==NAMES)
    require(sha(ev.canonical({name:sha((src/name).read_bytes()) for name in sorted(NAMES)}))==os.environ['RETURN_PIN'])
    doc=validate(src,Path('input/stopped.json').read_bytes(),os.environ['INPUT_PIN'])
    home=Path('/root/bridge-trust')
    home.mkdir(mode=0o700)
    dest=home/'writer-windows'/doc['tenant']/doc['epoch']
    dest.mkdir(parents=True,mode=0o700)
    for name in NAMES:ev.exclusive((home if name.startswith('operator.') else dest)/name,(src/name).read_bytes())
    require(win.load_window(home,doc['tenant'],doc['epoch'])=={k:doc[k] for k in ('writers','logins')})
    print('LINUX_PRODUCT_VERIFIED')

def windows():
    from winpty import PtyProcess
    import threading
    # The logon token and its registered profile identify the child, not the inherited runner environment.
    sid=Path('identity.txt').read_text('ascii').strip()
    require(re.fullmatch(r'S-1-5-21-(?:[0-9]+-){3}[0-9]+',sid))
    lookup=r'''$ErrorActionPreference='Stop'
$id=[Security.Principal.WindowsIdentity]::GetCurrent()
if ([Security.Principal.WindowsPrincipal]::new($id).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'ordinary user required' }
$id.User.Value
$id.Name
(Get-ItemProperty -LiteralPath ('HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList\'+$id.User.Value)).ProfileImagePath
[Environment]::ExpandEnvironmentVariables((Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList').ProfilesDirectory)
'''
    observed,name,home,profiles=subprocess.check_output(['powershell.exe','-NoProfile','-Command',lookup],text=True).splitlines()
    require(observed==sid and name.lower()==os.environ['COMPUTERNAME'].lower()+r'\svsynthetic')
    require(Path(home).parent==Path(profiles) and Path(home).name.lower()=='svsynthetic' and Path(home).resolve(strict=True)==Path(home))
    tmp=Path(home)/'AppData/Local/Temp'
    tmp.mkdir(parents=True,exist_ok=True)
    os.environ.update(USERPROFILE=home,USERNAME=name.split('\\')[-1],TEMP=str(tmp),TMP=str(tmp),
                      APPDATA=str(Path(home)/'AppData/Roaming'),LOCALAPPDATA=str(tmp.parent))
    require(Path.home()==Path(home))
    os.environ['PATH']=str(Path(sys.executable).parent)+os.pathsep+os.environ['PATH']
    modules=Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/Modules'
    require(modules.is_dir())
    os.environ['PSModulePath']=str(modules)
    subprocess.run([str(modules.parent/'powershell.exe'),'-NoProfile','-NonInteractive','-Command',
                    "$ErrorActionPreference='Stop'; Get-Command Get-Acl -CommandType Cmdlet | Out-Null; Get-Acl -LiteralPath $env:USERPROFILE | Out-Null"],
                   check=True,timeout=20,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    root=Path.home()/'SaintVisionIssuance'
    keys=root/'writer-operator'
    exchange=root/'exchange'
    from public_keys import public
    src=Path('public145/product.pub').resolve()
    fingerprint=public(src.read_bytes())
    for p in [root,keys,exchange,root/'issuance']:
        p.mkdir()
        subprocess.run(['powershell','-NoProfile','-Command',"$me=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value; icacls '"+str(p)+"' /inheritance:r /grant:r \"*${me}:(OI)(CI)F\"; exit $LASTEXITCODE"],check=True,stdout=subprocess.DEVNULL)
    from node_bootstrap_windows import secure, CHECK, TRUST
    require(TRUST==root)
    for target,private in ((keys,True),(exchange,False)):
        try:
            secure(target,owner_only=private)
        except ValueError:
            # Re-run the identical read-only product predicate solely to classify the refusal.
            diagnostic='try {\n'+CHECK+r'''
} catch {
    $labels=@('local NTFS required','reparse point','owner','parent owner','null ACL','unsupported ACL','owner only','untrusted ACL')
    $reason=[array]::IndexOf($labels,$_.Exception.Message)
    $depth=0
    $where=$env:SV_CHECK_PATH
    while ($where -and $where -ne $target -and $depth -lt 8) {
        $depth++
        $where=[IO.Path]::GetDirectoryName($where)
    }
    Write-Output ('CHECK {0} AT {1} LINE {2}' -f ($reason+1),$depth,$_.InvocationInfo.ScriptLineNumber)
    exit 1
}'''
            shell=Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
            result=subprocess.run([str(shell),'-NoProfile','-NonInteractive','-Command',diagnostic],
                env=dict(os.environ,SV_CHECK_PATH=str(target),SV_OWNER_ONLY=str(int(private))),
                capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW,timeout=20)
            tag=result.stdout.strip()
            if re.fullmatch(rb'CHECK [0-8] AT [0-8] LINE [0-9]{1,3}',tag):
                Path('diag.txt').write_bytes(tag)
            raise ValueError('private folder refused') from None
    raw=Path('input/stopped.json').read_bytes()
    pin=Path('pin.txt').read_text('ascii').strip()
    require(sha(raw)==pin)
    ev.checked(raw)
    ev.exclusive(exchange/'stopped.json',raw)
    def execute(file,answers,marker):
        Path('stage.txt').write_text(file,encoding='ascii')
        script=Path(file).read_text('utf8').replace('<전송 폴더의 절대 경로>',str(exchange)).replace('<NB-136b가 낸 해시>',pin)
        script=script.replace('<승인된 Python의 절대 경로>',sys.executable).replace('<후보 저장소 폴더의 절대 경로>',str(Path.cwd()))
        script=script.replace('<옮겨 온 product.pub의 절대 경로>',str(src)).replace('<PC3 화면에서 적은 지문 64자>',fingerprint)
        ps=root/'prompt.ps1'
        ps.write_text("$ErrorActionPreference='Stop'\n"+script+"\nif ($LASTEXITCODE) {exit 1}\n'FINISHED_OK'\n",encoding='utf-8-sig')
        proc=PtyProcess.spawn(['powershell.exe','-NoProfile','-File',str(ps)],dimensions=(75,230),cwd=str(Path.cwd()),env=dict(os.environ))
        CLEAN = re.compile(r"\x1b(\][^\x07\x1b]*(\x07|\x1b\\)|\[[0-9;?]*[ -/]*[@-~]|[=>()][0-9A-Z]?)")
        stream=[]
        def pump():
            try:
                while True:stream.append(proc.read(4096))
            except (EOFError,OSError):pass
        thread=threading.Thread(target=pump,daemon=True)
        thread.start()
        pos=0
        try:
            for step,(match,answer) in enumerate([*answers,(marker,None),('FINISHED_OK',None)]):
                until=time.monotonic()+110
                while time.monotonic()<until:
                    text=CLEAN.sub('', ''.join(stream))
                    idx=text.find(match,pos)
                    if idx>=0:break
                    if not proc.isalive():
                        thread.join(timeout=2)
                        text=CLEAN.sub('', ''.join(stream))
                        idx=text.find(match,pos)
                        if idx>=0:break
                        tags=('Writer window refused','ModuleNotFoundError','UnauthorizedAccess','CommandNotFoundException','PSSecurityException','PermissionError','No such file','SyntaxError','Traceback')
                        flags=''.join('1' if t in text else '0' for t in tags)
                        Path('diag.txt').write_text(f'PROMPT {step} FLAGS {flags}',encoding='ascii')
                        raise ValueError('stage '+file)
                    time.sleep(.1)
                else:
                    tags=('Operator','password','keygen','FINISHED_OK','Writer window refused','Traceback','SIGN','Error','Exception')
                    flags=''.join('1' if t in text else '0' for t in tags)
                    Path('diag.txt').write_text(f'PROMPT {step} FLAGS {flags}',encoding='ascii')
                    raise TimeoutError(file)
                pos=idx+len(match)
                if answer:proc.write(answer+'\r')
            require(proc.wait()==0)
        finally:
            if proc.isalive():proc.terminate(force=True)
    pwd=secrets.token_hex(20)
    prompt='Operator key password:'
    execute('key.ps1',[(prompt,pwd)]*2,'keygen OK')
    execute('sign.ps1',[('with SIGN:', 'SIGN'),(prompt,pwd)],'sign OK '+pin)
    import public_release as first
    first.hosted()
    request=Path('outgoing/request.json').read_bytes()
    grant_pin=Path('grant.txt').read_text('ascii').strip()
    first.validate(request,grant_pin)
    ev.exclusive(exchange/'request.json',request)
    script=Path('release.ps1')
    script.write_text('& "'+sys.executable+'" -B tools/node_first_release_signing.py --folder "'+str(exchange)+'" --request-sha256 '+grant_pin,encoding='utf8')
    execute('release.ps1',[('with SIGN:', 'SIGN'),(prompt,pwd)],'sign OK '+grant_pin)
    response=(exchange/'response.json').read_bytes()
    first.sign.check_response(response,grant_pin)
    Path('answered').mkdir()
    ev.exclusive(Path('answered/response.json'),response)
    other=secrets.token_hex(20)
    execute('mode.ps1',[(prompt,other)]*2,'ENABLE_KEY_READY')
    execute('scope-147b.ps1',[],'PUBLIC_KEY_INSTALLED product '+fingerprint)
    require((root/'issuance/product.pub').read_bytes()==src.read_bytes())
    owner=(root/'approval-mode/writer-operator/operator.pub').read_bytes()
    require(public(owner)==(root/'approval-mode/writer-operator/operator.spki-sha256').read_text('ascii').strip())
    Path('owner146').mkdir()
    ev.exclusive(Path('owner146/owner.pub'),owner)
    out=Path('returned')
    out.mkdir()
    for name in NAMES:
        source=(keys if name.startswith('operator.') else exchange)/name
        require(not source.is_symlink() and source.is_file())
        ev.exclusive(out/name,source.read_bytes())
    validate(out,raw,pin)
    Path('outpin.txt').write_text(sha(ev.canonical({name:sha((out/name).read_bytes()) for name in sorted(NAMES)})),encoding='ascii')
if __name__=='__main__':
    require(os.environ.get('GITHUB_ACTIONS')=='true' and os.environ.get('RUNNER_ENVIRONMENT')=='github-hosted' and os.environ.get('GITHUB_REF')=='refs/heads/ci/codex/field-linkage')
    {'create':create,'windows':windows,'verify':verify}[sys.argv[1]]()
