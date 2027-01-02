"""NB-305 against the real login server of the product's pinned image and the product's own realm setup. Disposable machine, root."""
import json, os, secrets, ssl, subprocess, sys, time, urllib.error, urllib.parse, urllib.request
from pathlib import Path
from window import Checks, Window, HERE
REPO, PY = "/opt/saintvision/repo", "/opt/saintvision/venv/bin/python"
HOST, REALM, NAME = "login.trial.test", "saintvision", "inv-node-observer"
IMAGE = "quay.io/keycloak/keycloak@sha256:d6fa62cdbf02f731d58ecc23d26dc90d3696a7bd839d6452189ad19b454bb165"
SHELF = Path("/root/sv-observer-client"); SECRET = SHELF / "secret"
check = Checks(); W = Path("/root/login-trial"); W.mkdir(mode=0o700)


def sh(*a, ok=True, **k):
    r = subprocess.run([str(x) for x in a], capture_output=True, text=True, **({"stdin": subprocess.DEVNULL} if "input" not in k else {}), **k)
    if ok and r.returncode: raise SystemExit(f"FAILED {a[:3]} {r.stdout[-800:]} {r.stderr[-800:]}")
    return r


assert IMAGE in Path(REPO, "deploy/intranet/idp-up.sh").read_text()
os.chdir(W); W.chmod(0o711)
sh("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=trial", "-addext", "subjectAltName=DNS:" + HOST, "-keyout", "key.pem", "-out", "ca.pem")
sh("keytool", "-importcert", "-noprompt", "-storetype", "JKS", "-keystore", "public.jks", "-storepass", "public-only", "-alias", "t", "-file", "ca.pem")
word = secrets.token_hex(20); Path("kc.env").write_text(f"KC_BOOTSTRAP_ADMIN_USERNAME=trial-admin\nKC_BOOTSTRAP_ADMIN_PASSWORD={word}\n")
for f, m in ("key.pem", 0o400), ("kc.env", 0o400), ("ca.pem", 0o444), ("public.jks", 0o444): os.chmod(f, m); os.chown(f, 1000, 0)
with open("/etc/hosts", "a") as f: f.write(f"127.0.0.1 {HOST}\n")
CID = sh("docker", "run", "-d", "--name", "sv-idp", "--add-host", HOST + ":127.0.0.1", "-p", "127.0.0.1:443:8443", "-v", f"{W}/public.jks:/run/public.jks:ro", "-v", f"{W}/ca.pem:/run/c.pem:ro", "-v", f"{W}/key.pem:/run/k.pem:ro",
         "-v", f"{W}/kc.env:/run/secrets/keycloak.env:ro", "-e", "KC_DB=dev-file", "--entrypoint", "/bin/bash", IMAGE, "-ec",
         f"set -a; . /run/secrets/keycloak.env; set +a; exec /opt/keycloak/bin/kc.sh start --hostname=https://{HOST} --http-enabled=false --https-certificate-file=/run/c.pem --https-certificate-key-file=/run/k.pem").stdout.strip()
TLS = ssl.create_default_context(cafile="ca.pem"); BASE = f"https://{HOST}/realms/{REALM}"


def web(url, form=None):
    try:
        with urllib.request.urlopen(url, None if form is None else urllib.parse.urlencode(form).encode(), timeout=10, context=TLS) as r: return r.status, json.load(r)
    except urllib.error.HTTPError as e: return e.code, json.loads(e.read() or b"{}")


for _ in range(150):
    try:
        if web(f"https://{HOST}/realms/master/.well-known/openid-configuration")[0] == 200: break
    except OSError: pass
    time.sleep(1)
else: raise SystemExit("login server not ready " + sh("docker", "logs", "--tail", "20", CID).stdout)
Path("users").write_text("".join(f"SV_USER{n}=trial{n}.user\nSV_USER{n}_PASSWORD={secrets.token_hex(12)}\n" for n in (1, 2)))
realm = lambda: sh("bash", REPO + "/deploy/intranet/idp-realm.sh", env={**os.environ, "SV_IDP_CONTAINER": "sv-idp", "SV_IDP_USERS_ENV": f"{W}/users", "S0_LOGIN_HOST": HOST, "PYTHONDONTWRITEBYTECODE": "1"})
realm(); print("REALM READY", flush=True)
AT = ("-r", REALM, "--server", f"https://{HOST}:8443", "--realm", "master")
kc = lambda *a, ok=True, body=None: sh("docker", "exec", *(["-i"] if body else []), CID, "/opt/keycloak/bin/kcadm.sh", *a, *AT, ok=ok, **({"input": json.dumps(body)} if body else {})).stdout
rows = lambda: json.loads(kc("get", "clients", "-q", "clientId=" + NAME))
BLOCK = Path(HERE, "nb305.sh").read_text(); HOLE = "STEP='<check, create, remove 중 하나>'"
VALUES = dict(REPO=REPO, PYTHON_BIN=PY, IDP_ID=CID, REALM=REALM, S0_LOGIN_HOST=HOST, S0_LOGIN_ID=CID, S0_LOGIN_PORT="8443")
seen = []


def paste(step, sure=None, values=None, user=None, window=None):
    w = window or Window({**VALUES, **(values or {})}, user)
    got = w.paste(BLOCK, [(HOLE, f"STEP='{step}'")] if step else (), sure)
    if not window: w.close()
    seen.append(got[1]); return got


def no(name, got, why): check(name, got[0] != 0 and why in got[1], got)


def token(word): return web(BASE + "/protocol/openid-connect/token", dict(grant_type="client_credentials", client_id=NAME, client_secret=word))


no("값을 고치지 않음", paste(None), "STEP을 고칩니다")
no("다른 창", paste("check", values={"REALM": ""}), "같은 창에서")
no("다른 로그인 서버 번호", paste("check", values={"S0_LOGIN_ID": "0" * 64}), "STOP LOGIN HOST OR ID")
no("root가 아님", paste("check", user="1001"), "root 셸에서")
no("없는 영역", paste("check", values={"REALM": "nowhere"}), "읽지 못했습니다")
got = paste("check"); check("처음에는 없음", got[0] == 0 and "OBSERVER_CLIENT ABSENT" in got[1], got)
kc("create", "realms", "-s", "realm=bare", "-s", "enabled=true") if False else sh("docker", "exec", CID, "/opt/keycloak/bin/kcadm.sh", "create", "realms", "-s", "realm=bare", "-s", "enabled=true", *AT[2:])
no("제품의 범위가 없는 영역", paste("create", values={"REALM": "bare"}), "제품의 inv.api 범위가")
was = json.loads(kc("get", "clients")); started = time.monotonic()
got = paste("create"); check("만들기", got[0] == 0 and "OBSERVER_CLIENT READY" in got[1], got); print("create seconds", round(time.monotonic() - started))
if got[0]:
    for r in rows(): r.pop("secret", None); print(json.dumps(r, indent=1)); print(kc("get", f"clients/{r['id']}/default-client-scopes", "--fields", "name")); print(kc("get", "users/" + json.loads(kc("get", f"clients/{r['id']}/service-account-user"))["id"] + "/role-mappings"))
    check.done("nb305")
check("다른 클라이언트는 그대로", [c for c in json.loads(kc("get", "clients")) if c["clientId"] != NAME] == was)
s, d = SECRET.stat(), SHELF.stat(); word = SECRET.read_text(); check("비밀값 파일의 권한", (s.st_mode, s.st_uid, d.st_mode) == (0o100600, 0, 0o40700) and [p.name for p in SHELF.iterdir()] == ["secret"])
code, answer = token(word); check("제품이 쓰는 방식으로 토큰을 받음", code == 200 and "refresh_token" not in answer and answer["expires_in"] == 300, (code, list(answer)))
keys = [{k: v for k, v in key.items() if k in ("kty", "alg", "use", "kid", "n", "e")} for key in web(BASE + "/protocol/openid-connect/certs")[1]["keys"] if key["alg"] == "RS256"]
Path("jwks.json").write_text(json.dumps(dict(issuer=BASE, expiresAt=int(time.time()) + 3600, keys=keys))); Path("token").write_text(answer["access_token"])
probe = '''import sys; from inv.identity import AccessTokens
a = dict(tenant_id="11111111-1111-4111-8111-111111111111", issuer=sys.argv[1], audience="sv-api", client_ids=["sv-portal"], jwks_file="jwks.json")
t = open("token").read(); p = "prj_" + "0" * 25 + "1"
print("SERVICE", AccessTokens(**a, node_observer=dict(client_id="inv-node-observer", project_id=p)).verify_service(t) is not None)
for other in (AccessTokens(**a), AccessTokens(**a, node_observer=dict(client_id="other-observer", project_id=p))):
    for f in (other.verify_service, other.verify):
        try: print("LET IN", f(t) is not None)
        except Exception as e: print("REFUSED", type(e).__name__)
'''
r = sh(PY, "-B", "-c", probe, BASE, ok=False, env={**os.environ, "PYTHONPATH": REPO + "/services/control-plane/src:" + REPO + "/src"}); print(r.stdout, r.stderr[-600:])
check("제품의 API 검증을 통과", "SERVICE True" in r.stdout and "LET IN True" not in r.stdout, r.stdout)
req = urllib.request.Request(f"https://{HOST}/admin/realms/{REALM}/users", headers={"Authorization": "Bearer " + answer["access_token"]})
try: urllib.request.urlopen(req, timeout=10, context=TLS); check("로그인 서버의 관리 권한은 없음", False)
except urllib.error.HTTPError as e: check("로그인 서버의 관리 권한은 없음", e.code in (401, 403), e.code)
got = paste("check"); check("확인", got[0] == 0 and "OBSERVER_CLIENT READY" in got[1], got)
before = (SECRET.stat().st_ino, rows()); got = paste("create"); check("다시 붙여도 그대로", got[0] == 0 and (SECRET.stat().st_ino, rows()) == before, got)
SECRET.unlink(); no("비밀값 파일이 없음", paste("check"), "보관한 비밀값이 없거나"); got = paste("create"); check("비밀값 파일만 다시 둠", got[0] == 0 and SECRET.read_text() == word and rows() == before[1], got)
SECRET.write_text("x" * 32); no("다른 비밀값은 덮지 않음", paste("create"), "로그인 서버의 것과 다릅니다"); check("그 파일이 그대로", SECRET.read_text() == "x" * 32); SECRET.write_text(word)
(SHELF / "other").write_text(""); no("모르는 파일이 있음", paste("remove", f"{NAME} #"), "만들지 않은 것이"); (SHELF / "other").unlink()
row = rows()[0]; cid = row["id"]; who = json.loads(kc("get", f"clients/{cid}/service-account-user"))["id"]
kc("update", f"clients/{cid}", "-s", "directAccessGrantsEnabled=true")
for step in "check", "create": no("바뀐 클라이언트는 손대지 않음 " + step, paste(step), "directAccessGrantsEnabled")
no("바뀐 클라이언트는 지우지도 않음", paste("remove", f"{NAME} #"), "directAccessGrantsEnabled"); check("그대로 남음", rows()[0]["directAccessGrantsEnabled"] is True)
kc("update", f"clients/{cid}", "-s", "directAccessGrantsEnabled=false")
kc("add-roles", "--uid", who, "--cclientid", "realm-management", "--rolename", "view-users"); no("더 큰 권한", paste("create"), "주지 않은 역할"); kc("remove-roles", "--uid", who, "--cclientid", "realm-management", "--rolename", "view-users")
kc("remove-roles", "--uid", who, "--cclientid", NAME, "--rolename", NAME); SECRET.rename(W / "kept"); SHELF.rmdir()
got = paste("check"); check("만들다 만 것을 알아봄", got[0] == 0 and "UNFINISHED" in got[1], got); got = paste("create"); check("이어서 마침", got[0] == 0 and SECRET.read_text() == word, got)
no("지우기의 답이 다름", paste("remove", "other #"), "실행하지 않았습니다"); check("그대로 있음", len(rows()) == 1 and SECRET.exists())
realm(); got = paste("check"); check("제품의 영역 설정을 다시 돌려도 그대로", got[0] == 0 and "READY" in got[1], got)
sh("docker", "stop", "-t", "60", CID); no("멈춘 로그인 서버", paste("check"), "승인한 로그인 서버"); sh("docker", "start", CID)
for _ in range(120):
    try:
        if token(word)[0] == 200: break
    except OSError: pass
    time.sleep(1)
got = paste("check"); check("다시 켠 뒤에도 그대로", got[0] == 0 and "READY" in got[1], got)
got = paste("remove", f"{NAME} #"); check("지우기", got[0] == 0 and "OBSERVER_CLIENT REMOVED" in got[1] and not rows() and not SHELF.exists(), got)
check("지운 비밀값으로는 토큰을 못 받음", token(word)[0] == 401); got = paste("remove", f"{NAME} #"); check("다시 지워도 안전", got[0] == 0, got)
check("서비스 계정도 남지 않음", "service-account-" + NAME not in kc("get", "users")); check("다른 클라이언트는 끝까지 그대로", json.loads(kc("get", "clients")) == was)
w = Window(VALUES); got = paste("create", window=w); fresh = SECRET.read_text(); got2 = paste("check", window=w); check("지운 뒤 새로 만들고 같은 창에서 확인", got[0] == got2[0] == 0 and fresh != word, got); w.close()
sh("docker", "exec", CID, "rm", "-f", "/opt/keycloak/.keycloak/kcadm.config"); no("관리자 로그아웃 뒤", paste("check"), "관리자 로그인이 살아")
check("비밀값과 토큰이 화면에 없음", not any(x in t for t in seen for x in (word, fresh, answer["access_token"])))
check.done("nb305")
