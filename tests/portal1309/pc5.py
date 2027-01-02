import ssl, socket, http.client, threading, time, urllib.request, io, json, hashlib, shutil, os, sys, subprocess as sp, zipfile
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path

assert os.name=="nt" and os.environ["RUNNER_ENVIRONMENT"]=="github-hosted"
HOME=Path(os.environ["LOCALAPPDATA"])
SCREEN=HOME/"SaintVisionScreen"
SCREEN.mkdir()
kit=Path(__file__).parent
for f in (kit/"portal").glob("*.py"): shutil.copy(f,SCREEN)
sys.path.insert(0,str(SCREEN))
import screen, screen_setup
screen_setup.init()
sha=lambda p: hashlib.sha256(p if isinstance(p,bytes) else Path(p).read_bytes()).hexdigest()
leaf=sha(SCREEN/"localhost.cer")
CLEAN=Path.cwd()
raw = urllib.request.urlopen("https://nginx.org/download/nginx-1.30.9.zip", timeout=60).read(); assert sha(raw) == "db2abd0f1a9fcee92a07ecaeb929a721fe40efe1171ea8cecb3317297791559a"
with zipfile.ZipFile(io.BytesIO(raw)) as z:
    for n in ("nginx.exe", "conf/mime.types"): (SCREEN / Path(n).name).write_bytes(z.read("nginx-1.30.9/" + n))
for n in ("portal-gateway.conf.template", "nginx.conf"): shutil.copy(CLEAN / "deploy/release/nginx" / n, SCREEN / n)
(SCREEN / "known_hosts").write_bytes(b"sv-screen-pc3 ssh-ed25519 AAAAsynthetic\n")
files = {"index.html": b'<script src="/auth-config.js"></script><script src="/assets/a.js"></script>', "auth-config.js": b"1", "assets/a.js": b"1"}
with zipfile.ZipFile(SCREEN / "1.zip", "w") as z:
    for n, c in files.items(): z.writestr(n, c)
raw, rev = (SCREEN / "1.zip").read_bytes(), "1" * 40
(SCREEN / "web.json").write_text(json.dumps(dict(schemaVersion="1.0.0", codeSHA=rev, workflow="frontend.yml", runId=1, runAttempt=1, artifactName="saintvision-web-dist", artifactId=1, zipFile="1.zip",
    zipSHA256=sha(raw), zipBytes=len(raw), fileCount=len(files), files={n: sha(c) for n, c in files.items()})))
issuer = "https://idp.test/realms/saintvision"
(SCREEN / "auth-config.js").write_bytes(("window.__SAINTVISION_CONFIG__ = " + json.dumps(dict(issuer=issuer, clientId="sv-portal", scope="openid inv.api", redirectUri="https://127.0.0.1:18443/callback")) + ";").encode())
v = {"$PC3": ".".join(["10", "0", "0", "3"]), "$Issuer": issuer, "$Revision": rev, "$Web": sha(SCREEN / "web.json"), "$Auth": sha(SCREEN / "auth-config.js"), "$Leaf": leaf,
     **{"'" + n + "'": sha(SCREEN / n) for n in ("known_hosts", "nginx.exe", "mime.types", "portal-gateway.conf.template", "nginx.conf")}}

block=(kit/"199c.ps1").read_text(encoding="utf8")
def seal(vals,ok):
    text=block
    for k,value in vals.items():
        assert text.count(k+"=''")==1,k
        text=text.replace(k+"=''",k+"='"+value+"'")
    path=kit/"filled.ps1"
    path.write_text(text,encoding="utf-8-sig")
    result=sp.run(["powershell.exe","-NoProfile","-File",str(path)],capture_output=True,timeout=50)
    assert (result.returncode==0)==ok
    if ok: assert b"SCREEN PIN" in result.stdout
    else: assert b"nginx.exe" in result.stderr and not (SCREEN/"screen.json").exists()
seal(v|{"'nginx.exe'":"0"*64},False)
seal(v,True)
print("NB199C_PIN_REFUSAL_AND_SEAL_OK")
work=SCREEN/"site";work.mkdir();(work/"logs").mkdir()
assets=work/"portal-assets";assets.mkdir()
(assets/"index.html").write_bytes(files["index.html"])
(work/"nginx.conf").write_text(screen.config(SCREEN,issuer),encoding="utf8")
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"gateway-ready")
httpd=HTTPServer(("127.0.0.1",18081),Handler)
threading.Thread(target=httpd.serve_forever,daemon=True).start()
cmd=[str(SCREEN/"nginx.exe"),"-p","./","-c","nginx.conf"]
assert b"nginx/1.30.9" in sp.check_output(cmd+["-v"],cwd=work,stderr=sp.STDOUT)
sp.run(cmd+["-t"],cwd=work,check=True)
p=sp.Popen(cmd,cwd=work)
try:
    screen.wait_port(18443,p)
    ctx=ssl.create_default_context(cafile=str(SCREEN/"ca.pem"))
    for path,want in [("/callback?code=synthetic",files["index.html"]),("/v1/ping",b"gateway-ready")]:
        c=http.client.HTTPSConnection("127.0.0.1",18443,context=ctx,timeout=8)
        c.request("GET",path)
        r=c.getresponse()
        assert r.status==200 and r.read()==want,r.status
        c.close()
    print("PC5_NGINX_1309_CONFIG_TLS_AND_PROXY_OK")
finally:
    sp.run(cmd+["-s","quit"],check=True,cwd=work)
    p.wait(timeout=15)
    httpd.shutdown()
