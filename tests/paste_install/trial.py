"""Paste the blocks into a real Windows PowerShell 5.1 window, one key after another, and look at the folder afterwards."""
import hashlib,os,re,shutil,sys,threading,time
from pathlib import Path
from winpty import PtyProcess
assert os.environ["RUNNER_ENVIRONMENT"]=="github-hosted"
HERE=Path(__file__).resolve().parent; KIT=HERE/"kit"; W=Path(os.environ["RUNNER_TEMP"])/"paste"; W.mkdir()
sha=lambda p:hashlib.sha256(Path(p).read_bytes()).hexdigest()
def block(f,start):
    t=(HERE/f).read_text("utf8").replace("\r\n","\n"); t=t[t.index(start):]; return re.search(r"(?ms)^```powershell\n(.*?)^```",t)[1]
NEW,OLD,K1=block("new-INSTALL.md","## PC5"),block("old-INSTALL.md","## PC5"),block("new-GUIDE.md","3. 관리자가 아닌 보통")
NAMES=sorted(p.name for p in KIT.glob("*.py")); assert len(NAMES)==6
CLEAN=re.compile(r"\x1b(\][^\x07\x1b]*(\x07|\x1b\\)|\[[0-9;?]*[ -/]*[@-~]|[=>()][0-9A-Z]?)")
def paste(name,text,source,before=""):
    # The runner starts us from PowerShell 7, whose module path hides the 5.1 commands. A window of its own has none of it.
    env={k:v for k,v in os.environ.items() if k.upper()!="PSMODULEPATH"}; env["USERPROFILE"]=str(W/name/"home")
    p=PtyProcess.spawn(["powershell.exe","-NoLogo","-NoProfile"],cwd=str(source),env=env,dimensions=(60,300)); raw=[]
    def pump():
        try:
            while True:raw.append(p.read(4096))
        except (EOFError,OSError):pass
    threading.Thread(target=pump,daemon=True).start()
    seen=lambda:CLEAN.sub("","".join(raw))
    def wait(what):
        end=time.monotonic()+90
        while not re.search(what,seen()):
            assert time.monotonic()<end,(name,seen()[-1500:]); time.sleep(.1)
    wait(r"PS [^\r\n]*>")
    for part in ([before] if before else [])+[text]:
        p.write(part.strip("\n").replace("\n","\r")+"\r"); time.sleep(.5)
    p.write("'DONE'+(6*7)\r"); wait("DONE42"); out=seen(); p.terminate(force=True); return out
def case(name,change=None,old=False,before="",files=()):
    source=W/name/"kit"; dest=W/name/"home/SaintVisionIssuance"; dest.mkdir(parents=True); shutil.copytree(KIT,source)
    if change:change(source,dest)
    out=paste(name,OLD if old else NEW,source,before)
    got={q.name:sha(q) for q in dest.iterdir()}; return out,got
GOOD={n:sha(KIT/n) for n in NAMES}
said=lambda out,n:len(re.findall(r"(?m)^OK "+re.escape(n)+r"\s*$",out))
def tamper(s,d):
    f=s/NAMES[0]; f.write_bytes(f.read_bytes()+b"# other\n"); m=s/"SHA256SUMS"; m.write_bytes(m.read_bytes().replace(GOOD[NAMES[0]].encode(),sha(f).encode()))
def source(s,d): (s/NAMES[3]).write_bytes(b"# other\n")
def exists(s,d): (d/NAMES[4]).write_bytes(b"kept\n")
def missing(s,d): (s/NAMES[5]).unlink()
def check(label,ok,detail):
    assert ok,(label,str(detail)[-2500:]); print("RESULT",label,flush=True)
PSV=os.popen('powershell -NoProfile -Command "$PSVersionTable.PSVersion.ToString()"').read().strip(); assert PSV.startswith("5.1"),PSV; print("SEEN PowerShell",PSV)
def one(which):
    if which=="old-installs-tampered-list":
        out,got=case(which,tamper,old=True); check(which,set(got)==set(NAMES) and got[NAMES[0]]!=GOOD[NAMES[0]] and "STOP manifest" in out,(got,out))
    elif which=="tampered-list-nothing":
        out,got=case(which,tamper); check(which,got=={} and "STOP manifest" in out and not any(said(out,n) for n in NAMES),(got,out))
    elif which=="changed-source-nothing":
        out,got=case(which,source); check(which,got=={} and "STOP source "+NAMES[3] in out and not any(said(out,n) for n in NAMES),(got,out))
    elif which=="missing-source-nothing":
        out,got=case(which,missing); check(which,got=={} and not any(said(out,n) for n in NAMES),(got,out))
    elif which=="existing-kept":
        out,got=case(which,exists); check(which,got=={NAMES[4]:hashlib.sha256(b"kept\n").hexdigest()} and "STOP exists "+NAMES[4] in out,(got,out))
    elif which=="bad-copy-stops":
        # A copy that reads back differently is made with a stand-in for one installed file only. The real command is loaded
        # first, because loading it later would replace the stand-in.
        fake="Get-Command Get-FileHash | Out-Null; function Get-FileHash { param($Algorithm,$LiteralPath) if ($LiteralPath -like '*SaintVisionIssuance*"+NAMES[2]+"') { [pscustomobject]@{Hash='0'*64} } else { [pscustomobject]@{Hash=[BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash([IO.File]::ReadAllBytes((Resolve-Path -LiteralPath $LiteralPath).ProviderPath))).Replace('-','')} } }"
        order=[l.split("  ")[1] for l in (KIT/"SHA256SUMS").read_text().splitlines()]; k=order.index(NAMES[2])
        out,got=case(which,before=fake); check(which,set(got)==set(order[:k+1]) and "STOP destination "+NAMES[2] in out and [bool(said(out,n)) for n in order]==[i<k for i in range(6)],(got,out))
    elif which=="good-installs":
        out,got=case(which); check(which,got==GOOD and all(said(out,n)==1 for n in NAMES) and re.search(r"(?m)^KIT_READY 6\s*$",out),(got,out))
    else:
        for good in (False,True):
            d=W/(which+str(good)); d.mkdir(); (d/"home").mkdir(); f=d/"check.ps1"; f.write_text("'RAN'+(5*5)\n")
            line=K1.replace("<Test-AgentsStopped.ps1의 경로>",str(f)).replace("<승인 해시>",sha(f) if good else "0"*64); assert "<" not in line
            out=paste(d.name,line,d); assert ("RAN25" in out)==good,out[-1500:]
        check("guide-runs-only-approved",True,"")
ALL=("old-installs-tampered-list","tampered-list-nothing","changed-source-nothing","missing-source-nothing","existing-kept","bad-copy-stops","good-installs","guide")
for a in ALL:one(a)
print("PASTE_TRIAL_DONE",len(ALL),flush=True)
