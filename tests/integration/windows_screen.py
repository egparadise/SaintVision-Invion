"""Disposable Windows client with the PC3 Linux installer under WSL2."""
import io,json,os,shutil,socket,subprocess as sp,sys,time,traceback,urllib.request,zipfile
from pathlib import Path
from playwright.sync_api import sync_playwright
from portal_bundle import sha

here=Path(__file__).parent
home=Path(os.environ["LOCALAPPDATA"])/"SaintVisionScreen"
ws=["wsl.exe","-d","far","-u","root","--"]
py=[sys.executable,"-IBu"]
def run(*cmd,data=b""):
    result=sp.run(cmd,input=data,capture_output=True,timeout=300)
    if result.returncode:
        for label in ("permission denied","access is denied","no such file","not found","failed to connect","timed out","could not resolve","could not get lock","cannot open","not been booted"):
            if label.encode() in result.stderr.lower():print(label.replace(" ","_"),"false")
        result.check_returncode()
    return result.stdout.decode("utf8",errors="replace").strip()
def linux(script,data=b""):
    return run(*ws,"bash","-ec",script,data=data)
def ok(step):
    print(step,"true",flush=True)

def fresh():
    assert os.name=="nt" and os.environ["RUNNER_ENVIRONMENT"]=="github-hosted" and os.environ["GITHUB_ACTIONS"]=="true"
    home.mkdir()

def present(pin):
    return run("powershell","-NoProfile","-Command","$ErrorActionPreference='Stop'; Test-Path Cert:\\LocalMachine\\Root\\"+pin)=="True"

def prepare(added):
    sid=run("powershell","-NoProfile","-Command","[Security.Principal.WindowsIdentity]::GetCurrent().User.Value")
    run("icacls",home,"/inheritance:r","/grant:r","*"+sid+":(OI)(CI)F")
    for n in ("screen_setup.py","screen.py","portal_pc5.py","portal_bundle.py"):
        shutil.copy(here/n,home/n)
    for n in ("portal-gateway.conf.template","nginx.conf"):
        shutil.copy(Path("deploy/release/nginx")/n,home/n)
    run(*py,home/"screen_setup.py","init")
    ok("generated")
    linux("""export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq openssh-server python3 iproute2
ssh-keygen -A
systemctl start ssh
install -d -m700 /etc/saintvision/sv-approval /root/probe
echo node3 >/etc/saintvision/sv-approval/slot
echo '{"status":"ready"}' >/root/probe/readyz
systemd-run --unit=probe /usr/bin/python3 -m http.server 8080 -b 127.0.0.1 -d /root/probe
""")
    ok("linux_ready")
    linux("cat >/usr/local/sbin/sv-screen && chmod 755 /usr/local/sbin/sv-screen",(here/"sv-screen").read_text("utf8").encode())
    linux("umask 077; cat >/root/screen.pub",(home/"screen.identity.pub").read_bytes())
    addr=linux("hostname -I").split()[0]
    assert "SCREEN CLOSED" in linux("""/usr/local/sbin/sv-screen add "$(ip route show default | awk '{print $3;exit}')" /root/screen.pub""")
    assert "SCREEN OPEN" in linux("/usr/local/sbin/sv-screen on")
    (home/"known_hosts").write_bytes(("sv-screen-pc3 "+linux("cut -d' ' -f1,2 /etc/ssh/ssh_host_ed25519_key.pub")+"\n").encode())
    ok("registered")
    raw=urllib.request.urlopen("https://nginx.org/download/nginx-1.28.0.zip",timeout=45).read()
    assert sha(raw)=="db8c7a529f84c819702bd1c50926b27d961a48b4f72fc7c46b30314fc2bbfd7c"
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        for name in ("nginx.exe","conf/mime.types"):
            (home/Path(name).name).write_bytes(z.read("nginx-1.28.0/"+name))
    root=Path("apps/web/dist")
    files={p.relative_to(root).as_posix():sha(p.read_bytes()) for p in root.rglob("*") if p.is_file()}
    with zipfile.ZipFile(home/"1.zip","w") as z:
        for name in files:z.write(root/name,name)
    raw=(home/"1.zip").read_bytes()
    rev=os.environ["GITHUB_SHA"]
    m=dict(schemaVersion="1.0.0",codeSHA=rev,workflow="frontend.yml",runId=1,runAttempt=1,
           artifactName="saintvision-web-dist",artifactId=1,zipFile="1.zip",zipSHA256=sha(raw),
           zipBytes=len(raw),fileCount=len(files),files=files)
    (home/"web.json").write_text(json.dumps(m))
    issuer="https://idp.test/realms/saintvision"
    auth=dict(issuer=issuer,clientId="sv-portal",scope="openid inv.api",redirectUri="https://127.0.0.1:18443/callback")
    (home/"auth-config.js").write_bytes(("window.__SAINTVISION_CONFIG__ = "+json.dumps(auth)+";").encode())
    run(*py,home/"screen_setup.py","seal",addr,issuer,rev,*(sha((home/n).read_bytes()) for n in ("web.json","auth-config.js","localhost.cer")))
    # Hosted runner has no interactive desktop for CurrentUser Root consent.
    # Install only this disposable leaf in the disposable machine store, remove in finally.
    import hashlib
    pin=hashlib.sha1((home/"localhost.cer").read_bytes()).hexdigest()
    assert not present(pin)
    run("certutil","-addstore","Root",home/"localhost.cer")
    added.append(pin)
    assert present(pin)
    ok("sealed")

def launch():
    startup=sp.STARTUPINFO()
    startup.dwFlags |= sp.STARTF_USESHOWWINDOW
    startup.wShowWindow=sp.SW_HIDE
    return sp.Popen([*py,home/"screen.py",sha((home/"screen.json").read_bytes())],stdout=sp.PIPE,stderr=sp.STDOUT,
                    creationflags=sp.CREATE_NEW_CONSOLE,startupinfo=startup)
def closed():
    for _ in range(20):
        if not run("powershell","-NoProfile","-Command","$ErrorActionPreference='Stop'; Get-NetTCPConnection -State Listen | Where-Object LocalPort -in 18081,18443 | Select-Object -ExpandProperty LocalPort"):
            return
        time.sleep(.2)
    raise AssertionError()
def exercise():
    for port in (18081,18443):
        with socket.socket() as s:
            s.bind(("127.0.0.1",port))
            s.listen()
            p=launch()
            out=p.communicate(timeout=20)[0]
            assert p.returncode and b"SCREEN STOP" in out and b"READY" not in out and s.getsockname()[1]==port
            ok("occupied_"+str(port))
    for mode in ("disconnect","forced","ctrl_c","restart"):
        p=launch()
        for line in p.stdout:
            if b"SCREEN READY" in line:break
            if b"SCREEN STOP" in line:
                print(line.split()[2].decode("ascii").strip(";").lower(),"false")
        else:raise AssertionError()
        with sync_playwright() as pw:
            browser=pw.chromium.launch(channel="msedge")
            page=browser.new_page()
            page.goto("https://127.0.0.1:18443/")
            page.get_by_role("button",name="조직 계정으로 로그인").first.wait_for()
            browser.close()
        ok(mode+"_login_screen")
        if mode=="forced":p.kill()
        elif mode=="ctrl_c":
            run(sys.executable,"-c","""import ctypes,sys,time
k=ctypes.windll.kernel32
k.FreeConsole()
assert k.AttachConsole(int(sys.argv[1]))
assert k.SetConsoleCtrlHandler(None,True)
assert k.GenerateConsoleCtrlEvent(0,0)
time.sleep(.4)
""",str(p.pid))
        else:assert "SCREEN CLOSED" in linux("/usr/local/sbin/sv-screen off")
        code=p.wait(40)
        assert (code==0 and b"SCREEN STOPPED" in p.stdout.read()) if mode=="ctrl_c" else code!=0
        closed()
        ok(mode+"_closed")
        if mode=="disconnect":assert "SCREEN OPEN" in linux("/usr/local/sbin/sv-screen on")
    assert "SCREEN REMOVED" in linux("/usr/local/sbin/sv-screen remove")
    ok("done")
if __name__=="__main__":
    try:
        fresh()
        def roots():
            return run("powershell","-NoProfile","-Command","$ErrorActionPreference='Stop'; (Get-ChildItem Cert:\\LocalMachine\\Root).Thumbprint | Sort-Object")
        before=roots()
        try:fresh()
        except FileExistsError:
            assert before==roots()
            ok("existing_folder_refused")
        else:raise AssertionError()
        added=[]
        with sp.Popen([*ws,"sleep","1300"],stdout=sp.DEVNULL,stderr=sp.DEVNULL) as hold:
            try:
                prepare(added)
                exercise()
            finally:
                hold.kill()
                for pin in added:
                    run("certutil","-delstore","Root",pin)
                    assert not present(pin)
                    ok("trust_removed")
    except Exception as e:
        for f in traceback.extract_tb(e.__traceback__):
            if f.filename==__file__:print("win_"+str(f.lineno),"false")
        print(type(e).__name__.lower(),"false")
        sys.exit(1)
