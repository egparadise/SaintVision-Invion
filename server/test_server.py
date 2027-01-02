"""NB-306, NB-307 and NB-335 pasted into a real root terminal, on the stage of the server switch trial. Disposable GitHub machine only.
Real: the product's configuration tool, its image and token code, NB-300 to NB-302 and NB-304, sv-screen with a real sshd. Stand-ins: the three servers only sleep,
the database has a few small tables, and nb154(), point() and up() do what NB-154, NB-197 and NB-155 do."""
import base64, hashlib, json, os, re, subprocess, sys
from pathlib import Path
from cryptography.hazmat.primitives import hashes as H
from cryptography.hazmat.primitives.asymmetric import padding, rsa as R
stage = Path(__file__).with_name("switch_trial.py").read_text("utf8").replace("https://login.example", "https://login.trial.test/realms/saintvision")
exec(stage[:stage.index("S13 = dict(")]); exec(stage[stage.index("PAPER = put("):stage.index('bad("304 before NB-154"')] + stage[stage.index("def vol("):stage.index('nb154("founded-1", cut=True)')])
PROJECT, WANT = "prj_" + "0" * 25 + "1", None
sql(f"CREATE TABLE inv.projects(tenant_id uuid, project_id text); INSERT INTO inv.projects VALUES('{TENANT}','{PROJECT}')")
good("300", 300, "CONFIG_COPY_READY founded-1", STEP="make", ENV_FILE=ENV, SOURCE=S4); nb154("founded-1"); space(HOME / "founded-1/config", ("sv-api-founded-1", "sv-worker-founded-1"), 5); point("founded-1"); good("301", 301, "SERVER_ENV_READY founded-1")
good("302", 302, "SERVERS_STOPPED", GATE="closed", answers=["second %N"]); up(HOME / "founded-1/server.env", *WEB)

# the project exists, nothing is open yet: a new configuration that differs only by the observer
def values(out): return dict(PROJECT=PROJECT, DIR=value(out, "DIR"), API_VOLUME=value(out, "API_VOLUME"), WORKER_VOLUME=value(out, "WORKER_VOLUME"), DSN_FILE=value(out, "DSN_FILE"), IMAGE=value(out, "IMAGE"))
AGAIN = dict(STEP="again", ENV_FILE="auto", SOURCE="auto")
V = values(good("300 for the observer", 300, "CONFIG_COPY_READY founded-2", **AGAIN)); D = Path(V["DIR"]); had = (D / "api.json").read_bytes()
def no(label, want, **change): bad("307 " + label, 307, want, **{**V, **change})
no("wrong project", "PROJECT나 IMAGE를", PROJECT="prj_1"); no("wrong image", "PROJECT나 IMAGE를", IMAGE="sha256:1"); no("one name for both", "볼륨 이름이 다릅니다", WORKER_VOLUME=V["API_VOLUME"])
no("used volume", "이미 있는 볼륨입니다", API_VOLUME="sv-api-founded-1", WORKER_VOLUME="sv-worker-founded-1")
D.chmod(0o755); no("open folder", "DIR의 권한이나"); D.chmod(0o700); (D / "api.json").chmod(0o644); no("readable configuration", "만든 모양이 아닙니다"); (D / "api.json").chmod(0o600)
(D / ".api.json.new").write_text("someone else's"); no("a strange file", "지우거나 바꾸지 않았습니다: .api.json.new"); (D / ".api.json.new").unlink()
OLD = dict(DIR=str(HOME / "founded-1/config")); no("the folder before", "볼륨 이름이 그 폴더의 것이", **OLD); no("another place", "NB-300이 만든 폴더가 아닙니다", DIR=str(S4)); no("other volume names", "볼륨 이름이 그 폴더의 것이", API_VOLUME="sv-api-founded-9", WORKER_VOLUME="sv-worker-founded-9")
other = Path("/root/other.dsn"); put(other, (dsn := Path(V["DSN_FILE"]).read_bytes())[:-3] + b"xyz"); note = json.loads((D.parent / "record.json").read_bytes()); assert note["dsn"] == V["DSN_FILE"]
vols = lambda: sh("docker", "volume", "ls", "-q"); had_vols = vols(); no("another DSN file", "DSN_FILE이 NB-300이 낸 값과 다릅니다", DSN_FILE=other)
put(D.parent / "record.json", json.dumps(dict(note, dsn=None))); no("no DSN in the record, another file", "지금 observer가 쓰는 접속 파일과 다릅니다", DSN_FILE=other); other.chmod(0o644); no("no DSN in the record, a readable file", "root만 읽는 보통 파일이 아닙니다", DSN_FILE=other)
assert vols() == had_vols and (D / "api.json").read_bytes() == had; put(D.parent / "record.json", json.dumps(note)); SECRETS.append(dsn.decode().strip())
# the API stays as it is and one other server now uses other volumes. The volumes before are still there, and the DSN file is the one in them
live_env = HOME / "founded-1/server.env"; moved = Path("/root/moved.env"); text = live_env.read_text(); assert text.count("sv-worker-founded-1") == 1; put(moved, text.replace("sv-worker-founded-1", "elsewhere"))
for v, old in (("elsewhere", "sv-worker-founded-1"), ("elsewhere-observer", "sv-worker-founded-1-observer")): sh("docker", "volume", "create", v); sh("docker", "run", "--rm", "--user", "0", "-v", old + ":/a:ro", "-v", v + ":/b", "--entrypoint", "sh", "second-worker", "-c", "cp -a /a/. /b/")
vol("elsewhere-observer", "echo other > /c/runtime.dsn"); had_vols = vols()
for box in ("observer", "worker"):
    up(moved, box); at = [m["Name"] for m in info(box)["Mounts"] if m["Type"] == "volume"]; assert any(n.startswith("elsewhere") for n in at), at
    for noted in (None, V["DSN_FILE"]):
        put(D.parent / "record.json", json.dumps(dict(note, dsn=noted))); no(f"only the {box} moved, record {'without' if noted is None else 'with'} the DSN file", "서버가 바뀌었습니다")
        assert vols() == had_vols and (D / "api.json").read_bytes() == had
    up(live_env, box)
wrapper = Path("/usr/local/bin/docker"); was = wrapper.read_text(); before = tree()
put(wrapper, was.replace('case "$M:$1" in', 'case "$M:$1" in\n  noobserver:inspect) [ "${@: -1}" != saintvision-observer ] || { rm /root/docker-fails; exit 1; };;'), 0o755); fails("noobserver")
code, out = paste(307, **V); assert code and "읽지 못했습니다: observer의 볼륨" in out and "OBSERVER_" not in out and not Path("/root/docker-fails").exists(), out[-1500:]; put(wrapper, was, 0o755)
assert tree() == before and vols() == had_vols and (D / "api.json").read_bytes() == had; passed.append("307 observer not readable"); print("REFUSED 307 observer not readable", flush=True)
no("unknown project", "그 프로젝트가 없습니다", PROJECT=PROJECT[:-1] + "2")
sql("UPDATE inv.tenant_controls SET kill_switch=false"); no("open gate", "배정이 닫혀 있지 않습니다"); sql("UPDATE inv.tenant_controls SET kill_switch=true")
for name, make, table in (("lease", f"'{TENANT}','r1',NULL", "resource_leases"), ("delivery", f"'{TENANT}','n1','uncertain'", "execution_deliveries"), ("session", f"'{TENANT}','n1','running'", "execution_sessions"), ("run", f"'{TENANT}','running'", "runs")):
    sql(f"INSERT INTO inv.{table} VALUES({make})"); no("open " + name, "아직 도는 작업이 있습니다"); sql(f"DELETE FROM inv.{table}")
put(D / "api.json", json.dumps(dict(json.loads(had), business=False))); no("another difference", "지금 서버의 설정과 다릅니다"); put(D / "api.json", had)
sh("docker", "stop", "-t", "0", "saintvision-control-plane"); no("server off", "읽지 못했습니다: 지금 서버의 설정"); sh("docker", "start", "saintvision-control-plane")
KEYLINE = lambda key: "\n".join(re.findall(".{64}", base64.b64encode(key.public_key().public_numbers().n.to_bytes(384, "big")).decode())); pc5 = R.generate_private_key(65537, 3072)
put("/root/sv-observer-client/secret", (word := secrets.token_hex(16))); Path("/root/sv-observer-client").chmod(0o700); SECRETS.append(word)
CODE = lambda key: hashlib.sha256(base64.b64decode(key.replace("\n", ""))).hexdigest()[:12]
bad("306 before the server takes the account", 306, "받지 않습니다", KEY=KEYLINE(pc5), CODE=CODE(KEYLINE(pc5)))
# the product tool fails after the file was changed: a new copy, and the same again
wrapper = Path("/usr/local/bin/docker"); was = wrapper.read_text(); put(wrapper, was.replace('case "$M:$1" in', 'case "$M:$1" in\n  novolume:volume) [ "$2" != create ] || { rm /root/docker-fails; exit 1; };;'), 0o755)
before = tree(); fails("novolume"); code, out = paste(307, **V); assert code and "OBSERVER_CONFIG_READY" not in out and not Path("/root/docker-fails").exists(), out[-1500:]; passed.append("307 volume failed"); print("REFUSED 307 volume failed", flush=True)
assert {k for k, v in tree().items() if v[2] != before[k][2]} == {str(D / "api.json")}
BEFORE = V; V = values(good("300 after the failure", 300, "CONFIG_COPY_READY founded-3", **AGAIN)); D = Path(V["DIR"]); note = json.loads((D.parent / "record.json").read_bytes()); put(D.parent / "record.json", json.dumps(dict(note, dsn=None)))   # as NB-300 writes it when it finds no such file. The right file must still pass
before = tree(); assert "node_observer" not in (D / "api.json").read_text()
bad("307 an earlier copy of NB-300", 307, "마지막은 founded-3", **BEFORE)
out = good("307", 307, "OBSERVER_ACCEPTED[\\s\\S]*OBSERVER_CONFIG_READY", **V); WANT = dict(client_id="inv-node-observer", project_id=PROJECT)
one, two = json.loads(had), json.loads((D / "api.json").read_bytes()); assert two["identity"].pop("node_observer") == WANT and one == two and {k for k, v in tree().items() if v[2] != before[k][2]} == {str(D / "api.json")} and (D / "api.json").stat().st_mode & 0o7777 == 0o600 and state() == [True] * 3
passed.append("307 only one key added"); no("pasted again", "이미 있는 볼륨입니다")
shown("304 after 307", D, digest(POINT), 5); bad("301 before NB-197", 301, "중단: "); point("founded-3"); good("301 after 307", 301, "SERVER_ENV_READY founded-3"); good("302 after 307", 302, "SERVERS_STOPPED", GATE="closed", answers=["second %N"]); up(HOME / "founded-3/server.env", *WEB)
ask = "import json; from inv.identity import AccessTokens as A; i=json.load(open('/run/saintvision/api.json'))['identity']; print('TAKEN', A(**i) is not None, i['node_observer'])"
out = sh("docker", "exec", "saintvision-control-plane", "python", "-c", ask); assert "TAKEN True" in out and PROJECT in out, out; passed.append("the product takes the new configuration"); print("OK product", flush=True)
V = values(good("300 once more", 300, "CONFIG_COPY_READY founded-4", **AGAIN)); no("nothing to do", "할 일이 없습니다")

# the secret, sealed for one window of PC5
S = Path("/root/sv-observer-client/secret"); K = KEYLINE(pc5)
for name, key in (("seven lines", K[:-65]), ("even number", K[:-4] + "AAAA"), ("a small key", "\n".join(["A" * 64] * 8))): bad("306 " + name, 306, "중단: ", KEY=key, CODE=CODE(K))
for name, key, word12 in (("another key than the one on the screen of PC5", KEYLINE(R.generate_private_key(65537, 3072)), CODE(K)), ("a wrong word", K, "0" * 12), ("no word", K, "none")):
    code, seen = paste(306, KEY=key, CODE=word12); answer = seen; assert code and "중단: " in answer and not re.search(r"(?m)^[A-Za-z0-9+/=]{64}$", answer) and (name == "no word" or "아무것도 잠그지" in answer) and CODE(key) not in answer.replace(word12, ""), answer[-1500:]; passed.append("306 " + name); print("REFUSED 306", name, flush=True)
S.chmod(0o644); bad("306 readable secret", 306, "만든 모양이 아닙니다", KEY=K, CODE=CODE(K)); S.chmod(0o600); S.rename("/root/kept"); bad("306 no secret", 306, "비밀값 파일이 없습니다", KEY=K, CODE=CODE(K)); Path("/root/kept").rename(S)
out = good("306", 306, "SEALED 8", KEY=K, CODE=CODE(K)); rows = re.findall(r"(?m)^[A-Za-z0-9+/=]{64}$", out); assert len(rows) == 8
plain = json.loads(pc5.decrypt(base64.b64decode("".join(rows)), padding.OAEP(mgf=padding.MGF1(H.SHA256()), algorithm=H.SHA256(), label=None))); assert plain == dict(c="inv-node-observer", i="https://login.trial.test/realms/saintvision", p=PROJECT, s=word), sorted(plain); passed.append("306 opens only in that window")
assert all(re.fullmatch("[A-Za-z0-9+/]{64}", r) for r in rows), "PC5 reads lines of this form only"

# the way for the watch: the real tool, sshd and systemd
def run(text, ok=True):
    r = subprocess.run(["bash", "-c", text], stdin=subprocess.DEVNULL, capture_output=True, text=True); assert not ok or r.returncode == 0, text + r.stdout + r.stderr; return r.stdout + r.stderr
T = "/usr/local/sbin/sv-screen"; bad("335 no tool", 335, "설치되어 있지 않습니다", STEP="check", KEY="none")
run(f"chmod 755 /home; mkdir -p /run/sshd /etc/saintvision/sv-approval; echo node3 > /etc/saintvision/sv-approval/slot; install -m 0755 {Path(__file__).with_name('sv-screen')} {T}; systemctl enable --now ssh; for k in screen watch other; do ssh-keygen -q -t ed25519 -N '' -f /root/$k; done; {T} add 127.0.0.1 /root/screen.pub")
pub = lambda n: " ".join(Path(f"/root/{n}.pub").read_text().split()[:2]); now = lambda: run(T + " check", False)
bad("335 wrong word", 335, "STEP을 고칩니다", STEP="start", KEY="none"); bad("335 no key", 335, "공개 열쇠 한 줄", STEP="open", KEY="none"); bad("335 check while closed", 335, "열려 있지 않습니다", STEP="check", KEY="none")
bad("335 the key of the screen", 335, "관측 전용 열쇠가 아닙니다", STEP="open", KEY=pub("screen")); assert "SCREEN CLOSED" in now()
run(T + " on"); bad("335 screen open", 335, "먼저 off", STEP="open", KEY=pub("watch")); assert "SCREEN OPEN" in now(); held = Path("/run/sv-screen/window").read_text(); bad("335 close while the screen is open", 335, "화면용으로 열려 있습니다", STEP="close", KEY="none"); assert "SCREEN OPEN" in now() and Path("/run/sv-screen/window").read_text() == held; run(T + " off"); good("335 close when closed", 335, "SCREEN CLOSED\\s+WATCH_CLOSED", STEP="close", KEY="none")
good("335 open", 335, "WATCH_READY 남은 시간 15[56][0-9]분", STEP="open", KEY=pub("watch")); held = Path("/run/sv-screen/window").read_text()
good("335 open again keeps the time", 335, "WATCH_READY", STEP="open", KEY=pub("watch")); bad("335 another key", 335, "먼저 off", STEP="open", KEY=pub("other")); assert Path("/run/sv-screen/window").read_text() == held
good("335 check", 335, "WATCH_READY", STEP="check", KEY="none"); assert not list(Path("/tmp").glob("tmp.*/watch.pub")), "left-over file"
# a window opened an hour ago is too short for a watch that starts now. Only the numbers are moved
number, end, until = held.split()[:3]; short = int(end) - 3600; later = (datetime.datetime.strptime(until, "%Y%m%d%H%M%SZ") - datetime.timedelta(hours=1)).strftime("%Y%m%d%H%M%SZ")
live = Path("/run/sv-screen/authorized_keys"); Path("/run/sv-screen/window").write_text(f"{number} {short} {later} watch\n"); live.write_text(live.read_text().replace(until, later)); assert "WATCH OPEN" in now(), now()
bad("335 too little time left", 335, "분만 남아", STEP="check", KEY="none")
bad("335 close, wrong answer", 335, "실행하지 않았습니다", STEP="close", KEY="none", answers=["other %N"]); assert "WATCH OPEN" in now()
jobs = lambda: run("systemctl list-units --no-legend --plain 'sv-screen-close-*' | wc -l").strip()
out = good("335 close, the screen was opened while asked", 335, "SCREEN OPEN[\\s\\S]*새로 열린 다른 창[\\s\\S]*WATCH_CLOSED", STEP="close", KEY="none", answers=["sv-screen %N"], ask=lambda: run(f"{T} off; {T} on 1")); assert "SCREEN OPEN" in now() and jobs() == "1", now() + jobs(); run(T + " off")
good("335 open once more", 335, "WATCH_READY", STEP="open", KEY=pub("watch")); bad("335 close, another watch was opened while asked", 335, "새로 열린 다른 창", STEP="close", KEY="none", answers=["sv-screen %N"], ask=lambda: run(f"{T} off; {T} watch /root/watch.pub")); assert "WATCH OPEN" in now() and jobs() == "1"
good("335 close, it was closed while asked", 335, "SCREEN CLOSED\\s+WATCH_CLOSED", STEP="close", KEY="none", answers=["sv-screen %N"], ask=lambda: run(f"{T} off")); assert jobs() == "0", jobs(); good("335 open for the last time", 335, "WATCH_READY", STEP="open", KEY=pub("watch"))
good("335 close", 335, "SCREEN CLOSED\\s+WATCH_CLOSED", STEP="close", KEY="none", answers=["sv-screen %N"]); assert "SCREEN CLOSED" in now() and not list(Path("/run/sv-screen").iterdir()) and jobs() == "0", jobs()
print("SERVER_TRIAL_DONE", len(passed), flush=True)
