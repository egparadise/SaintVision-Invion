"""Hosted PC5 Linux substitute for Windows 199c. Browser on PC3, no HTTP on the bridge."""
from contextlib import contextmanager
import base64,hashlib,json,re,shlex,socketserver,subprocess as sp,threading
from pathlib import Path
from job_channels import hosted
from s5_s8 import Middle,need,cmd,terminal_end,one,pin,HEX,ORIGIN

HOME=Path("/root/continuous-screen")
# Pass TLS bytes through docker exec without exporting any additional TCP port.
BRIDGE="""import os,socket,select
with socket.create_connection(('127.0.0.1',18443),timeout=10) as s:
    s.settimeout(30)
    while True:
        ready=select.select([0,s],[],[],45)[0]
        if not ready:break
        if 0 in ready:
            b=os.read(0,65536)
            if not b:break
            s.sendall(b)
        if s in ready:
            b=s.recv(65536)
            if not b:break
            while b:b=b[os.write(1,b):]
"""
@contextmanager
def bridge(ident):
    need(re.fullmatch(HEX,ident),"PC5 id")
    class Pipe(socketserver.BaseRequestHandler):
        def handle(self):
            with sp.Popen(["docker","exec","-i",ident,"/usr/bin/python3","-IBc",BRIDGE],
                          stdin=self.request,stdout=self.request,stderr=sp.DEVNULL) as proc:
                try:proc.wait(timeout=320)
                finally:
                    if proc.poll() is None:proc.kill()
    class Server(socketserver.ThreadingTCPServer):
        allow_reuse_address=True
        def handle_error(self,*a):pass
    with Server(("127.0.0.1",18443),Pipe) as server:
        worker=threading.Thread(target=server.serve_forever)
        worker.start()
        try:yield
        finally:
            server.shutdown()
            worker.join()

CONF="""user root;
pid /root/continuous-screen/trial.pid;
error_log /dev/null crit;
events {}
http {
  access_log off;
  include /etc/nginx/mime.types;
  server {
    listen 127.0.0.1:18443 ssl;
    ssl_certificate /root/continuous-screen/localhost.pem;
    ssl_certificate_key /root/continuous-screen/localhost.key;
    root /root/continuous-screen/web;
    location = /auth-config.js { alias /root/continuous-screen/auth-config.js; }
    location /v1/ { proxy_pass http://127.0.0.1:18081; proxy_set_header Host $http_host; proxy_buffering off; }
    location / { try_files $uri /index.html; }
  }
}
"""
ACTIVE=r"""set -eu
cd /root/continuous-screen
sha256sum --quiet -c trial.sums
ssh -NT -F none -i screen.identity -o IdentitiesOnly=yes -o IdentityAgent=none -o BatchMode=yes -o ExitOnForwardFailure=yes -o StrictHostKeyChecking=yes -o GlobalKnownHostsFile=none -o HostKeyAlias=node3 -o UserKnownHostsFile=/root/SaintVisionIssuance/node3.known -L 127.0.0.1:18081:127.0.0.1:8080 "sv-screen@$HOST" &
pid=$!
trap 'kill "$pid" 2>/dev/null || true; wait "$pid" || true' EXIT
nginx -c "$PWD/trial.conf"
trap 'nginx -c "$PWD/trial.conf" -s stop; kill "$pid" 2>/dev/null || true; wait "$pid" || true' EXIT
for i in {1..100}; do
  kill -0 "$pid"
  if ss -Hln 'sport = :18081' | grep -q '127.0.0.1:18081'; then
    echo SCREEN_READY
    read -r answer
    test "$answer" = FINISH
    exit 0
  fi
  sleep .1
done
exit 2
"""

class LinuxScreen(Middle):
    def screen_prepare(self):
        f,c=self.f,self.c
        src=f["auth_out"]/"public/auth-config.js"
        log=self.block("199b","pc3",ISSUER=c["issuer"],LOGIN_CA=c["login_ca"],DIR=c["config_dir"],API_SHA=pin(c["config_dir"]/"api.json"),OUT=f["auth_out"])
        auth=one("^("+HEX+")  "+re.escape(str(src))+"$",log)
        need(c["copy"]("pc3",src,"pc5",HOME/"auth-config.js",auth)==auth,"browser configuration")
        from relay_prepare import put
        put(c,"pc5",HOME/"trial.conf",CONF)
        self.call("pc5",r"""set -euo pipefail
cd /root/continuous-screen
umask 077
set -C
test -s web/index.html
test -z "$(find web -type l -print -quit)"
sha256sum screen.identity localhost.pem localhost.key trial.conf auth-config.js /root/SaintVisionIssuance/node3.known >trial.sums
find web -type f -print0 | sort -z | xargs -0 sha256sum >>trial.sums
nginx -t -c "$PWD/trial.conf"
""")
        self.sums=self.call("pc5","sha256sum </root/continuous-screen/trial.sums").split()[0]
    @contextmanager
    def screen(self):
        c=self.c
        need(self.call("pc5","sha256sum </root/continuous-screen/trial.sums").split()==[self.sums,"-"],"screen files")
        self.block("199d","pc3")
        try:
            with c["spawn"]("pc5","HOST="+shlex.quote(c["address"]["pc3"])+"\n"+ACTIVE) as proc:
                proc.expect_exact("SCREEN_READY",timeout=35)
                try:
                    with bridge(c["screen_container"]):yield
                finally:
                    proc.sendline("FINISH")
                    terminal_end(proc)
        finally:
            self.block("199e","pc3")
            self.call("pc5","set -eu\nports=$(ss -Hln 'sport = :18081 or sport = :18443')\ntest -z \"$ports\"")

def bind(c,m):
    from relay_prepare import run
    need(c["relay_tables_ready"] is True and c["origin"]==ORIGIN and c["login_backup"] is c["cold_records"]["S2"],"S2 and relay")
    ident=m.ids["pc5"]
    need(re.fullmatch(HEX,ident),"PC5 container")
    der=base64.b64decode(run(c,"pc5","base64 -w0 /root/continuous-screen/localhost.cer"),validate=True)
    need(hashlib.sha256(der).hexdigest()==c["screen_leaf"] and
        run(c,"pc5","openssl x509 -in /root/continuous-screen/localhost.pem -outform DER | sha256sum").split()==[c["screen_leaf"],"-"],"S0 screen leaf")
    need(run(c,"pc5","ssh-keygen -lf /root/continuous-screen/screen.identity.pub").split()[1]==c["screen_key_pin"],"S0 screen identity")
    leaf=c["private"]/"s6-screen.cer"
    with leaf.open("xb") as stream:stream.write(der)
    sp.run(["certutil","-A","-d","sql:/root/.pki/nssdb","-t","P,,","-n","s6-screen","-i",leaf],check=True,capture_output=True)
    web=Path("/root/trial-web")
    need(web.is_dir() and web.resolve()==web and (web/"index.html").is_file() and not any(x.is_symlink() for x in web.rglob("*")),"built portal")
    run(c,"pc5","test ! -e /root/continuous-screen/web")
    sp.run(["docker","cp",str(web),ident+":"+str(HOME/"web")],check=True,capture_output=True)
    a=c["s0_inputs"]["admin"]
    f=c["middle"]
    decision=c["private"]/"s6-decision"
    with decision.open("x") as stream:stream.write("Disposable rehearsal, simulated approval for single operator mode.\n")
    fp=(c["private"]/"product-key/product.spki-sha256").read_text().strip()
    need(re.fullmatch(HEX,fp) and (c["trust"]/"issuance/product.spki-sha256").read_text().strip()==fp,"receipt public key")
    f.update(screen=HOME,auth_out=c["private"]/"s6-auth",idp_id=c["login_id"],admin=a["ADMIN"],
        idp_fields=dict({k:a[k] for k in ("REALM","REALM_ID","OWNER_ID","IDP_ID")},PRIVATE=c["approval_home"],ORIGIN=ORIGIN),
        decision=decision,reason="Synthetic owner decision for disposable rehearsal",kill_reason="maintenance",
        receipt_spki=fp,legacy_ids=c["old_node_ids"],repos={pc:v["repo"] for pc,v in c["prepared"].items()})
    f.setdefault("dirs",{}).update(pc3=c["private"],pc5=HOME)
    c.update(screen_container=ident,screen_class=LinuxScreen,login=c["realm"].login)
    c["surrogates"].append("199c Linux nginx and SSH on PC5, PC3 browser through a loopback TLS bridge, simulated owner approval")

@contextmanager
def browser(c,m):
    hosted()
    from playwright.sync_api import sync_playwright
    bind(c,m)
    with sync_playwright() as pw:
        b=pw.chromium.launch(headless=True,args=["--no-proxy-server"])
        try:
            c["browser"]=b
            yield c
        finally:b.close()
