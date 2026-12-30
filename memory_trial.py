"""Disposable Windows benchmark. Only fixture accounts and loopback login traffic."""
import concurrent.futures,hashlib,json,os,ssl,subprocess,threading,time,urllib.request,urllib.parse
from pathlib import Path
import psutil,socket,sys
assert os.name=="nt" and os.getenv("GITHUB_ACTIONS")=="true"
root=Path.cwd()
procs={}; samples=[]; phase="startup"; done=threading.Event()
def launch(group,argv,env=None):
    p=subprocess.Popen(argv,env=env,stdout=subprocess.DEVNULL,stderr=None if group=="observer" else subprocess.DEVNULL)
    procs[group]=p;return p
def sample():
    while not done.is_set():
        row={}
        for g,p in list(procs.items()):
            try:ps=psutil.Process(p.pid);tree=[ps]+ps.children(recursive=True)
            except psutil.Error:continue
            ws=commit=0
            for child in tree:
                try:m=child.memory_info();ws+=m.rss;commit+=m.private
                except psutil.Error:pass
            row[g]=(ws,commit)
        samples.append((phase,row,psutil.virtual_memory().available))
        done.wait(.25)
def command(*args):subprocess.run(args,check=True,stdout=subprocess.DEVNULL)
command("openssl","req","-x509","-newkey","rsa:2048","-nodes","-subj","/CN=localhost","-addext","subjectAltName=DNS:localhost,DNS:login.fixture.invalid","-keyout","leaf.key","-out","leaf.pem","-days","1")
(root/"Caddyfile").write_text("{\n admin off\n auto_https off\n}\nhttps://localhost:18443, https://login.fixture.invalid:18443 {\n tls leaf.pem leaf.key\n reverse_proxy 127.0.0.1:18080\n}\n")
targets=json.loads((root/"observer-targets.json").read_text(encoding="utf-8-sig"))
for n in targets["targets"]:n["port"]=18443
local=socket.gethostbyname(socket.gethostname())
assert not local.startswith("127.")
with (Path(os.environ["SystemRoot"])/"System32/drivers/etc/hosts").open("a") as hosts:hosts.write("\n"+local+" login.fixture.invalid\n")
targets["observerHostAlias"]="NODE-E"
targets["targets"][-1]["host"]=local
targets["service"].update(host="login.fixture.invalid",port=18443,caFile=str(root/"leaf.pem"))
(root/"targets.json").write_text(json.dumps(targets))
# The real guard code runs repeatedly against actual service status, with a fixture SSH witness.
(root/"guard-memory.ps1").write_text("""
. "$PSScriptRoot/publication.ps1"
function ssh.exe{$global:LASTEXITCODE=0;'CUTOVER_WATCH closed'}
$s=@{backend='EventLog';gateway='Schedule';journal="$PSScriptRoot/guard-memory.jsonl";generation='fixture';lock="$PSScriptRoot/guard-memory.lock"}
Write-PublicationEvent $s.journal published fixture
while($true){Test-PublicationGuard $s;Start-Sleep -Seconds 1}
""")
env=dict(os.environ,KC_BOOTSTRAP_ADMIN_USERNAME="fixture",KC_BOOTSTRAP_ADMIN_PASSWORD="fixture-only",JAVA_OPTS_KC_HEAP="-Xms128m -Xmx512m")
t=threading.Thread(target=sample,daemon=True);t.start()
try:
    launch("gateway",[str(root/"caddy.exe"),"run","--config","Caddyfile"])
    launch("guard",["powershell","-NoProfile","-File","guard-memory.ps1"])
    launch("observer",["python","observer.py","run","--targets","targets.json","--out-dir","trial-out","--progress-log","progress.jsonl","--allow-self-target","NODE-E","--label","fixture","--duration-seconds","1200","--connect-timeout","1"])
    launch("login",[str(root/"keycloak-26.4.7/bin/kc.bat"),"start-dev","--http-host=127.0.0.1","--http-port=18080","--hostname=https://localhost:18443"],env)
    ctx=ssl.create_default_context(cafile="leaf.pem")
    base="https://localhost:18443/realms/master/protocol/openid-connect"
    def login(i):
        data=urllib.parse.urlencode(dict(grant_type="password",client_id="admin-cli",username="fixture",password="fixture-only")).encode()
        with urllib.request.urlopen(base+"/token",data=data,context=ctx,timeout=10) as res:assert json.load(res).get("access_token")
    for _ in range(240):
        if any(p.poll() is not None for p in procs.values()):raise RuntimeError("component stopped "+str([k for k,p in procs.items() if p.poll() is not None]))
        try:login(0);break
        except OSError:time.sleep(1)
    else:raise TimeoutError("startup")
    phase="idle";time.sleep(25)
    phase="concurrent"
    with concurrent.futures.ThreadPoolExecutor(8) as ex:list(ex.map(login,range(120)))
    assert all(p.poll() is None for p in procs.values())
finally:
    done.set();t.join()
for stage in ("startup","idle","concurrent"):
    rows=[r for ph,r,_ in samples if ph==stage and set(r)==set(procs)]
    assert rows
    peak=lambda pick:max(sum(v[pick] for v in r.values()) for r in rows)/2**20
    print("MEMORY_STAGE",stage,len(rows),"peak_ws_mib",round(peak(0),1),"peak_private_mib",round(peak(1),1),"components_peak_ws_mib",json.dumps({k:round(max(r[k][0] for r in rows)/2**20,1) for k in procs}))
