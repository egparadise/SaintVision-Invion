"""The block which a person pastes on the lost PC itself, against the real systemd and Docker of this throwaway machine.
The signed first boot is replaced by a drop-in which waits for the container. Everything else is the product's own tool."""
import hashlib, json, os, re, shutil, subprocess as sp, sys
from pathlib import Path

assert os.getenv("GITHUB_ACTIONS") == "true" and os.getenv("RUNNER_ENVIRONMENT") == "github-hosted" and os.geteuid() == 0
here = Path(__file__).resolve().parent
text = json.loads((here / "stop_blocks.json").read_text("utf-8"))
def run(*a):
    done = sp.run(a, capture_output=True, text=True)
    if done.returncode: raise SystemExit(f"FAIL {a[:2]} {done.returncode} {done.stderr[-600:]}")
    return done.stdout.strip()
NODE, OTHER, UNIT = "nod_" + "5" * 26, "nod_" + "4" * 26, "saintvision-node.service"
SV, ROOT = Path("/opt/sv-trial"), Path("/srv/saintvision-node/worker")
os.umask(0o077)
run("setfacl", "-b", "/opt"); run("chmod", "755", "/opt")   # the hosted machine leaves it open to everybody, and the product refuses that
for d in (ROOT, Path("/srv/saintvision-node/config"), SV / "normal", SV / "private"):
    d.mkdir(parents=True)
run("chmod", "755", str(SV))
shutil.copytree(here.parent / "tools", SV / "lan")
run("chown", "-R", "root:root", str(SV)); run("chmod", "-R", "go-w", str(SV))
run("python3", "-m", "venv", str(SV / "venv")); run(str(SV / "venv/bin/pip"), "-q", "install", "cryptography==46.0.3")
PY = str(SV / "venv/bin/python")
run("openssl", "req", "-x509", "-newkey", "ed25519", "-nodes", "-keyout", "/srv/saintvision-node/key", "-out", "/srv/saintvision-node/config/node-cert.pem", "-days", "2", "-subj", "/CN=trial",
    "-addext", f"subjectAltName=URI:spiffe://saintvision.ai/tenant/11111111-1111-4111-8111-111111111111/node/{NODE}/epoch/22222222-2222-4222-8222-222222222222")
cid = run("docker", "run", "-d", "--restart", "no", "-v", "/srv/saintvision-node/config:/config:ro", "alpine:3.21", "sleep", "infinity")
(ROOT / "boot-container").write_text(cid)
unit = run(PY, "-E", "-s", "-c", f"import sys; sys.path.insert(0, '{SV}/lan'); import node_host_boot as b; from pathlib import Path; sys.stdout.write(b.unit(Path('{ROOT}')).decode())") + "\n"
Path("/etc/systemd/system", UNIT).write_text(unit)
drop = Path("/etc/systemd/system", UNIT + ".d"); drop.mkdir()
(drop / "trial.conf").write_text(f"[Service]\nExecStart=\nExecStart=/usr/bin/docker wait {cid}\n")
run("chmod", "644", "/etc/systemd/system/" + UNIT, str(drop / "trial.conf")); run("chmod", "755", str(drop))
run("systemctl", "daemon-reload"); run("systemctl", "enable", "--now", UNIT)
state = lambda: (sp.run(["systemctl", "is-enabled", UNIT], capture_output=True, text=True).stdout.strip(), sp.run(["systemctl", "is-active", UNIT], capture_output=True, text=True).stdout.strip(),
                 run("docker", "inspect", "-f", "{{.State.Running}}", cid))
assert state() == ("enabled", "active", "true"), state()
CODE, number = "48213975", r"번호 (\d{4}): $"


def paste(answers=(), node=NODE, code=CODE):
    t4 = text["T4"]
    for k, v in dict(THIS_NODE=node, PY=PY, LAN=str(SV / "lan"), ROOT=str(ROOT), NORMAL=str(SV / "normal"), PRIVATE=str(SV / "private")).items():
        t4, n = re.subn(rf"(?m)^(export {k}=)'<[^']*>'$", lambda m: m[1] + "'" + v + "'", t4); assert n == 1, k
    block, n = re.subn(r"(?m)^(CODE=)'<[^']*>'$", lambda m: m[1] + "'" + code + "'", text["398"]); assert n == 1
    job = dict(argv=["bash", "--noprofile", "--norc"], user="root", slot="", pastes=[dict(text=text["T0"]), dict(text=t4), dict(text=block, answers=answers)])
    done = sp.run([sys.executable, "-B", str(here / "stop_tty.py")], input=json.dumps(job).encode(), capture_output=True, cwd="/")
    last = json.loads(done.stdout)[-1]
    return last["rc"], last["out"]


def refuse(why, left, *a, **k):
    rc, out = paste(*a, **k)
    assert rc != 0 and why in out and "\nONSITE_STOPPED nod_" not in out and state() == left, (why, rc, state(), out[-1500:])
    print("REFUSED_OK NB-398", why, flush=True)


live, gone = ("enabled", "active", "true"), ("disabled", "inactive", "false")
refuse("번호는 여덟 자리입니다", live, code="4821397")
refuse("적은 노드의 것이 아닙니다", live, node=OTHER)
refuse("대상이나 번호가 다릅니다", live, [[number, NODE + " 0000"]])
refuse("대상이나 번호가 다릅니다", live, [[number, OTHER + " {0}"]])
work = run("docker", "run", "-d", "--label", "ai.saintvision.node=" + NODE, "alpine:3.21", "sleep", "infinity")
refuse("업무 컨테이너가 아직 돕니다", gone, [[number, NODE + " {0}"]])
run("docker", "rm", "-f", work)
want = f"ONSITE_STOPPED {NODE} " + hashlib.sha256(f"onsite-stopped {NODE} {CODE}".encode()).hexdigest()[:16]
for turn in ("first", "again"):
    rc, out = paste([[number, NODE + " {0}"]])
    assert rc == 0 and want in out and state() == gone and (ROOT / "boot-isolated").is_file(), (turn, rc, state(), out[-1500:])
    print("BLOCK_OK NB-398", turn, flush=True)
# A restart of Docker, which the unit is tied to, brings neither the supervision nor the container back.
run("systemctl", "restart", "docker")
assert state() == gone, state()
print("ONSITE_STOP_FROM_BLOCK_OK", flush=True)
