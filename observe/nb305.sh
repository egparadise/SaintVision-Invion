( start || exit
set +x
STEP='<check, create, remove 중 하나>'
[[ $STEP = check || $STEP = create || $STEP = remove ]] || { echo '중단: STEP을 고칩니다' >&2; exit 2; }
[[ $(id -u) = 0 ]] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
filled "${REPO-}" "${PYTHON_BIN-}" "${IDP_ID-}" "${REALM-}" || { echo '중단: NB-200b를 마친 같은 창에서 붙입니다' >&2; exit 2; }
[[ ${#S0_LOGIN_HOST} -le 253 && ${S0_LOGIN_HOST-} =~ ^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$ && ${S0_LOGIN_ID-} == "$IDP_ID" && ${S0_LOGIN_PORT-} == 8443 ]] || { echo 'STOP LOGIN HOST OR ID' >&2; exit 2; }
export IDP_ID REALM S0_LOGIN_HOST REPO
work() { PATH=/usr/bin:/bin "$PYTHON_BIN" -I -B - "$1" <<'PY'
import json, os, re, signal, stat, subprocess, sys
from pathlib import Path
CID, HOST, REALM, REPO = (os.environ[k] for k in ("IDP_ID", "S0_LOGIN_HOST", "REALM", "REPO"))
NAME = ROLE = "inv-node-observer"; API, SCOPE = "sv-api", "inv.api"
IMAGE = "quay.io/keycloak/keycloak@sha256:d6fa62cdbf02f731d58ecc23d26dc90d3696a7bd839d6452189ad19b454bb165"  # 26.8.4
D = Path("/root/sv-observer-client"); F, N = D / "secret", D / ".secret.new"
ENV = {"PATH": "/usr/bin:/bin", "HOME": "/nonexistent", "LC_ALL": "C.UTF-8", "DOCKER_HOST": "unix:///var/run/docker.sock"}
ID, MARK = "[0-9A-Za-z-]{1,64}", "SaintVision S16 node observer NB-305"
# 제품의 deploy/intranet/idp-realm.sh가 이 클라이언트에 주는 값 그대로다. 사람은 이것으로 로그인할 수 없다
def mapper(name, kind, **config): return {"name": name, "protocol": "openid-connect", "protocolMapper": kind, "config": config}
WANT = {"clientId": NAME, "description": MARK, "enabled": True, "publicClient": False, "bearerOnly": False, "clientAuthenticatorType": "client-secret",
        "standardFlowEnabled": False, "directAccessGrantsEnabled": False, "implicitFlowEnabled": False, "serviceAccountsEnabled": True,
        "redirectUris": [], "webOrigins": [], "fullScopeAllowed": True, "defaultClientScopes": ["acr", "basic", SCOPE, "service_account"], "optionalClientScopes": [],
        "attributes": {"access.token.header.type.rfc9068": "true", "access.token.lifespan": "300", "client_credentials.use_refresh_token": "false", "use.refresh.tokens": "false"},
        "protocolMappers": [
            mapper(API + "-audience", "oidc-audience-mapper", **{"included.client.audience": API, "access.token.claim": "true", "id.token.claim": "false", "userinfo.token.claim": "false"}),
            mapper("client-id", "oidc-hardcoded-claim-mapper", **{"claim.name": "client_id", "claim.value": NAME, "jsonType.label": "String", "access.token.claim": "true", "id.token.claim": "false", "userinfo.token.claim": "false"}),
            mapper("service-role", "oidc-usermodel-client-role-mapper", **{"usermodel.clientRoleMapping.clientId": NAME, "claim.name": "inv_service_roles", "jsonType.label": "String", "multivalued": "true", "access.token.claim": "true", "id.token.claim": "false", "userinfo.token.claim": "false"})]}
def need(ok, why):
    if not ok: raise SystemExit("중단: " + why)
def docker(args, limit, body=None):
    feed = dict(stdin=subprocess.DEVNULL) if body is None else dict(input=body)
    try: return subprocess.run(["/usr/bin/docker", *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=ENV, timeout=limit, **feed)
    except (OSError, subprocess.TimeoutExpired): raise SystemExit("중단: 로그인 서버가 제때 답하지 않았습니다. STEP=check로 상태부터 봅니다") from None
def same():
    image = docker(["image", "inspect", "--format", "{{.Id}}", IMAGE], 10)
    box = docker(["inspect", "--type", "container", "--format", "{{.Id}} {{.State.Running}} {{.Image}}", CID], 10)
    need(not image.returncode and not box.returncode and image.stdout.startswith(b"sha256:") and box.stdout == CID.encode() + b" true " + image.stdout, "승인한 로그인 서버 컨테이너나 이미지가 아닙니다")
def ask(*args, body=None):
    """One fixed kcadm request. The answer stays in this process."""
    same()
    return docker(["exec", *(["-i"] if body is not None else []), CID, "/opt/keycloak/bin/kcadm.sh", *args, "-r", REALM, "--server", "https://" + HOST + ":8443", "--realm", "master"], 30, None if body is None else json.dumps(body).encode())
def read(*args):
    r = ask("get", *args)
    need(r.returncode == 0, "로그인 서버에서 읽지 못했습니다. NB-200t의 관리자 로그인이 살아 있는지 봅니다: " + args[0].split("/")[-1])
    try: return json.loads(r.stdout)
    except ValueError: raise SystemExit("중단: 로그인 서버의 답이 이상합니다: " + args[0].split("/")[-1]) from None
def write(what, *args, **k):
    need(ask(*args, **k).returncode == 0, what + "의 결과를 알 수 없습니다. STEP=check로 상태부터 봅니다")
def find():
    rows = read("clients", "-q", "clientId=" + NAME); need(type(rows) is list and len(rows) <= 1, "같은 이름의 클라이언트가 둘 이상입니다")
    if not rows: return None
    row = rows[0]; need(row.get("clientId") == NAME and re.fullmatch(ID, row.get("id", "")), "로그인 서버의 답이 이상합니다: clients"); return row
def differs(row):
    """Names of the settings that are not what this block makes. Values are never shown."""
    out = []
    for key, want in WANT.items():
        have = row.get(key)
        if key == "protocolMappers":
            # consentRequired and the mapper's own number are the server's
            have = sorted(({k: m.get(k) for k in ("name", "protocol", "protocolMapper", "config")} for m in have or []), key=lambda m: str(m["name"])); want = sorted(want, key=lambda m: m["name"])
        elif key == "attributes": have = {k: v for k, v in (have or {}).items() if k in want or not k.startswith("client.secret.creation") and k != "realm_client"}
        elif type(want) is list: have = sorted(have or [])
        if have != want: out.append(key)
    if row.get("authorizationServicesEnabled") or row.get("authenticationFlowBindingOverrides"): out.append("extra")
    return out
def roles(cid):
    own = read("clients/" + cid + "/roles"); need(all(type(r) is dict for r in own), "로그인 서버의 답이 이상합니다: roles")
    who = read("clients/" + cid + "/service-account-user"); need(re.fullmatch(ID, who.get("id", "")), "서비스 계정이 없습니다")
    have = read("users/" + who["id"] + "/role-mappings"); need(type(have) is dict, "로그인 서버의 답이 이상합니다: role-mappings")
    return [r["name"] for r in own], who["id"], sorted(r["name"] for r in have.get("realmMappings") or []), {k: sorted(r["name"] for r in v["mappings"]) for k, v in (have.get("clientMappings") or {}).items()}
def product(row, state):
    """The product's own judgement of this client."""
    sys.path.insert(0, REPO + "/tools"); import check_idp_realm_config as c
    seen = dict(row, serviceAccountClientRoles=state[3].get(NAME, []), serviceAccountRealmRoles=state[2])
    return c.observer_drift({"clients": {NAME: seen}}, realm=REALM, api_client=API, scope=SCOPE, observer_client=NAME, role=ROLE)
def look():
    """0: nothing. 1: ours but unfinished. 2: complete."""
    row = find()
    if row is None: return 0, None
    bad = differs(row); need(not bad, "같은 이름의 다른 클라이언트가 이미 있습니다. 바꾸지 않았습니다. 다른 항목: " + " ".join(bad))
    state = roles(row["id"])
    need(set(state[0]) <= {ROLE} and set(state[2]) <= {"default-roles-" + REALM} and state[3] in ({}, {NAME: [ROLE]}), "이 클라이언트에 이 블록이 주지 않은 역할이 있습니다. 바꾸지 않았습니다")
    if state[3] != {NAME: [ROLE]}: return 1, row
    bad = product(row, state); need(not bad, "제품의 검사가 거절했습니다: " + "; ".join(bad)); return 2, row
def shelf():
    """The secret's folder: absent, or exactly as this block makes it."""
    if not os.path.lexists(D): return False
    s = D.lstat(); need((s.st_mode, s.st_uid) == (0o40700, 0), "폴더가 이 블록이 만든 모양이 아닙니다: " + str(D))
    for p in D.iterdir():
        s = p.lstat(); need(p in (F, N) and (s.st_mode, s.st_uid, s.st_nlink) == (0o100600, 0, 1), "이 블록이 만들지 않은 것이 있습니다: " + str(p))
    return F.exists()
def secret(row):
    got = read("clients/" + row["id"] + "/client-secret").get("value"); need(type(got) is str and re.fullmatch(r"[\x21-\x7e]{16,300}", got), "비밀값의 모양이 이상합니다"); return got
def keep(row):
    got = secret(row)
    if shelf(): need(F.read_text("ascii") == got, "보관한 비밀값이 로그인 서버의 것과 다릅니다. 바꾸지 않았습니다. 알려 주세요"); return
    D.mkdir(0o700, exist_ok=True); N.unlink(missing_ok=True)
    with open(os.open(N, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "w", encoding="ascii") as f: f.write(got); f.flush(); os.fsync(f.fileno())
    os.rename(N, F); d = os.open(D, os.O_RDONLY); os.fsync(d); os.close(d)
for n in (signal.SIGHUP, signal.SIGTERM): signal.signal(n, lambda *_: sys.exit(1))
os.umask(0o077)
s = Path("/root").lstat(); need(stat.S_ISDIR(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022, "/root를 다른 계정이 바꿀 수 있습니다")
need(re.fullmatch("[0-9a-f]{64}", CID) and re.fullmatch("[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", REALM) and REALM != "master", "번호나 영역 이름을 고칩니다")
shelf(); step, row = look()
if sys.argv[1] == "check":
    if step == 2: need(shelf() and F.read_text("ascii") == secret(row), "클라이언트는 있지만 보관한 비밀값이 없거나 다릅니다. STEP=create를 다시 합니다")
    else: need(not shelf(), "클라이언트가 없거나 덜 됐는데 비밀값 파일이 있습니다. STEP=remove로 정리합니다")
    print("OBSERVER_CLIENT", ("ABSENT", "UNFINISHED", "READY")[step])
elif sys.argv[1] == "create":
    need(step == 2 or not shelf(), "클라이언트가 없거나 덜 됐는데 비밀값 파일이 있습니다. STEP=remove로 정리한 뒤 다시 합니다")
    if step == 0:
        scope = [r for r in read("client-scopes") if r.get("name") == SCOPE]
        need(len(scope) == 1 and scope[0].get("protocol") == "openid-connect" and (scope[0].get("attributes") or {}).get("include.in.token.scope") == "true", "제품의 inv.api 범위가 없거나 다릅니다. 아무것도 만들지 않았습니다")
        write("만들기", "create", "clients", "-f", "-", body=WANT); step, row = look()
    if step == 1:
        own, who, _, _ = roles(row["id"])
        if not own: write("역할 만들기", "create", "clients/" + row["id"] + "/roles", "-f", "-", body={"name": ROLE})
        write("역할 주기", "add-roles", "--uid", who, "--cclientid", NAME, "--rolename", ROLE); step, row = look()
    need(step == 2, "끝까지 만들어지지 않았습니다. STEP=check로 봅니다"); keep(row)
    print("OBSERVER_CLIENT READY"); print("SECRET_FILE", F, "(root만 읽음. 화면에 내지 않음)")
else:
    if row: write("지우기", "delete", "clients/" + row["id"]); need(find() is None, "지운 것을 확인하지 못했습니다")
    for p in (F, N): p.unlink(missing_ok=True)
    if D.exists(): D.rmdir()
    print("OBSERVER_CLIENT REMOVED")
PY
}
if [ "$STEP" = remove ]; then sure '노드 조회 계정과 그 비밀값 지우기' inv-node-observer '관측을 그만두거나 다시 만듭니다. 관측 중이면 관측이 실패합니다' work remove
else work "$STEP"; fi
)
