"""NB-300 to NB-303 pasted into a real root terminal. Disposable GitHub machine only.
Real: product compose file, configuration tool, backend image, database server, object store. Stand-ins: the three servers only sleep, the
database has six small tables, and the lines marked STAND-IN do what NB-154, NB-197 and NB-155 do in the long trial."""
import base64, datetime, hashlib, json, os, re, secrets, shutil, subprocess as sp, sys, threading
from pathlib import Path
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization as ser
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import NameOID
import field_term as ft
assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted" and os.geteuid() == 0
REPO, TENANT, EPOCH = Path(os.environ["SV_REPO"]), "00000000-0000-4000-8000-000000000001", "00000000-0000-4000-8000-000000000002"
ETC, HOME, STATE, TRUST = Path("/etc/saintvision"), Path("/etc/saintvision/server-config"), Path("/etc/saintvision/founding-server"), Path("/etc/saintvision/node-transition-approval")
OUT, S4 = Path("/root/new-data"), Path("/root/s4-config"); WEB = ("control-plane", "worker", "observer")
SECRETS = [secrets.token_hex(32) for _ in range(3)]; os.umask(0o077); passed = []
def sh(*a, **k):
    done = sp.run([str(x) for x in a], capture_output=True, text=True, **k); text = done.stderr[-1500:]
    for v in SECRETS: text = text.replace(v, "***")
    if done.returncode: print("COMMAND", a[0], a[1], "exit", done.returncode, text, flush=True); raise SystemExit("TRIAL SETUP FAILED")
    return done.stdout.strip()
def put(p, raw, mode=0o600):
    p = Path(p); p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(raw if isinstance(raw, bytes) else raw.encode()); p.chmod(mode); return p
def cert(name, key, issuer=None, signer=None, ca=False):
    now = datetime.datetime.now(datetime.timezone.utc); n = lambda s: x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, s)])
    c = x509.CertificateBuilder().subject_name(n(name)).issuer_name(n(issuer or name)).public_key(key.public_key()).serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=5)).not_valid_after(now + datetime.timedelta(days=2)).add_extension(x509.BasicConstraints(ca, None), True)
    return c.sign(signer or key, None).public_bytes(ser.Encoding.PEM)
def pem(k): return k.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption())
def b64(n): return base64.urlsafe_b64encode(n.to_bytes((n.bit_length() + 7) // 8, "big")).rstrip(b"=").decode()
ca = Ed25519PrivateKey.generate(); CA = cert("trial ca", ca, ca=True)
def leaf(name): k = Ed25519PrivateKey.generate(); return cert(name, k, "trial ca", ca), pem(k)
def info(n): return json.loads(sh("docker", "inspect", "saintvision-" + n))[0]
def state(): return [info(n)["State"]["Running"] for n in WEB]
def tree(): return {str(p): (p.stat().st_mode, p.stat().st_ino, p.read_bytes() if p.is_file() else None) for p in sorted(HOME.rglob("*"))} if HOME.exists() else {}
def sql(q): return sh("docker", "exec", "-i", "saintvision-postgres", "psql", "-XAtq", "-U", "postgres", "-d", "saintvision", "-v", "ON_ERROR_STOP=1", input=q)

shell = None
def paste(n, **kw):
    answers, ask = kw.pop("answers", ()), kw.pop("ask", None); body = ft.text(str(n), **kw) if kw else ft.B[str(n)]
    code, out = shell.paste(body, answers, ask=ask)
    assert not any(s in out for s in SECRETS), f"NB-{n} showed a password"
    return code, out
def good(label, n, want, **kw):
    code, out = paste(n, **kw)
    if code != 0 or not re.search(want, out): print(out[-3000:]); raise SystemExit(f"FAILED {label} exit {code}")
    passed.append(label); print("OK", label, flush=True); return out
def bad(label, n, want, **kw):
    """A refusal stops with its reason, leaves every file as it was and no server changed."""
    before, on = tree(), state(); code, out = paste(n, **kw)
    if not code or want not in out: print(out[-3000:]); raise SystemExit(f"NOT REFUSED {label} exit {code}")
    assert tree() == before and state() == on, label + " changed something"
    passed.append(label); print("REFUSED", label, flush=True); return out
def value(out, key): return re.search(rf"(?m)^  {key}=(\S+)", out)[1]

# the folder and the services as S1 to S4 leave them
put(STATE / "control-cert.pem", (first := leaf("control"))[0]); put(STATE / "control-key.pem", first[1]); STATE.chmod(0o700); put(STATE / "ca.pem", CA)
for p in (ETC, Path("/var/lib/saintvision")): p.mkdir(exist_ok=True); p.chmod(0o755)
for n in ("working", "restore", "objects"): Path("/var/lib/saintvision/" + n).mkdir(exist_ok=True)
rsa_key = rsa.generate_private_key(65537, 2048); num = rsa_key.public_key().public_numbers()
jwks = lambda extra: json.dumps(dict(issuer="https://login.example", expiresAt=int(datetime.datetime.now().timestamp()) + 500000 + extra, keys=[dict(kid="k1", kty="RSA", alg="RS256", use="sig", n=b64(num.n), e=b64(num.e))]))
W = "/run/saintvision-worker/"; temp = leaf("temporary")
put(S4 / "api.json", json.dumps(dict(identity=dict(issuer="https://login.example", audience="sv-api", client_ids=["sv-portal"], tenant_id=TENANT, jwks_file="/run/saintvision/jwks.json"), business=True, allowedOrigins=["https://portal.example"])))
put(S4 / "worker.json", json.dumps(dict(tenantId=TENANT, outputRoot="/var/lib/saintvision/objects", tls=dict(ca_file=W + "server-ca.pem", certificate_file=W + "server-cert.pem", key_file=W + "server-key.pem"))))
for n, raw in {"jwks.json": jwks(0), "server-ca.pem": CA, "server-cert.pem": temp[0], "server-key.pem": temp[1]}.items(): put(S4 / n, raw)
put(OUT / "runtime.dsn", f"postgresql://sv_runtime:{SECRETS[1]}@postgres:5432/saintvision")
ENV = put(OUT / "server.env", "\n".join(["# made by NB-231", "INV_RELEASE_COMPOSE_PROJECT=second", "INV_CONFIG_VOLUME=s4-api", "INV_WORKER_CONFIG_VOLUME='s4-worker'", "INV_POSTGRES_VOLUME=t-db", "INV_MINIO_VOLUME=t-store",
    f"POSTGRES_PASSWORD={SECRETS[0]}", "MINIO_ROOT_USER=storage_test", f"MINIO_ROOT_PASSWORD={SECRETS[2]}", f"INV_RUNTIME_DSN=postgresql://sv_runtime:{SECRETS[1]}@postgres:5432/saintvision", f"INV_BUSINESS_DSN=postgresql://sv_business:{SECRETS[1]}@postgres:5432/saintvision",
    f"INV_RECOVERY_EPOCH={EPOCH}", "INV_MINIO_IMAGE=" + os.environ["SV_MINIO"], "INV_WEB_AUTH_CONFIG=/root/unused", "SAINTVISION_DEV_CERT_DIR=/root", "INV_NOTE='a b  c'", ""]))
over = put("/root/over.yml", "services:\n" + "".join(f"  {n}:\n    image: second-{n}\n    entrypoint: [\"sh\", \"-c\", \"exec sleep infinity\"]\n    healthcheck: {{test: [\"CMD\", \"true\"], interval: 1s}}\n" + ("" if n == "control-plane" else "    stop_signal: SIGKILL\n") for n in WEB))
IMAGE = json.loads(sh("docker", "inspect", "second-worker"))[0]["Id"]
for v in ("t-db", "t-store"): sh("docker", "volume", "create", v)
def product(folder, a, w): return sh(sys.executable, "-B", REPO / "tools/prepare_server_config.py", "--directory", folder, "--volume", a, "--worker-volume", w, "--image", IMAGE, "--observer-dsn-file", OUT / "runtime.dsn")
def up(env, *names):   # STAND-IN for NB-155
    sh("bash", "-c", 'set -a; . "$1"; shift; exec docker compose -p second -f "$1" -f /root/over.yml up -d --no-build --no-deps --wait "${@:2}"', "-", env, REPO / "docker-compose.prod.yml", *names)
product(S4, "s4-api", "s4-worker"); up(ENV, "postgres", "minio"); up(ENV, *WEB)
sql(f"""CREATE SCHEMA inv; CREATE TABLE inv.tenant_controls(tenant_id uuid, kill_switch bool); CREATE TABLE inv.resources(tenant_id uuid, resource_id text, node_id text);
CREATE TABLE inv.resource_leases(tenant_id uuid, resource_id text, released_at timestamptz); CREATE TABLE inv.node_channels(tenant_id uuid, node_id text, enabled bool);
CREATE TABLE inv.execution_deliveries(tenant_id uuid, node_id text, phase text); CREATE TABLE inv.execution_sessions(tenant_id uuid, node_id text, node_state text);
CREATE SCHEMA sv_transition; CREATE TABLE sv_transition.operations(operation text, scope text, phase text); CREATE TABLE sv_transition.fleet_foundings(operation text, scope text, kind text); CREATE TABLE sv_transition.transition_closures(operation text, archive bytea);
INSERT INTO sv_transition.operations VALUES('o','{TENANT}/{EPOCH}','complete'); INSERT INTO sv_transition.fleet_foundings VALUES('o','{TENANT}/{EPOCH}','begin'); INSERT INTO sv_transition.transition_closures VALUES('o','{{"channelVersion":1}}');
CREATE TABLE inv.project_nodes(tenant_id uuid, enabled bool); CREATE TABLE inv.runs(tenant_id uuid, state text);
INSERT INTO inv.tenant_controls VALUES('{TENANT}', true); INSERT INTO inv.node_channels SELECT '{TENANT}', 'n'||i, true FROM generate_series(1,5) i; INSERT INTO inv.resources VALUES('{TENANT}','r1','n1'),('{TENANT}','r5','n5');""")
put("/usr/local/bin/docker", """#!/bin/bash
# Passes everything on. One prepared failure is played once.
M="$(cat /root/docker-fails 2>/dev/null)"; R=/usr/bin/docker
case "$M:$1" in
  refuse:stop) rm /root/docker-fails; exit 1;;
  late:stop) rm /root/docker-fails; $R "$@"; exit 1;;
  gone:stop) rm /root/docker-fails; $R rm -f "${@: -1}"; exit 1;;
  blind:inspect) rm /root/docker-fails; exit 1;;
  late-lie:stop) echo lie > /root/docker-fails; $R "$@"; exit 1;;
  lie:inspect|lie-once:inspect) if [[ ${@: -1} =~ ^[0-9a-f]{64}$ ]]; then [ "$M" = lie ] || rm /root/docker-fails; $R "$@"; exit 1; fi;;   # the usual line and still a failure
esac
exec $R "$@"
""", 0o755)
def fails(how): put("/root/docker-fails", how)
shell = ft.Shell("bash", "--norc", "--noprofile", "-i")
code, out = shell.paste(ft.text("T1", REPO=REPO, PYTHON_BIN=sys.executable, APPROVED_SHA="0" * 40, PRIVATE="/root/private")); assert code == 0, out[-1500:]

S13 = dict(STEP="make", ENV_FILE=ENV, SOURCE=S4)
bad("301 before 300", 301, "NB-300부터")
bad("300 wrong word", 300, "STEP은 make나 again", STEP="new", ENV_FILE=ENV, SOURCE=S4)
other = put("/root/other.env", ENV.read_text().replace("s4-api", "x-api")); bad("300 other environment", 300, "실제로 쓰는 볼륨과 다릅니다", STEP="make", ENV_FILE=other, SOURCE=S4)
ENV.chmod(0o640); bad("300 readable environment", 300, "root만 읽는", **S13); ENV.chmod(0o600)
os.symlink(ENV, "/root/link.env"); bad("300 linked environment", 300, "root만 읽는", STEP="make", ENV_FILE="/root/link.env", SOURCE=S4)
wrong = Path(shutil.copytree(S4, "/root/wrong")); put(wrong / "worker.json", "{}"); bad("300 other folder", 300, "설정 폴더가 지금 서버의 설정과 다릅니다", STEP="make", ENV_FILE=ENV, SOURCE=wrong)
put(S4 / "jwks.json", jwks(900))   # the running server refreshes its key file; the copy takes the newest from the volume
out = good("300 make", 300, "CONFIG_COPY_READY founded-1", **S13)
assert value(out, "USE") == "first" and value(out, "STATE") == str(STATE) and value(out, "DSN_FILE") == str(OUT / "runtime.dsn") and value(out, "IMAGE") == IMAGE and value(out, "API_VOLUME") == "sv-api-founded-1"
one = HOME / "founded-1"; assert {p.name for p in (one / "config").iterdir()} == {p.name for p in S4.iterdir()}
assert (one / "config/jwks.json").read_text() != (S4 / "jwks.json").read_text() and all((one / "config" / n).read_bytes() == (S4 / n).read_bytes() for n in ("api.json", "worker.json", "server-key.pem"))
before = tree(); good("300 again pasted, same copy", 300, "그대로 씁니다[\\s\\S]*CONFIG_COPY_READY founded-1", **S13); assert tree() == before
bad("301 before NB-154", 301, "볼륨 셋을 다 만들지")
PAPER = put("/root/private/bindings.json", json.dumps(dict(tenant=TENANT, epoch=EPOCH, bindings={f"node{i}": dict(nodeId=f"n{i}", resourceId=f"r{i}") for i in range(1, 6)}))); SEE = dict(DIR="auto", BINDINGS=PAPER); digest = lambda p: hashlib.sha256(Path(p).read_bytes()).hexdigest()
POINT = TRUST / "workspace-profiles" / TENANT / EPOCH / "source.path"; FOUR = TRUST / "remaining-four/workspace-profiles" / TENANT / EPOCH / "source.path"
bad("304 before NB-154", 304, "새 볼륨 셋이 다", **SEE)
def vol(name, script): sh("docker", "run", "--rm", "--user", "0", "-v", name + ":/c", "--entrypoint", "sh", "second-worker", "-c", script)
def rebuild(folder, pair): sh("docker", "volume", "rm", *pair, pair[1] + "-observer"); product(folder, *pair)
def space(folder, pair, count, old=()):   # STAND-IN for the places NB-154 fills in. The three volumes are made by the product's own command. old: places that keep the temporary certificate
    was = {p.name: p.read_bytes() for p in folder.iterdir()}; at, data = "/run/saintvision/workspace-", "/var/lib/saintvision/"
    shared = dict(policyVersion="p1", signingKeyFile=at + "signer.pem", tls=dict(ca_file=at + "ca.pem", certificate_file=at + "cert.pem", key_file=at + "key.pem")); nodes = [dict(shared, nodeId=f"n{i}", resourceId=f"r{i}") for i in range(1, count + 1)]
    files = {"workspace-signer.pem": pem(Ed25519PrivateKey.generate()), "workspace-ca.pem": CA, "workspace-cert.pem": (STATE / "control-cert.pem").read_bytes(), "workspace-key.pem": (STATE / "control-key.pem").read_bytes()}
    if "api" in old: files["workspace-cert.pem"], files["workspace-key.pem"] = temp
    if "worker" in old: files["server-cert.pem"], files["server-key.pem"] = temp
    files["api.json"] = json.dumps(dict(json.loads(was["api.json"]), workspace=dict(nodes[0], workingRoot=data + "working", snapshotObjectRoot=data + "objects", restoreRoot=data + "restore", destinations=nodes[1:])))
    for n, raw in files.items(): put(folder / n, raw)
    rebuild(folder, pair)
    def undo():
        for p in folder.iterdir(): p.unlink()
        for n, raw in was.items(): put(folder / n, raw)
        rebuild(folder, pair)
    return undo
def shown(label, folder, old, count, **kw):
    before = tree(); out = good(label, 304, f"SOURCE_VALUES_SHOWN {count}", **{**SEE, **kw}); assert tree() == before, label
    assert [value(out, k) for k in ("DIR", "API_SHA", "WORKER_SHA", "BINDINGS", "BINDINGS_SHA", "OLD")] == [str(folder), digest(folder / "api.json"), digest(folder / "worker.json"), str(PAPER), digest(PAPER), old] and "승인이 아닙니다" in out, out[-1500:]
    assert "portal.example" not in out and "login.example" not in out, "a setting was shown"; return out

def nb154(name, cut=False):   # STAND-IN: the same certificate step and the same product command as NB-154
    d = HOME / name / "config"
    for a, b in (("server-cert.pem", "control-cert.pem"), ("server-key.pem", "control-key.pem")): put(d / a, (STATE / b).read_bytes())
    if (d / "workspace-cert.pem").exists():
        for a, b in (("workspace-cert.pem", "control-cert.pem"), ("workspace-key.pem", "control-key.pem")): put(d / a, (STATE / b).read_bytes())
    put(d / "api.json", json.dumps(dict(json.loads((d / "api.json").read_bytes()), allowedOrigins=["https://portal.example", "https://" + name + ".example"])))
    if cut: sh("docker", "volume", "create", "sv-api-" + name)
    else: product(d, "sv-api-" + name, "sv-worker-" + name)
def point(name): put(TRUST / "workspace-profiles" / TENANT / EPOCH / "source.path", str(HOME / name / "config/api.json"))   # STAND-IN for NB-197
nb154("founded-1", cut=True)
bad("300 after a cut NB-154", 300, "STEP=again으로", **S13); bad("301 after a cut NB-154", 301, "볼륨 셋을 다 만들지")
good("300 again", 300, "CONFIG_COPY_READY founded-2", STEP="again", ENV_FILE=ENV, SOURCE=S4)
nb154("founded-2"); bad("300 when NB-154 is done", 300, "NB-301로 이어", **S13); bad("301 before NB-197", 301, "NB-197부터")
two = HOME / "founded-2/config"; bad("304 without a workspace", 304, "작업 공간 설정이 없습니다", **SEE); V2 = ("sv-api-founded-2", "sv-worker-founded-2"); undo = space(two, V2, 5)
out = shown("304 first", two, "absent", 5); assert "workspace.destinations[3].nodeId" in out and "allowedOrigins[1]" in out and str(S4) in out
bad("304 relative folder", 304, "auto나 절대 경로", DIR="config", BINDINGS=PAPER); raw = (two / "worker.json").read_bytes(); put(two / "worker.json", raw + b" "); bad("304 changed folder", 304, "설정 폴더와 다릅니다", **SEE); put(two / "worker.json", raw)
for label, name, script, want in (("empty worker volume", V2[1], "rm -f /c/*", "sv-worker-founded-2 없음 ['server-ca.pem', 'server-cert.pem', 'server-key.pem', 'worker.json']"), ("worker volume without its key", V2[1], "rm /c/server-key.pem", "없음 ['server-key.pem']"),
        ("API volume without a file it uses", V2[0], "rm /c/workspace-key.pem", "sv-api-founded-2 없음 ['workspace-key.pem']"), ("API volume without the login keys", V2[0], "rm /c/jwks.json", "없음 ['jwks.json']"), ("one file more", V2[1], "echo x > /c/more", "더 있음 1"),
        ("another worker.json in the volume", V2[1], "echo x >> /c/worker.json", "설정 폴더와 다릅니다"), ("empty observer volume", V2[1] + "-observer", "rm -f /c/*", "founded-2-observer 없음"), ("observer with a blank login text", V2[1] + "-observer", "echo ' ' > /c/runtime.dsn", "설정 폴더와 다릅니다"), ("observer with another key", V2[1] + "-observer", "echo x >> /c/key.pem", "설정 폴더와 다릅니다"), ("observer without a login text", V2[1] + "-observer", ": > /c/runtime.dsn", "설정 폴더와 다릅니다")):
    vol(name, script); bad("304 " + label, 304, want, **SEE); rebuild(two, V2)
vol(V2[0], "echo ' ' >> /c/jwks.json"); shown("304 login keys fetched again by the server", two, "absent", 5); rebuild(two, V2)
raw = (two / "workspace-key.pem").read_bytes(); (two / "workspace-key.pem").unlink(); bad("304 folder without a file it uses", 304, "읽지 못했습니다 (FileNotFoundError", **SEE); put(two / "workspace-key.pem", raw)
undo(); undo = space(two, V2, 5, ["api"]); bad("304 current certificate only at the worker", 304, "지금 것이 아닙니다: control-cert.pem", **SEE); undo(); undo = space(two, V2, 5, ["worker"]); bad("304 current certificate only at the API", 304, "지금 것이 아닙니다: control-cert.pem", **SEE); undo(); undo = space(two, V2, 5)
PAPER.chmod(0o640); bad("304 readable bindings", 304, "root만 읽는", **SEE); PAPER.chmod(0o600); raw = PAPER.read_bytes()
put(PAPER, raw.replace(TENANT.encode(), b"f" * 8 + TENANT[8:].encode())); bad("304 bindings of another tenant", 304, "조직이 다릅니다", **SEE); put(PAPER, raw.replace(b'"n4"', b'"n9"')); bad("304 another node", 304, "설정의 노드가", **SEE); put(PAPER, raw)
point("founded-1"); put(HOME / "founded-1/config/api.json", (kept := (HOME / "founded-1/config/api.json").read_bytes())); out = shown("304 with a source before", two, digest(POINT), 5); assert str(HOME / "founded-1/config") in out
pend = POINT.with_name("source.path.pending"); put(pend, "x"); bad("304 unfinished NB-197", 304, "끝나지 않은 NB-197", **SEE); pend.unlink()
point("founded-2"); out = shown("304 after NB-197", two, digest(POINT), 5); assert "이미 이 폴더를 가리킵니다" in out; point("founded-1")
undo(); undo = space(two, V2, 4); shown("304 four nodes, first time", two, "absent", 4)
put(FOUR, str(HOME / "founded-1/config/api.json")); shown("304 four nodes, later", two, digest(FOUR), 4); shutil.rmtree(TRUST / "remaining-four"); undo(); undo = space(two, V2, 3); bad("304 three nodes", 304, "설정의 노드가", **SEE); undo(); POINT.unlink()
# NB-301 alone again after NB-197: a volume that changed since NB-304 is refused and no environment file is made
point("founded-2"); bad("301 without a workspace", 301, "작업 공간 설정이 없습니다"); undo = space(two, V2, 5, ["api"]); bad("301 current certificate only at the worker", 301, "지금 것이 아닙니다: control-cert.pem"); undo(); undo = space(two, V2, 5, ["worker"]); bad("301 current certificate only at the API", 301, "지금 것이 아닙니다: control-cert.pem"); undo(); space(two, V2, 5)
def spoiled(when):
    for label, name, script, want in (("empty worker volume", V2[1], "rm -f /c/*", "sv-worker-founded-2 없음"), ("another worker.json in the volume", V2[1], "echo x >> /c/worker.json", "설정 폴더와 다릅니다"), ("API volume without a file it uses", V2[0], "rm /c/workspace-key.pem", "sv-api-founded-2 없음 ['workspace-key.pem']"),
            ("observer with another key", V2[1] + "-observer", "echo x >> /c/key.pem", "설정 폴더와 다릅니다"), ("empty observer volume", V2[1] + "-observer", "rm -f /c/*", "founded-2-observer 없음"), ("observer with a blank login text", V2[1] + "-observer", "echo ' ' > /c/runtime.dsn", "설정 폴더와 다릅니다")):
        vol(name, script); out = bad(f"301 {label}, {when}", 301, want); assert "SERVER_ENV_READY" not in out, label; rebuild(two, V2)
spoiled("first time"); assert not (HOME / "founded-2/server.env").exists()
put(HOME / "founded-2/config/worker.json", (raw := (HOME / "founded-2/config/worker.json").read_bytes()) + b" "); bad("301 changed folder", 301, "설정 폴더와 다릅니다"); put(HOME / "founded-2/config/worker.json", raw)
was = ENV.read_bytes(); put(ENV, was + b"# later\n"); bad("301 environment changed after NB-300", 301, "NB-300이 본 뒤에"); put(ENV, was); os.link(ENV, "/root/second-name"); bad("301 environment with two names", 301, "root만 읽는"); os.unlink("/root/second-name")
out = good("301", 301, "SERVER_ENV_READY founded-2"); new = HOME / "founded-2/server.env"; assert new.stat().st_nlink == 1 and value(out, "ENV_FILE") == str(new)
a, b = ENV.read_text().split("\n"), new.read_text().split("\n"); diff = [(x, y) for x, y in zip(a, b, strict=True) if x != y]
assert diff == [("INV_CONFIG_VOLUME=s4-api", "INV_CONFIG_VOLUME=sv-api-founded-2"), ("INV_WORKER_CONFIG_VOLUME='s4-worker'", "INV_WORKER_CONFIG_VOLUME='sv-worker-founded-2'")] and new.stat().st_mode & 0o777 == 0o600, diff
spoiled("file already there"); before = tree(); good("301 pasted again", 301, "그대로 있습니다"); assert {k: v[2] for k, v in tree().items()} == {k: v[2] for k, v in before.items()}
keep = new.read_bytes(); put(new, keep + b"# other\n"); bad("301 another environment is there", 301, "내용이 다른 환경 파일"); put(new, keep)

ask = ["second %N"]
bad("302 wrong word", 302, "GATE는", GATE="open")
sql("UPDATE inv.tenant_controls SET kill_switch=false"); bad("302 kill switch open", 302, "비상 정지가 눌려", GATE="closed"); sql("UPDATE inv.tenant_controls SET kill_switch=true")
for name, make, undo in (("lease", f"INSERT INTO inv.resource_leases VALUES('{TENANT}','r1',NULL)", "DELETE FROM inv.resource_leases"), ("delivery", f"INSERT INTO inv.execution_deliveries VALUES('{TENANT}','n1','queued')", "DELETE FROM inv.execution_deliveries"),
                         ("session", f"INSERT INTO inv.execution_sessions VALUES('{TENANT}','n1','running')", "DELETE FROM inv.execution_sessions")):
    sql(make); bad("302 open " + name, 302, "하던 일이 없어야", GATE="closed"); sql(undo)
bad("302 wrong answer", 302, "대상이나 번호가 다릅니다", GATE="closed", answers=["other %N"])
limited = ("docker", "run", "-d", "--name", "saintvision-control-plane-approval-only", "second-worker", "sleep", "600")
bad("302 switch opened while asked", 302, "이번에 멈춘 서버는 없습니다", GATE="closed", answers=ask, ask=lambda: sql("UPDATE inv.tenant_controls SET kill_switch=false")); sql("UPDATE inv.tenant_controls SET kill_switch=true")
bad("302 limited server started while asked", 302, "이번에 멈춘 서버는 없습니다", GATE="closed", answers=ask, ask=lambda: sh(*limited)); sh("docker", "rm", "-f", "saintvision-control-plane-approval-only")
bad("302 server restarted while asked", 302, "이번에 멈춘 서버는 없습니다", GATE="closed", answers=ask, ask=lambda: sh("docker", "restart", "-t", "0", "saintvision-worker"))
bad("302 store restarted while asked", 302, "이번에 멈춘 서버는 없습니다", GATE="closed", answers=ask, ask=lambda: sh("docker", "restart", "-t", "1", "saintvision-minio"))
bad("302 node gone while asked", 302, "이번에 멈춘 서버는 없습니다", GATE="closed", answers=ask, ask=lambda: sql("UPDATE inv.node_channels SET enabled=false WHERE node_id='n4'")); sql("UPDATE inv.node_channels SET enabled=true WHERE node_id='n4'")
bad("302 containers unreadable after the question", 302, "세 서버를 읽지 못했습니다", GATE="closed", answers=ask, ask=lambda: fails("blind"))
bad("302 stop refused, server still on", 302, "이번에 멈춘 서버는 없습니다", GATE="closed", answers=ask, ask=lambda: fails("refuse"))
ids = [info(n)["Id"] for n in WEB]; code, out = paste(302, GATE="closed", answers=ask, ask=lambda: fails("late")); assert code and state() == [False, True, True] and re.search("(?m)되돌리는 명령: docker start " + ids[0] + "$", out) and "상태를 확인하지 못한" not in out, out[-1500:]
passed.append("302 stop failed but stopped"); print("REFUSED 302 stop failed but stopped", flush=True); sh("docker", "start", ids[0])
code, out = paste(302, GATE="closed", answers=ask, ask=lambda: fails("gone")); assert code and re.search("상태를 확인하지 못한 서버.*: " + ids[0], out) and "되돌리는 명령" not in out and [info(n)["State"]["Running"] for n in WEB[1:]] == [True, True], out[-1500:]
passed.append("302 stop failed, container gone"); print("REFUSED 302 stop failed, container gone", flush=True); up(ENV, "control-plane")
def unsure(label, how, running, starts, lost):
    ids = [info(n)["Id"] for n in WEB]; code, out = paste(302, GATE="closed", answers=ask, ask=lambda: fails(how)); Path("/root/docker-fails").unlink(missing_ok=True)
    named = lambda text: (re.search("(?m)" + text + "((?: [0-9a-f]{64})+)$", out) or [None, ""])[1].split()
    print(label, "exit", code, [l[:60] for l in out.splitlines() if "중단" in l], flush=True)
    assert code and state() == running and "SERVERS_STOPPED" not in out and named("되돌리는 명령: docker start") == [ids[i] for i in starts] and named("상태를 확인하지 못한 서버.*?:") == [ids[i] for i in lost] and "되돌리려면" not in out, out[-1500:]
    sh("docker", "start", *ids); passed.append(label); print("REFUSED", label, flush=True)
unsure("302 stopped, then the look fails with a usual line", "late-lie", [False, True, True], [], [0])
unsure("302 all stopped, the last look keeps failing", "lie", [False] * 3, [], [2, 1, 0])
unsure("302 all stopped, the last look fails once", "lie-once", [False] * 3, [2, 1, 0], [])
# the first server needs its 30 seconds to stop; the switch opens meanwhile. Only that one server is stopped and only it is named for the way back
ids = [info(n)["Id"] for n in WEB]; code, out = paste(302, GATE="closed", answers=ask, ask=lambda: threading.Timer(12, lambda: sql("UPDATE inv.tenant_controls SET kill_switch=false")).start())
assert code and state() == [False, True, True] and re.search("(?m)되돌리는 명령: docker start " + ids[0] + "$", out), out[-1500:]; sh("docker", "start", ids[0]); sql("UPDATE inv.tenant_controls SET kill_switch=true"); passed.append("302 halfway"); print("REFUSED 302 halfway", flush=True)
sh("docker", "run", "-d", "--name", "saintvision-control-plane-approval-only", "second-worker", "sleep", "600"); bad("302 limited server on", 302, "제한 모드 서버", GATE="closed"); sh("docker", "rm", "-f", "saintvision-control-plane-approval-only")
sh("docker", "rm", "-f", "saintvision-observer"); sh("docker", "run", "-d", "--name", "saintvision-observer", "--label", "com.docker.compose.project=elsewhere", "--label", "com.docker.compose.service=observer", "second-worker", "sleep", "600")
bad("302 another project", 302, "이 프로젝트의 서버가 아닙니다", GATE="closed"); sh("docker", "rm", "-f", "saintvision-observer"); up(ENV, "observer")
data = [(info(n)["Id"], info(n)["State"]["StartedAt"]) for n in ("postgres", "minio")]; other_box = sh("docker", "run", "-d", "--name", "bystander", "second-worker", "sleep", "3000")
sql(f"INSERT INTO inv.node_channels VALUES('{TENANT}','n6',false); INSERT INTO inv.resources VALUES('{TENANT}','r6','n6'); INSERT INTO inv.resource_leases VALUES('{TENANT}','r6',NULL)")
ids = [info(n)["Id"] for n in WEB]; sh("docker", "stop", "saintvision-observer"); out = good("302 stops two, one was off, lease of a closed node", 302, "SERVERS_STOPPED", GATE="closed", answers=ask); assert state() == [False] * 3 and re.search(f"(?m)되돌리려면: docker start {ids[1]} {ids[0]}$", out)
sql("DELETE FROM inv.resource_leases"); sql(f"INSERT INTO inv.resource_leases VALUES('{TENANT}','unknown',NULL)"); bad("302 lease of an unknown resource", 302, "하던 일이 없어야", GATE="closed"); sql("DELETE FROM inv.resource_leases"); sh("docker", "start", *ids)
good("302 stops three", 302, "SERVERS_STOPPED", GATE="closed", answers=ask); assert state() == [False] * 3
assert data == [(info(n)["Id"], info(n)["State"]["StartedAt"]) for n in ("postgres", "minio")] and info("postgres")["State"]["Running"] and sh("docker", "inspect", "--format", "{{.State.Running}}", other_box) == "true"
good("302 already stopped", 302, "이미 멈춰[\\s\\S]*SERVERS_STOPPED", GATE="closed"); bad("303 while stopped", 303, "켜져 있지 않습니다")
up(new, *WEB); assert info("control-plane")["Mounts"] != [] and "sv-api-founded-2" in [m.get("Name") for m in info("control-plane")["Mounts"]]
good("303 uploads off", 303, "UPLOADS_OFF"); assert not (ETC / "upload").exists()
bad("300 nothing to do", 300, "이미 이 폴더의 설정으로", STEP="make", ENV_FILE="auto", SOURCE="auto")

# the next renewal: everything is found without typing a path
second = leaf("control"); journal = dict(phase="staging", batchDigest="ab" * 32); put(STATE / "leaf-rotation-batch.json", json.dumps(journal)); AUTO = dict(STEP="make", ENV_FILE="auto", SOURCE="auto")
bad("300 before NB-141", 300, "NB-141 앞", **AUTO)
put(STATE / "control-cert.pem", second[0]); put(STATE / "control-key.pem", second[1]); put(STATE / "leaf-rotation-batch.json", json.dumps(dict(journal, phase="switched")))
out = good("300 renewed", 300, "CONFIG_COPY_READY renewed-abababababab-1", **AUTO); assert value(out, "USE") == "renewed" and value(out, "DSN_FILE") == str(OUT / "runtime.dsn")
name = "renewed-abababababab-1"; product(HOME / name / "config", "sv-api-" + name, "sv-worker-" + name); point(name); bad("301 old certificate", 301, "지금 것이 아닙니다: control-cert.pem")
good("300 renewed again", 300, "CONFIG_COPY_READY renewed-abababababab-2", STEP="again", ENV_FILE="auto", SOURCE="auto"); name = name[:-1] + "2"; nb154(name); point(name); good("301 renewed", 301, "SERVER_ENV_READY " + name)
bad("302 drained without a renewal", 302, "NB-141 바로 뒤라는 것을", GATE="drained")
later = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=2)).isoformat()
def renewal(target, phase="switched", later=later):   # STAND-IN for the written renewal, read by the unchanged text of NB-155
    raw = json.dumps(dict(tenantId=TENANT, recoveryEpoch=EPOCH, overlapExpiresAt=later, nodes=[dict(nodeId=f"n{i}", targetChannelVersion=target) for i in range(1, 6)])).encode(); put("/etc/saintvision/t-bundle/batch.json", raw)
    Path("/etc/saintvision/t-bundle").chmod(0o700); put(STATE / "leaf-rotation-batch.json", json.dumps(dict(phase=phase, batchDigest=hashlib.sha256(raw).hexdigest(), bundlePath="/etc/saintvision/t-bundle"))); put(TRUST / "layout-state", str(STATE)); TRUST.chmod(0o700)
kept = (STATE / "leaf-rotation-batch.json").read_bytes()
renewal(2); bad("302 drained in the first renewal", 302, "NB-141 바로 뒤라는 것을", GATE="drained"); renewal(3, "finalized"); bad("302 drained after the closing", 302, "NB-141 바로 뒤라는 것을", GATE="drained"); renewal(3)
sql(f"INSERT INTO inv.project_nodes VALUES('{TENANT}', true)"); bad("302 drained with an assignment", 302, "하던 일이 없어야", GATE="drained"); sql("DELETE FROM inv.project_nodes")
sql(f"INSERT INTO inv.resource_leases VALUES('{TENANT}','r6',NULL)"); bad("302 drained with the lease of a closed node", 302, "하던 일이 없어야", GATE="drained"); sql("DELETE FROM inv.resource_leases")
sql("UPDATE inv.node_channels SET enabled=false WHERE node_id='n5'"); bad("302 drained with four", 302, "다섯 대가 모두 남았을 때만", GATE="drained"); bad("302 closed with four and no proof", 302, "서명된 이탈 마감도 확인하지", GATE="closed"); sql("UPDATE inv.node_channels SET enabled=true WHERE node_id='n5'")
past = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=5)).isoformat()
bad("302 drained, time ended while asked", 302, "이번에 멈춘 서버는 없습니다", GATE="drained", answers=ask, ask=lambda: renewal(3, later=past)); renewal(3)
bad("302 drained, closed while asked", 302, "이번에 멈춘 서버는 없습니다", GATE="drained", answers=ask, ask=lambda: renewal(3, "finalized")); renewal(3)
ids = [info(n)["Id"] for n in WEB]; code, out = paste(302, GATE="drained", answers=ask, ask=lambda: renewal(3, later=(datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=20)).isoformat()))
assert code and state() == [False, True, True] and "the overlap has ended" in out and re.search("(?m)되돌리는 명령: docker start " + ids[0] + "$", out), out[-1500:]; sh("docker", "start", ids[0]); renewal(3); passed.append("302 time ended halfway"); print("REFUSED 302 time ended halfway", flush=True)
good("302 drained", 302, "DRAINED_RENEWAL[\\s\\S]*SERVERS_STOPPED", GATE="drained", answers=ask); put(STATE / "leaf-rotation-batch.json", kept)
# uploads on: the line is there before the switch, as NB-185a leaves it
live = HOME / name / "server.env"; put(live, live.read_bytes() + b"INV_UPLOAD_TLS=1\n"); up(live, *WEB)
bad("303 without current.env", 303, "NB-185a를 먼저")
put(ETC / "upload/current.env", b"INV_CONFIG_VOLUME=sv-api-founded-2\nINV_WORKER_CONFIG_VOLUME=sv-worker-founded-2\n"); held = (ETC / "upload/current.env").read_bytes(); bad("303 unknown current.env", 303, "앞의 서버 설정에서 쓴"); assert [p.name for p in (ETC / "upload").iterdir()] == ["current.env"] and (ETC / "upload/current.env").read_bytes() == held
put(ETC / "upload/current.env", new.read_bytes())
good("303", 303, "UPLOAD_ENV_READY"); assert (ETC / "upload/current.env").read_bytes() == live.read_bytes() and len(list((ETC / "upload").glob("current.env.before-*"))) == 1
good("303 pasted again", 303, "UPLOAD_ENV_READY"); assert len(list((ETC / "upload").iterdir())) == 2
(ETC / "upload/current.env").unlink(); os.symlink("/root/other.env", ETC / "upload/current.env"); bad("303 linked current.env", 303, "root만 읽는")
# after NB-185a: its folder and environment lie in the same place, current.env already is the new one, the servers still run the old one
(ETC / "upload/current.env").unlink(); shutil.copytree(HOME / name / "config", HOME / "upload-1"); product(HOME / "upload-1", "up-api", "up-worker"); next_env = put(HOME / "upload-1.env", live.read_bytes().replace(b"sv-api-" + name.encode(), b"up-api").replace(b"sv-worker-" + name.encode(), b"up-worker")); put(ETC / "upload/current.env", next_env.read_bytes())
undo = space(HOME / "upload-1", ("up-api", "up-worker"), 5); shown("304 after NB-185a", HOME / "upload-1", digest(POINT), 5, DIR=HOME / "upload-1"); undo()
point_file = TRUST / "workspace-profiles" / TENANT / EPOCH / "source.path"; put(point_file, str(HOME / "upload-1/api.json"))
good("302 after NB-185a", 302, "SERVERS_STOPPED", GATE="closed", answers=ask); up(next_env, *WEB); good("303 after NB-185a", 303, "UPLOAD_ENV_READY")
third = leaf("control"); put(STATE / "control-cert.pem", third[0]); put(STATE / "control-key.pem", third[1]); put(STATE / "leaf-rotation-batch.json", json.dumps(dict(phase="switched", batchDigest="cd" * 32)))
out = good("300 after uploads", 300, "CONFIG_COPY_READY renewed-cdcdcdcdcdcd-1", **AUTO); assert "upload-1" in out; name = "renewed-cdcdcdcdcdcd-1"; nb154(name); point(name)
out = good("301 after uploads", 301, "SERVER_ENV_READY " + name); assert b"INV_UPLOAD_TLS=1" in (HOME / name / "server.env").read_bytes()
good("302 before the next start", 302, "SERVERS_STOPPED", GATE="closed", answers=ask); up(HOME / name / "server.env", *WEB); good("303 from NB-185a to the next", 303, "UPLOAD_ENV_READY"); assert (ETC / "upload/current.env").read_bytes() == (HOME / name / "server.env").read_bytes()
good("301 pasted after the start", 301, "이미 이 설정으로[\\s\\S]*SERVER_ENV_READY " + name)
assert {p.name for p in HOME.iterdir()} - {"upload-1", "upload-1.env", name} == {"founded-1", "founded-2", "renewed-abababababab-1", "renewed-abababababab-2"}, "left-over folder"
print("SWITCH_TRIAL_DONE", len(passed), flush=True)
