"""NB-406 pasted into a real Windows PowerShell 5.1 window. Disposable GitHub machine, administrator.
Real: ssh.exe with the pinned key to an sshd that goes away and comes back. Stand-ins: that sshd is on this machine, and the line of sv-read boundary is prepared. No machine is restarted.
The two limits are shortened only in the cases that wait for them to run out."""
import json, os, re, shutil, subprocess as sp, sys, time, uuid
from pathlib import Path
from winwindow import Window
assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted"
HERE, PY, IP = Path(__file__).resolve().parent, sys.executable, "10.99.0.1"; NODE = "nod_" + "1" * 26; count = 0
def ps(text): r = sp.run(["powershell.exe", "-NoProfile", "-Command", "$ErrorActionPreference='Stop'; " + text], capture_output=True, text=True, errors="replace"); assert r.returncode == 0, text + r.stdout + r.stderr; return r.stdout.strip()
for d in ("C:/keys", "C:/trial", os.environ["ProgramData"] + "/ssh"): Path(d).mkdir(exist_ok=True)
ps("New-LocalUser sv-read -Password (ConvertTo-SecureString ('Aa1!' + [guid]::NewGuid()) -AsPlainText -Force) | Out-Null; if (-not (Test-Path $env:SystemRoot\\System32\\OpenSSH\\sshd.exe)) { Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0 | Out-Null }; " + f"& '{HERE}\\win_address.ps1' {IP}")
for k in ("read", "other"): sp.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", "C:/keys/" + k], check=True)
shutil.copy("C:/keys/read.pub", "C:/keys/sv-read")
Path("C:/trial/say.py").write_text('''import json, sys
row = json.load(open("C:/trial/row.json"))
import time; time.sleep(row.pop("hold", 0))
if row.pop("fail", None): print("boundary unavailable: no capture", file=sys.stderr); sys.exit(1)
print(json.dumps(row, sort_keys=True))
''')
ago = lambda s: time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - s)) + ".123456789Z"
OLD = str(uuid.uuid4())
def say(boot=OLD, started=3600, at=0, **kw):
    row = dict(node=NODE, tenant="11111111-1111-4111-8111-111111111111", epoch="22222222-2222-4222-8222-222222222222", boot=boot, container="a" * 64, started=ago(started), certificate="c" * 64, policy="d" * 64, at=ago(at)); row.update(kw)
    t = Path("C:/trial/row.new"); t.write_text(json.dumps(row)); t.replace("C:/trial/row.json")
say(); Path(os.environ["ProgramData"], "ssh/sshd_config").write_text("AuthorizedKeysFile C:/keys/%u\nStrictModes no\nPasswordAuthentication no\nMatch User sv-read\n  ForceCommand " + PY.replace("\\", "/") + " -I C:/trial/say.py\n")
up, down = lambda: ps("Start-Service sshd"), lambda: ps("Stop-Service sshd -Force"); ps("Restart-Service sshd -Force")
root = Path(os.environ["USERPROFILE"], "SaintVisionIssuance"); keep = root / "restart"; root.mkdir(); (root / "relay.json").write_text(json.dumps(dict(nodes=dict(node1=NODE)))); (root / "relay-hosts.json").write_text(json.dumps(dict(hosts=dict(node1=dict(host=IP)))))
host = " ".join(Path(os.environ["ProgramData"], "ssh/ssh_host_ed25519_key.pub").read_text().split()[:2]); pin = root / "node1.known"; pin.write_text(f"node1 {host}\n"); wrong = "node1 " + " ".join(Path("C:/keys/other.pub").read_text().split()[:2]) + "\n"
BLOCK = (HERE / "founding_blocks/NB-406.ps1").read_text("utf-8"); W = Window(); holes = re.findall(r"= ('<[^']*>')", BLOCK); assert len(holes) == 2, holes
LIMITS = "$sshLimit = 900; $nodeLimit = 300"; SHORT = [(LIMITS, "$sshLimit = 45; $nodeLimit = 15")]
saved = lambda: {p.name: p.read_bytes() for p in keep.iterdir()} if keep.exists() else {}
def run(label, fine, wants, step, key="C:\\keys\\read", do=None, short=False, never=()):
    global count; was = saved()
    def act(w, at): w.until("기다리는 중", 60, at); do()
    ok, out = W.paste(BLOCK, list(zip(holes, (f"'{step}'", f"'{key}'"))) + (short if isinstance(short, list) else SHORT if short else []), act if do else None, 300); shown = [l for l in out.split("\n") if not l.startswith((">>", "PS "))]; text = "\n".join(shown)
    if ok != fine or not all(re.search(w, text) for w in wants) or any(re.search(n, text) for n in never) or not fine and saved() != was: print("FAIL", label, ok, text[-2500:], flush=True); raw("after failure"); sys.exit(1)
    count += 1; print("OK" if fine else "REFUSED", label, flush=True); return text
T = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ"; B1, B2, SEEN = rf"(?m)^CHECK1_SSH_BACK 본시각 {T}", rf"(?m)^CHECK2_NODE_BACK 켜진시각 {T} 본시각 {T}", "(?m)^PC1_RESTART_SEEN"; B3 = (B2, SEEN)
def before(): time.sleep(1.1); say(); run("before", True, [rf"(?m)^PC1_BEFORE 본시각 {T}"], "before")
def raw(label):
    t = time.monotonic(); q = sp.run(["C:/Windows/System32/OpenSSH/ssh.exe", "-F", "none", "-n", "-v", "-i", "C:/keys/read", "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "HostKeyAlgorithms=ssh-ed25519", "-o", "HostKeyAlias=node1", "-o", f"UserKnownHostsFile={pin.as_posix()}", f"sv-read@{IP}", "boundary"], capture_output=True, text=True, errors="replace")
    print("RAW", label, "exit", q.returncode, f"{time.monotonic() - t:.1f}s", "lines", len(q.stdout.splitlines()), flush=True)
    if q.returncode: print(q.stderr[-1500:], flush=True)
ps("$PSVersionTable.PSVersion"); raw("first"); raw("second")
run("wrong word", False, ["빈칸과"], "start"); run("no key file", False, ["빈칸과"], "before", "C:\\keys\\none"); run("wait before before", False, ["before를 먼저"], "wait"); run("before with a key that is not accepted", False, ["읽지 못했습니다"], "before", "C:\\keys\\other")
pin.write_text(wrong); run("before with another host key", False, ["접속 지문이 다릅니다"], "before"); pin.write_text(f"node1 {host}\n"); say(node="nod_" + "9" * 26); run("before with another node", False, ["그 자리의 노드 것이"], "before"); say(fail=1); run("before while the node is off", False, ["읽지 못했습니다"], "before")
before()
def restart(): time.sleep(6); down(); time.sleep(12); say(fail=1); up(); time.sleep(14); say(str(uuid.uuid4()), -1, -2)
text = run("restart: ssh first, the node later", True, [B1, *B3], "wait", do=restart); assert text.index("CHECK1_SSH_BACK") < text.index("CHECK2_NODE_BACK") and len([n for n in saved() if n.startswith("after-")]) == 1
run("wait a second time", False, ["이미 확인을 마친"], "wait")
before(); say(str(uuid.uuid4()), -1, -2); run("the node is back before wait looks", True, [B1, *B3], "wait")
before(); run("ssh does not come back", False, [rf"(?m)^CHECK1_SSH_NOT_BACK 본시각 {T} (답이 없거나|정한 시간 안에)", "확인하지 못했습니다"], "wait", do=down, short=True, never=[B1, *B3]); up()
before(); run("never restarted", False, [rf"(?m)^PC1_NOT_RESTARTED 본시각 {T}"], "wait", short=True, never=[B1, *B3])
before()
def no_node(): down(); time.sleep(12); say(fail=1); up()
run("the node does not come back", False, [rf"(?m)^CHECK1_SSH_UNCONFIRMED {T}", rf"(?m)^CHECK2_NODE_UNCONFIRMED 본시각 {T}", "꺼졌다는 뜻은 아닙니다"], "wait", do=no_node, short=True, never=[B1, *B3])
NOT = [rf"(?m)^CHECK1_SSH_NOT_BACK 본시각 {T}"]
before(); run("only a failed answer, never away", False, NOT, "wait", do=lambda: say(fail=1), short=True, never=[B1, *B3])
before()
def blip(): down(); time.sleep(12); up(); time.sleep(8); say(fail=1)
run("a short break before the restart is not a restart", False, NOT, "wait", do=blip, short=True, never=[B1, *B3])
before()
def false_back(): down(); time.sleep(12); say(fail=1); up(); time.sleep(8); say()
run("a break, a failed answer, then the same boot", False, ["(?m)^앞의 접속은 다시 시작하기 전이었습니다", rf"(?m)^PC1_NOT_RESTARTED 본시각 {T}"], "wait", do=false_back, short=[(LIMITS, "$sshLimit = 50; $nodeLimit = 40")], never=[B1, *B3])
before()
def false_then_real(): false_back(); time.sleep(7); restart()
text = run("the same, then a real restart", True, ["(?m)^앞의 접속은", B1, *B3], "wait", do=false_then_real); assert int(re.search(r"wait를 붙이고 (\d+)초", text)[1]) > 40, text
CUT = "(?m)^앞의 접속이 끊겼거나"; took = lambda text: int(re.search(r"wait를 붙이고 (\d+)초", text)[1])
def gap(wait): down(); time.sleep(12); say(fail=1); up(); time.sleep(12); down(); time.sleep(wait); say(str(uuid.uuid4()), -1, -2); up()
before(); run("connected, cut again, the new boot answers after the limit", False, [CUT, *NOT], "wait", do=lambda: gap(40), short=[(LIMITS, "$sshLimit = 45; $nodeLimit = 300")], never=[B1, *B3])
before(); text = run("connected, cut again, the new boot answers in time", True, [CUT, B1, *B3], "wait", do=lambda: gap(15)); assert took(text) >= 36, text
def silent(): down(); time.sleep(12); say(fail=1); up(); time.sleep(8); say(fail=1, hold=90); time.sleep(70); say(str(uuid.uuid4()), -1, -2)
before(); text = run("connected, then one answer never ends", True, [CUT, B1, *B3], "wait", do=silent); assert took(text) >= 75, text
before(); start = time.monotonic(); run("the first new answer comes after the limit", False, NOT, "wait", do=lambda: say(str(uuid.uuid4()), -1, -2, hold=40), short=[(LIMITS, "$sshLimit = 20; $nodeLimit = 300")], never=[B1, *B3]); assert time.monotonic() - start < 40
before()
def late_node(): down(); time.sleep(12); say(fail=1); up(); time.sleep(8); say(str(uuid.uuid4()), -1, -2, hold=40)
start = time.monotonic(); run("the node answers after its limit", False, [rf"(?m)^CHECK1_SSH_UNCONFIRMED {T}", "(?m)^CHECK2_NODE_UNCONFIRMED"], "wait", do=late_node, short=[(LIMITS, "$sshLimit = 300; $nodeLimit = 20")], never=[B1, *B3]); assert time.monotonic() - start < 70
for k in ("container", "certificate", "policy"): before(); say(str(uuid.uuid4()), -1, -2, **{k: "e" * 64}); run("another " + k, False, ["앞과 다릅니다: " + k], "wait", never=B3)
before(); say(str(uuid.uuid4()), 3600); run("the node is older than the restart", False, ["켜진 것이 아닙니다"], "wait", never=B3)
before(); run("another machine answers", False, ["접속 지문이 다릅니다"], "wait", do=lambda: pin.write_text(wrong), never=[B1, *B3]); pin.write_text(f"node1 {host}\n")
old = max(keep.glob("before-*")); old.rename(keep / "before-20200101T000000Z.json"); [p.unlink() for p in keep.glob("before-*") if "20200101" not in p.name]; run("before is too old", False, ["30분보다"], "wait")
print("RESTART_TRIAL_DONE", count, flush=True)
