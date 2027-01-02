"""The departure blocks that read the installation login from its root-only file, pasted as their own text. Disposable GitHub machines only."""
import hashlib, json, os, secrets, shutil, signal, subprocess, sys, threading, time
from pathlib import Path
from term import B, Shell, bad, block, check, done, fill, sh

WORD, LESS = secrets.token_hex(32), secrets.token_hex(32)
REPO, HOME = Path("/opt/saintvision/repo"), Path("/run/sv-install-db")
src = (Path(__file__).parent / "window_test.py").read_text().replace("trial-word-5f1c", WORD).replace('"trial_installation"', '"postgres"')
base = {"__name__": "window_base", "__file__": "window_base"}
exec(compile(src, "window_base", "exec"), base)
d, put, STATE, IDS, GONE = base["d"], base["put"], base["STATE"], base["IDS"], base["GONE"]
SAID, SEEN = [], set()


def db(name, port, word):
    Path("/root/env").write_text("POSTGRES_PASSWORD=" + word + "\nPOSTGRES_DB=saintvision\n")
    sh("docker", "run", "-d", "--name", name, "--env-file", "/root/env", "-v", name + ":/var/lib/postgresql/data", "-p", f"127.0.0.1:{port}:5432", "postgres:16-alpine")
    os.unlink("/root/env")


def sql(name, text, where="saintvision"):
    for _ in range(40):
        got = sh("docker", "exec", "-i", name, "psql", "-XAtwq", "-v", "ON_ERROR_STOP=1", "-h", "127.0.0.1", "-U", "postgres", "-d", where, input=text, ok=False)
        if got.returncode == 0: return got.stdout
        if "connection" not in got.stderr and "starting" not in got.stderr: break
        time.sleep(1)
    raise AssertionError(got.stderr)


def files():
    shutil.rmtree(HOME, ignore_errors=True); HOME.mkdir(mode=0o700)
    for name, text in (("pass", f"127.0.0.1:5432:saintvision:postgres:{WORD}\n"), ("login", f"postgres\n{WORD}\n")): put(HOME / name, text)


def state(port=5432, dbname="saintvision"):
    path = STATE / "private-state.json"; doc = json.loads(path.read_text())
    doc["adminDSN"] = f"host=127.0.0.1 port={port} dbname={dbname} user=founder password={LESS}"; put(path, json.dumps(doc))


def watch():
    """No argument list and no environment outside the database's own container ever holds the word."""
    while True:
        for p in Path("/proc").glob("[0-9]*"):
            try:
                if b"docker" in (p / "cgroup").read_bytes() or int(p.name) == os.getpid(): continue
                for name in ("cmdline", "environ"):
                    if WORD.encode() in (p / name).read_bytes(): SEEN.add((name, (p / "comm").read_text()))
            except OSError: pass
        time.sleep(.03)


def said(*a, **k):
    SAID.append(block(*a, **k) or ""); return SAID[-1]


def shell():
    s = Shell("bash", "--norc", "--noprofile")
    s.paste(f"umask 022; export PYTHON_BIN=/opt/saintvision/venv/bin/python PYTHONDONTWRITEBYTECODE=1 PRIVATE=/root/private STATE={STATE} NORMAL=/opt/saintvision/normal BUNDLE={STATE}/bundle DIR={STATE}/departure REG={STATE}/revoked")
    return s


def stopped(s, what, code=0, mark="STOPPED_NODE " + GONE, absent=None):
    said(s, what, B["41b"].replace("<꺼진 것을 본 노드 ID>", GONE), code, mark, absent)
    rc, out = s.paste('printf "L=%s D=%s\\n" "${LIVE[*]-none}" "${INV_PROVISION_DSN-none}"')
    want = f"L=--installation-login {HOME}/login --stopped-node {GONE} D=none" if mark.startswith("STOPPED") else "L=none D=none"
    check(what + ": what is left in the window", want in out, out)


def fake(s, what, body, code, mark, absent=None, change=lambda t: t, **k):
    tool = Path("/root/fake.py"); tool.write_text(body)
    text = B["46w"].replace("/opt/saintvision/repo/fieldtrial/departure_note.py", str(tool)).replace(TOOLSHA, hashlib.sha256(tool.read_bytes()).hexdigest())
    return said(s, what, change(text), code, mark, absent, **k)


TOOLSHA = "5e80e6030a34af48939268305ef03ca13e8edec227f9d5935386dad686dd6f68"
Path("/root/private").mkdir(mode=0o700, exist_ok=True)
db("saintvision-postgres", 5432, WORD); db("other-postgres", 5433, WORD)
TABLES = f"""CREATE ROLE founder LOGIN PASSWORD '{LESS}'; CREATE SCHEMA sv_transition; CREATE SCHEMA inv; GRANT USAGE ON SCHEMA sv_transition TO founder;
CREATE TABLE sv_transition.closed_node_steps(node_id text, channel_version int);
CREATE TABLE inv.node_channels(tenant_id text,node_id text,version int,certificate_sha256 text,enabled bool,recovery_epoch text);
CREATE TABLE inv.tenant_controls(tenant_id text,kill_switch bool); CREATE TABLE inv.project_nodes(tenant_id text,node_id text,enabled bool);
CREATE TABLE inv.execution_sessions(tenant_id text,node_id text,node_state text); CREATE TABLE inv.resource_leases(tenant_id text,resource_id text,released_at text);
CREATE TABLE inv.resources(tenant_id text,resource_id text,node_id text); CREATE TABLE inv.tool_claims(tenant_id text,node_id text,command_id text,claim_id text,project_id text,run_id text);
CREATE TABLE inv.node_stop_receipts(tenant_id text,command_id text,claim_id text); CREATE TABLE inv.execution_deliveries(tenant_id text,node_id text,phase text);
CREATE TABLE inv.runs(tenant_id text,project_id text,run_id text,state text);
INSERT INTO inv.node_channels VALUES('t','{IDS['node1']}',2,'{'c' * 64}',true,'e'); INSERT INTO inv.tenant_controls VALUES('t',true);
"""
sql("saintvision-postgres", TABLES); sql("other-postgres", TABLES)
sql("saintvision-postgres", "CREATE DATABASE elsewhere", "postgres"); sql("saintvision-postgres", "CREATE SCHEMA sv_transition", "elsewhere")
base["build"](); state(); base["note"]()
DATA = Path("/opt/trial-data"); DATA.mkdir(mode=0o700)
box = json.loads(sh("docker", "inspect", "saintvision-postgres").stdout)[0]
put(DATA / "data-services.json", json.dumps(dict(project="trial", postgres=dict(volume="saintvision-postgres", container=box["Id"], image=box["Image"]))))
put(DATA / "server.env", f"INV_RELEASE_COMPOSE_PROJECT=trial\nINV_POSTGRES_VOLUME=saintvision-postgres\nPOSTGRES_PASSWORD={WORD}\n")
PIN = hashlib.sha256((DATA / "data-services.json").read_bytes()).hexdigest()
def opened(s, step): said(s, "NB-256 " + step, fill("256", STEP=step, OUT=str(DATA), PIN=PIN, LEDGER="founder" if step == "open" else "none", WHO="none"), 0, "INSTALL_DB_" + ("OPEN" if step == "open" else "CLOSED"))
threading.Thread(target=watch, daemon=True).start()
s = shell()

# --- NB-41b: what it accepts and every refusal. Nothing may be asked for instead.
opened(s, "open")
real = {p.name: (p.read_bytes(), p.stat().st_mode) for p in HOME.iterdir()}; files()
check("the files of this trial are those of NB-256", all(real.get(p.name) == (p.read_bytes(), p.stat().st_mode) for p in HOME.iterdir()), list(real))
stopped(s, "41b good")
no = "중단: 위의 까닭을"
def spoil(what, change, why, back=files):
    change(); stopped(s, "41b refuses: " + what, 0, no, "Installation"); check("  the reason: " + what, why in SAID[-1], SAID[-1]); back()
login = HOME / "login"
spoil("no login file", login.unlink, "파일이 없습니다")
spoil("login that its owner cannot write", lambda: login.chmod(0o400), "소유자나 권한")
spoil("login readable by a group", lambda: login.chmod(0o640), "소유자나 권한")
spoil("login of another account", lambda: os.chown(login, 65534, 0), "소유자나 권한")
spoil("login with a second name", lambda: os.link(login, "/run/second"), "소유자나 권한", lambda: (os.unlink("/run/second"), files()))
spoil("login is a link", lambda: (login.rename("/run/real"), login.symlink_to("/run/real")), "읽지 못했습니다", lambda: (os.unlink("/run/real"), files()))
spoil("login with another word", lambda: put(login, f"postgres\n{'0' * 64}\n"), "확인한 접속 파일과 다릅니다")
spoil("login with another account name", lambda: put(login, f"founder\n{WORD}\n"), "확인한 접속 파일과 다릅니다")
spoil("nothing opened", lambda: shutil.rmtree(HOME), "NB-256을 open")
spoil("state of another database", lambda: state(dbname="elsewhere"), "DB와 다릅니다", state)
spoil("state of another server", lambda: state(port=5433), "DB와 다릅니다", state)
spoil("installation owned by another account", lambda: sql("saintvision-postgres", "ALTER SCHEMA sv_transition OWNER TO founder"), "주인이 설치 계정이 아닙니다",
      lambda: sql("saintvision-postgres", "ALTER SCHEMA sv_transition OWNER TO postgres"))
stopped(s, "41b good before a failure")
said(s, "41b refuses: node not filled in", B["41b"], 0, no)
rc, out = s.paste('printf "L=%s\\n" "${LIVE[*]-none}"'); check("  an earlier good value does not stay", "L=none" in out, out)

# --- The seven direct commands: the packaged product's own arguments and reader of the login. What it does afterwards is a stand-in.
real = Path("/opt/saintvision/normal-real"); READS = Path("/root/reads")
STAND = f"""
def _standin(args):
    import hashlib, json
    from node_departure_session import credentials
    name, word = credentials(args.installation_login)
    assert args.stopped_node == "{GONE}" and name == "postgres" and hashlib.sha256(word.encode()).hexdigest() == "{hashlib.sha256(WORD.encode()).hexdigest()}"
    assert args.departure and args.revocations
    kind = getattr(args, "command", None) or ("permit" if args.node else "fleet")
    kind += "".join(" " + k for k in ("inspect", "check", "apply") if getattr(args, k, None))
    with open("{READS}", "a") as f: f.write(kind + chr(10))
    return dict(removedNodeId="{GONE}", read="LOGIN_READ")
"""
def standin(name, old, new):
    p = real / "tools" / name; text = p.read_text(); assert text.count(old) == 1, name; put(p, text.replace(old, STAND + new), 0o644)
standin("lan_pilot.py", 'if __name__ == "__main__":\n    main()', """
def _told(args): print(json.dumps(_standin(args)))
authorize_renewal_departure = stage_leaf_rotation_batch = commit_leaf_rotation_batch = retire_leaf_rotation_batch = _told
if __name__ == "__main__":
    main()""")
standin("node_fleet_preflight.py", 'if __name__ == "__main__":', "run = _standin\nif __name__ == \"__main__\":")
put(Path("/opt/saintvision/owner_custody.py"), "print('Recovery ledger closed')\n", 0o644)
Path("/root/dep").mkdir(mode=0o700)
for n in range(5): put(Path(f"/root/receipt{n}"), "{}")
q = shell(); q.paste(f"export NORMAL={real} REPO={REPO}; export PYTHONPATH=\"$NORMAL/deploy/lan:$NORMAL/tools:$REPO:$REPO/src:$REPO/services/control-plane/src\"")
def put_in(name, **words):
    text = B[name]
    import re
    text = re.sub(r"EXTRA=\('<[^']*>'\)", "EXTRA=()", text)
    for old, new in words.items():
        found = [x for x in re.findall(r"<[^<>\n]*>", text) if old in x]; assert found, (name, old)
        for x in dict.fromkeys(found): text = text.replace(x, new)
    return text
opened(q, "open"); stopped(q, "41b for the direct commands")
ask = dict(mark="LOGIN_READ", absent="Installation")
q.paste(f"export DIR=/root/dep"); said(q, "44", put_in("44", 요청자="12345678-1234-4234-8234-123456789abc"), 0, "이탈 노드: " + GONE, "Installation"); q.paste(f"export DIR={STATE}/departure")
opened(q, "close"); check("NB-256 close removed the folder", not HOME.exists())
said(q, "45a without the file stops and asks nothing", put_in("45a"), 1, "", "Installation")
opened(q, "open")
said(q, "45a with the same LIVE after the file was opened again", put_in("45a"), 0, **ask)
said(q, "45b", put_in("45b", confirm="f" * 64), 0, "DEPARTURE_NOTED " + GONE, "Installation")
said(q, "46a-1", put_in("46a1", PROOFS="/root/proofs", nonce="a" * 64), 0, "저장:", "Installation")
said(q, "46a-2", put_in("46a2", 설치할="node-trial", checked="/root/receipt0"), 0, "저장:", "Installation")
said(q, "46c stage", put_in("46c1", 영수증="/root/receipt0"), 0, **ask)
said(q, "46c commit", B["46c2"], 0, **ask)
text = B["48"]
for n in range(1, 5): text = text.replace(f"<남은 노드 {n} 영수증>", f"/root/receipt{n}")
said(q, "48", text, 0, "Recovery ledger closed", "Installation")
want = ["authorize-renewal-departure inspect", "authorize-renewal-departure check", "authorize-renewal-departure apply", "fleet", "permit", "stage-leaf-rotation-batch", "commit-leaf-rotation-batch", "retire-leaf-rotation-batch"]
check("each direct command read the login once", READS.read_text().splitlines() == want, READS.read_text())
opened(q, "close")
said(s, "46w without the file stops and asks nothing", B["46w"], 2, "NB-256을 open", "설치 계정 이름")
files()

# --- NB-46w with the real window tool.
typed = []
def use():
    if not typed: os.write(s.fd, b"wrong\rwrong\r"); typed.append(1)
    if not (d.RUN / "window").exists(): return False
    opened(q, "close"); check("the login file is gone while the window is open", not HOME.exists())
    nonce = "a" * 64; base["proofs"](nonce)
    batch = json.loads((STATE / "leaf-rotation-batch.json").read_text())["batchDigest"]
    try: d.ask("fleet", batch, nonce); check("the window holds the right login without the file", json.loads(d.ask("permit", batch, "node1"))["node"] == IDS["node1"])
    except Exception as e: check("the window holds the right login", False, repr(e))
    os.write(s.fd, b"\r"); return True
out = said(s, "46w opens, works and is closed with Enter", B["46w"], 0, "DEPARTURE_WINDOW_CLOSED 사용자가 닫음", during=use)
opened(q, "open"); check("46w opened", "DEPARTURE_WINDOW_OPEN" in out and bool(typed), out)
rc, out = s.paste("stty -a"); check("the terminal is as before", " echo " in out and "icanon" in out and "-icanon" not in out, out)
fresh = B["46w"].replace("declare -F installlogin", "declare -F nothing_here")
said(s, "46w before 41b", fresh, 2, "NB-41b를 먼저")

def inner(): return subprocess.run(["pgrep", "-f", "departure_note.py serve"], capture_output=True, text=True).stdout.split()
gone = shell(); gone.paste(B["41b"].replace("<꺼진 것을 본 노드 ID>", GONE))
os.write(gone.fd, ("\x1b[200~" + B["46w"].rstrip("\n") + "\x1b[201~\r").encode())
end = time.time() + 60
import select
while time.time() < end and not (d.RUN / "window").exists():
    if select.select([gone.fd], [], [], .2)[0]: os.read(gone.fd, 65536)
opened = (d.RUN / "window").exists(); os.close(gone.fd)
end = time.time() + 40
while time.time() < end and (inner() or (d.RUN / "window").exists()): time.sleep(.5)
check("closing the terminal ends the window", opened and not inner() and not (d.RUN / "window").exists(), (opened, inner()))

# --- The part that types, against tools that misbehave.
ASK = "from getpass import getpass\nname = getpass('설치 계정 이름(화면에 나오지 않음): ')\nword = getpass('설치 계정 암호(화면에 나오지 않음): ')\n"
fake(s, "the tool's own exit number is passed on", ASK + f"import sys, hashlib; sys.exit(7 if name == 'postgres' and hashlib.sha256(word.encode()).hexdigest() == '{hashlib.sha256(WORD.encode()).hexdigest()}' else 9)\n", 7, "")
fake(s, "a visible question gets nothing", "got = input('설치 계정 이름(화면에 나오지 않음): ')\nopen('/root/got', 'w').write(got)\n", 1, "글자가 보이는 화면")
check("  nothing was typed there", not Path("/root/got").exists())
fake(s, "a tool that prints the word is stopped before the screen", ASK.replace("\nword", "\nimport sys\nword") + "print('x' + word); sys.stdout.flush(); import time; time.sleep(30)\n", 1, "암호가 화면으로")
SLOW = ASK + "import sys, time\ndef say(x): sys.stdout.write(x); sys.stdout.flush(); time.sleep(.7)\n"
fake(s, "the word long after the first line", SLOW + "say('one\\n'); say('two\\n'); say('x' + word + '\\n'); time.sleep(30)\n", 1, "암호가 화면으로")
fake(s, "the word in three pieces", SLOW + "say('one\\n' + word[:9]); say(word[9:40]); say(word[40:]); time.sleep(30)\n", 1, "암호가 화면으로", WORD[:9])
fake(s, "text that only begins like the word is shown whole", SLOW + "say('begin ' + word[:5]); say('-end\\n')\n", 0, "begin " + WORD[:5] + "-end")
fake(s, "no question in time", "import time; time.sleep(60)\n", 1, "계정을 묻는 화면이 나오지 않았습니다", change=lambda t: t.replace("monotonic() + 120", "monotonic() + 3"))
fake(s, "the file changes after the check", "import os; os.chmod('/run/sv-install-db/login', 0o644)\n" + ASK, 1, "바뀌었습니다"); files()
fake(s, "another question is never answered", "from getpass import getpass\ngetpass('Password: ')\n", 1, "계정을 묻는 화면이 나오지 않았습니다", change=lambda t: t.replace("monotonic() + 120", "monotonic() + 3"))
hit = []
def ctrlc():
    if not hit: hit.append(time.time())
    if time.time() < hit[0] + 6: return False
    os.write(s.fd, b"\x03"); return True
fake(s, "Ctrl+C before the login is given", "import time; time.sleep(60)\n", 130, "", during=ctrlc)
rc, out = s.paste("stty -a"); check("the terminal is as before after all of these", " echo " in out and "-icanon" not in out, out)

# --- NB-237c with the real tool against real tables.
journal = json.loads((STATE / "leaf-rotation-batch.json").read_text()); batch = journal["batchDigest"]
put(STATE / "leaf-rotation-batch.json", json.dumps(dict(journal, phase="switched", stagedNodeIds=sorted(IDS.values()))))
put(STATE / "bundle/nodes" / IDS["node1"] / "rotation.json", dict(targetChannelVersion=2, nextNodeCertificateSHA256="c" * 64))
cut = B["237c"].replace("<batch.json의 SHA-256 64자>", batch).replace("<끊긴 노드의 자리 node1~node5>", "node1")
n = shell()
said(n, "237c reads the file and asks nothing", cut, 0, "CUT_STOP_ALLOWED node1 " + IDS["node1"] + " " + batch, "Installation")
login.unlink(); said(n, "237c without the file stops and asks nothing", cut, 2, "파일이 없습니다", "Installation"); files()
sql("saintvision-postgres", "INSERT INTO sv_transition.closed_node_steps VALUES('" + IDS["node1"] + "',2)")
said(n, "237c still refuses what the server refuses", cut, 4, "already closed", "CUT_STOP_ALLOWED")

# --- The word was nowhere but in its file.
check("no screen showed the word", len(SAID) > 30 and not any(WORD[:12] in x for x in SAID))
check("no system log holds the word", WORD not in sh("journalctl", "-q", "--no-pager", "--since", "-30min").stdout)
got = sh("grep", "-rlaF", "-f", "-", "/var/log", "/root", "/tmp", "/etc/saintvision", "/run/sv-departure", "/var/trial", ok=False, input=WORD + "\n")
check("no other file holds the word", got.returncode == 1, got.stdout)
time.sleep(.5); check("no argument list and no environment held the word", not SEEN, SEEN)
done("LOGIN")
