from pathlib import Path
import ssl, threading, signal, json, hashlib, httpx, jwt, sys, os, time
from http.server import BaseHTTPRequestHandler, HTTPServer
from harness import Shell
D=Path.cwd()
repo,sha=sys.argv[1:]
blocks=json.loads(Path('blocks.json').read_text())
h=lambda p:hashlib.sha256(Path(p).read_bytes()).hexdigest()
def executable(name,body):
    path=D/name
    path.write_text(body)
    path.chmod(0o700)
executable("browser",Path("browser.py").read_text())
executable("admin",'''#!/usr/bin/env python3
import sys,json,pathlib
p=pathlib.Path(__file__).parent/"client"
row=json.loads(p.read_text())
if sys.argv[1]=="get":print(json.dumps([row]))
else:
    assert sys.argv[1:5]==["update","clients/demo","-f","-"]
    row.update(json.load(sys.stdin))
    p.write_text(json.dumps(row))
''')
executable("entry",'''#!/bin/bash
set -eu
if [[ $1 == -B && $2 == */register.py ]];then
  echo "$BASHPID" > "$AC/registration.pid"
  echo 'synthetic-registration-start' >&2
  read -r v
  [[ $v == yes ]] || exit 2
  touch "$AC/registration-complete"
  echo '{"synthetic":true}'
  exit
fi
exec python "$@"
''')
executable("docker",'''#!/bin/bash
set -e
case "$1" in
inspect)
    case "$3" in
        *revision*) echo "$APPROVED_SHA";;
        *project*) echo test;;
        *) echo fake-image;;
    esac;;
compose) echo "$*" >> "$AC/compose";;
exec) exit 0;;
*) exit 1;;
esac
''')
def state(uris):
    Path("client").write_text(json.dumps(dict(id="demo",clientId="sv-portal",standardFlowEnabled=True,publicClient=True,redirectUris=uris)))
state(["https://example.invalid/login"])
Path("env").write_text("INV_UPLOAD_TLS=1\nINV_LOCAL_MODELS=1\nINV_RELEASE_COMPOSE_PROJECT=test\nAC12_INSTALL_DSN=fixture\nINV_RELEASE_INSPECTION_DSN=fixture\n")
Path("plan").write_text("{}")
Path("pins.json").write_text(json.dumps(dict(source=sha,files={})))
Path("bundle").write_text(json.dumps(dict(releaseId="rel_"+"A"*26,review=dict(source=sha,manifestSha256="1"*64))))
issuer="https://127.0.0.1:37443/realms/ac12b"
Path("site.json").write_text(json.dumps(dict(issuer=issuer,api="https://127.0.0.1:37444",tenant="synthetic")))
Path("site-ca.pem").write_bytes(Path("lab.crt").read_bytes())
people=json.loads(Path("synthetic.json").read_text())
seen=set()
keys=httpx.get(issuer+"/protocol/openid-connect/certs",verify=ssl.create_default_context(cafile="lab.crt")).json()["keys"]
class Api(BaseHTTPRequestHandler):
    def log_message(self,*a):pass
    def do_GET(self):
        token=self.headers["Authorization"].split()[1]
        key=next(x for x in keys if x['kid']==jwt.get_unverified_header(token)['kid'])
        claims=jwt.decode(token,jwt.PyJWK.from_dict(key).key,algorithms=["RS256"],issuer=issuer,audience="sv-api")
        assert set(claims['amr'])=={'otp','pwd'}
        seen.add(claims["sub"])
        self.send_response(503)
        self.end_headers()
        self.wfile.write(b'{"code":"SYS-0003","detail":"Release acceptance prerequisites are unavailable."}')
api=HTTPServer(("127.0.0.1",37444),Api)
ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
ctx.load_cert_chain("lab.crt","lab.key")
api.socket=ctx.wrap_socket(api.socket,server_side=True)
threading.Thread(target=api.serve_forever,daemon=True).start()
def fill(i):
    b=blocks[str(i)]
    for k,v in {"승인한 현장 도구 폴더":D,"후보 11 확정 뒤 승인받은 pins.json SHA-256":h("pins.json"),
          "승인한 영역 이름":"synthetic","공식 kcadm.sh 절대 경로":D/"admin","plan.json 절대 경로":D/"plan",
          "설치·검사 전용 환경 파일 절대 경로":D/"env","배포 때 쓴 current.env 절대 경로":D/"env",
          "NB-73의 bundle.json 절대 경로":D/"bundle","NB-73에서 따로 전달받은 해시 64자":h("bundle")}.items():
        b=b.replace("<"+k+">",str(v))
    return b
s=Shell()
def expect(label,b,ok=True,answer=None,phrase=None):
    rc,out=s.paste(b,answer,limit=65)
    if rc is None or (rc==0)!=ok or (phrase and phrase not in out):
        print("FAILED",label,rc,flush=True)
        if 'login' in label:print("browser stages",Path("stages").read_text() if Path("stages").exists() else "not started")
        if 'login' not in label:print(out[-390:],flush=True)
        raise RuntimeError(label)
    print("PASS",label,flush=True)
expect("Korean T0",blocks["T0"])
expect("synthetic terminal",f"export HOME='{Path.home()}' REPO='{repo}' PYTHON_BIN='{D}/entry' PRIVATE='{D}' APPROVED_SHA={sha} BROWSER='{D}/browser %s &' PATH='{D}':\"$PATH\"; ready REPO PYTHON_BIN APPROVED_SHA PRIVATE")
expect("70",fill(70))
expect("71",fill(71))
expect("blank",fill(71).replace("REALM='synthetic'","REALM=''"),False)
expect("unfilled",blocks["71"],False)
expect("wrong answer",fill(72),False,"different")
expect("unchanged",fill(71))
expect("temporary registration simulator",fill(72),True,"sv-portal")
expect("leftover callback",fill(71),False)
expect("wrong registration answer",fill(73),False,"wrong")
rc,out=s.paste(fill(73),[sha,"interrupt"],limit=20)
print("interrupted result",rc,"pending",len(list(D.glob("out.*/bundle.json.pending"))),"published",len(list(D.glob("out.*/bundle.json"))))
interrupt_rc=s.actual_rc
print("shell status",interrupt_rc,"exit trap", [x for x in out.splitlines() if "종료 코드" in x and len(x)<65],flush=True)
pid=int(Path("registration.pid").read_text())
assert not Path(f"/proc/{pid}").exists() and not Path("registration-complete").exists()
print("PASS registration process exited before completion",flush=True)
assert rc is not None and not list(D.glob("out.*/bundle.json")) and len(list(D.glob("out.*/bundle.json.pending*")))==1
expect("outer shell returned", "echo shell-returned",phrase="shell-returned")
assert interrupt_rc==130 and rc==130
print("PASS interrupted registration simulator")
expect("still present after interruption",fill(71),False)
expect("Korean saved path and digest",fill(73),True,[sha,"success"],"저장: ")
assert len(list(D.glob("out.*/bundle.json")))==1
for i in [74,79]:
    expect("simulated compose "+str(i),fill(i),True,"saintvision-control-plane")
for line in Path("compose").read_text().splitlines():
    assert line.index("local-models.compose.yml")<line.index("pc3-upload-client.compose.yml")
for i in range(75,79):
    expect("wrong reply "+str(i),fill(i),False,"different")
for i in range(2):
    Path("which").write_text(str(i))
    expect("synthetic login "+str(i)+" and simulated closed API",fill("81a"),phrase="차단 확인")
assert seen=={u["id"] for u in people[:2]}
expect("remove",fill("81b"),True,"sv-portal")
expect("verify removed",fill(71))
state(["http://localhost:3005/*"])
expect("wildcard refused",fill(71),False)
expect("unfilled evidence",fill(80),False)
expect("unfilled sequence",fill("sequence"),False)
expect("unfilled status",fill("status"),False)
api.shutdown()
print("Synthetic terminal only. No acceptance recorded.")
