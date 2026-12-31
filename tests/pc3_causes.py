"""Only on the isolated GitHub host."""
import os,subprocess,time,sys,tempfile,threading,collections,json
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
assert os.environ["RUNNER_ENVIRONMENT"]=="github-hosted"
mode=sys.argv[1]
def run(*a):
    return subprocess.check_output(a,stderr=subprocess.DEVNULL,text=True,timeout=20).strip()
def docker(*a):return run("docker",*a)
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ready")
    def log_message(self,*args):pass
def cp():
    server=ThreadingHTTPServer(("127.0.0.1",8080),Handler)
    threading.Thread(target=server.serve_forever,daemon=True).start()
if mode!="absent":cp()
root=Path(tempfile.mkdtemp())
live=root/"live"
certs=root/"certs"
live.mkdir()
certs.mkdir()
run("openssl","req","-x509","-nodes","-newkey","rsa:2048","-days","1","-keyout",certs/"cp.key","-out",root/"cp.crt","-subj","/CN=cp.sv.lan","-addext","subjectAltName=DNS:cp.sv.lan")
def cert():(certs/"cp.crt").write_bytes((root/"cp.crt").read_bytes())
if mode!="late-cert":cert()
host="late.invalid" if mode=="unresolved" else "127.0.0.1"
hosts=root/"hosts"
hosts.write_text("127.0.0.1 localhost\n")
def config():
    (live/"cp-gateway.conf").write_text("server { listen 443 ssl; server_name cp.sv.lan; ssl_certificate /etc/nginx/certs/cp.crt; ssl_certificate_key /etc/nginx/certs/cp.key; location / { proxy_pass http://"+host+":8080; } }")
if mode!="late-config":config()
if mode in ("wildcard","loopback"):
    docker("run","-d","--network","host","--name","prior","nginx:1.27-alpine","sh","-c","echo 'server { listen 127.0.0.2:443; return 200; }' >/etc/nginx/conf.d/default.conf; exec nginx -g 'daemon off;'")
    time.sleep(1)
    assert run("curl","--noproxy","*","-fsS","http://127.0.0.2:443/")==""
    if mode=="loopback":
        f=live/"cp-gateway.conf"
        f.write_text(f.read_text().replace("listen 443 ssl","listen 127.0.0.1:443 ssl"))
docker("run","-d","--network","host","--name","sv","--restart","unless-stopped","-v",f"{Path.cwd()}/deploy/release/nginx/nginx.conf:/etc/nginx/nginx.conf:ro","-v",f"{live}:/etc/nginx/conf.d:ro","-v",f"{live}:/usr/share/nginx:ro","-v",f"{certs}:/etc/nginx/certs:ro","-v",f"{hosts}:/etc/hosts:ro","nginx:1.27-alpine")
start=time.monotonic()
def state():
    print("STATE",mode,round(time.monotonic()-start,3),docker("inspect","-f","{{.State.Status}} {{.RestartCount}} {{.State.ExitCode}}","sv"))
    logs=subprocess.run(["docker","logs","sv"],capture_output=True,text=True)
    print("PORT",mode,len(run("ss","-H","-lnt","sport = :443").splitlines()))
    errors=set()
    for line in logs.stderr.splitlines():
        if "[emerg]" in line:
            import re
            errors.add(re.sub(r"^.*?\[emerg\] [0-9]+#[0-9]+: ","",line)[:200])
    for line in sorted(errors)[:5]:print("NGINX",mode,line)
    print("ERRORS",mode,[(x,logs.stderr.count(x)) for x in ("host not found","cannot load certificate","Address already in use","Connection refused","emerg")])
def probe():
    p=subprocess.run(["curl","--noproxy","*","-s","-w","%{response_code}","-o","/dev/null","--cacert",root/"cp.crt","--max-time","1","--resolve","cp.sv.lan:443:127.0.0.1","https://cp.sv.lan/readyz"],capture_output=True,text=True)
    return (p.returncode,p.stdout)
counts=collections.Counter()
for i in range(21):
    time.sleep(max(0,start+i-time.monotonic()))
    counts[probe()]+=1
print("FIRST",mode,counts)
state()
if mode=="late-cert":cert()
if mode=="late-config":config()
if mode=="absent":cp()
if mode=="unresolved":hosts.write_text("127.0.0.1 localhost late.invalid\n")
if mode=="wildcard":
    assert counts[(7,"000")]==21
    docker("stop","prior")
if mode=="loopback":
    assert counts[(0,"200")]>=19
    assert docker("inspect","-f","{{.RestartCount}}","sv")=="0"
for i in range(135):
    if probe()==(0,"200"):break
    time.sleep(1)
print("AFTER",mode,probe(),round(time.monotonic()-start,3))
state()
if mode=="late-config":
    docker("exec","sv","nginx","-t")
    docker("exec","sv","nginx","-s","reload")
    time.sleep(1)
    print("RELOADED",mode,probe())
assert probe()==(0,"200")
