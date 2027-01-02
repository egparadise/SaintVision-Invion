"""The owner's departure window on a disposable machine with systemd. Root, throwaway values, product stand-ins.

usage: window_test.py CASE. Every case builds its own renewal of five nodes with node5 gone.
"""
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time

import pexpect

REPO = Path("/opt/saintvision/repo")
sys.path[:0] = [str(REPO / "fieldtrial"), str(REPO / "tools"), str(REPO / "deploy/lan")]
import departure_note as d

T = Path("/run/trial")
NAME, WORD = "trial_installation", "trial-word-5f1c"
STATE = Path("/etc/saintvision/trial-state")
IDS = {s: "nod_" + str(i) * 26 for i, s in enumerate(d.SLOTS, 1)}
GONE = IDS["node5"]
TOOL = str(REPO / "fieldtrial/departure_note.py")
STUB = '''"""Stand-in for the product. A module for the window and the command that it starts."""
import contextlib, fcntl, json, os, stat, sys, time
from pathlib import Path
T = Path("/run/trial")
def load(path): return json.loads((path / "private-state.json").read_bytes())
@contextlib.contextmanager
def leaf_writer(path):
    with open(path, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
class psycopg:
    class connect:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def rollback(self): (T / "rollback").touch()
        def execute(self, sql, args): self.name = args[0]; return self
        def fetchall(self):
            return [(int(p.name),) for p in (T / "sessions").iterdir()
                    if Path("/proc", p.name).exists() and p.read_text() == self.name]
if __name__ == "__main__":
    a = sys.argv[1:]
    at = lambda k: a[a.index(k) + 1]
    assert at("--installation-login") == "-" and stat.S_ISFIFO(os.fstat(0).st_mode)
    name, word = sys.stdin.read().splitlines()
    (T / "sessions" / str(os.getpid())).write_text(name)
    kind = a[2] if Path(a[0]).name != a[0] and "--state" == a[0] and a[2].startswith(("stage", "authorize")) else "permit" if "--node" in a else "fleet"
    with open(T / "calls", "a") as f: f.write(kind + "\\n")
    if (T / "environ").exists(): (T / "environ").write_bytes(Path("/proc/self/environ").read_bytes() + Path("/proc/self/cmdline").read_bytes())
    (T / "limits").write_text(Path("/proc/self/limits").read_text() + Path("/proc/self/cgroup").read_text())
    if word != "trial-word-5f1c" or (T / "deny").exists():
        sys.exit("secret detail of the database\\nlan command failed (ValueError)")
    state = Path(at("--state"))
    if kind.startswith("authorize"):
        assert "--check" in a and "--apply" not in a
        import hashlib
        print(json.dumps(dict(confirm=hashlib.sha256(Path(at("--departure"), "approval.json").read_bytes()).hexdigest(),
                              remaining=json.loads((T / "rest").read_text()), applied=False)))
    elif kind.startswith("stage"):
        if (T / "slow-before").exists(): time.sleep(60)
        p = state / "leaf-rotation-batch.json"
        j = json.loads(p.read_bytes())
        j["stagedNodeIds"] = sorted({*j["stagedNodeIds"], json.loads(Path(at("--node-receipt")).read_bytes())["nodeId"]})
        j["phase"] = "staged" if len(j["stagedNodeIds"]) == 5 else "staging"
        q = p.with_suffix(".part"); q.write_text(json.dumps(j)); q.chmod(0o600); q.replace(p)
        if (T / "slow-after").exists(): time.sleep(60)
        print("{}")
    else:
        if (T / "slow-before").exists(): time.sleep(60)
        print(json.dumps(dict(kind=kind, at=time.time(), node=at("--node") if kind == "permit" else None)))
'''
HISTORY = '''import json
from pathlib import Path
def history(conn, state):
    return {k: tuple(v) for k, v in json.loads(Path("/run/trial/ledger").read_text()).items()}
'''


def put(path, value, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_bytes(value if type(value) is bytes else value.encode() if type(value) is str else d.canonical(value))
    path.chmod(mode)


def ledger(**more):
    rest = [dict(nodeId=n) for n in IDS.values() if n != GONE]
    doc = dict(purpose=d.PURPOSES[0], batchSHA256=BATCH, tenant="t", epoch="e", remaining=rest)
    put(T / "ledger", json.dumps({GONE: [dict(doc, **more.get("doc", {})), more.get("sha", APPROVAL), more.get("closed")]}))


def build(staged=()):
    global BATCH, APPROVAL
    for p in (T / "sessions", d.HOME, d.PLANS, d.PROOFS, STATE, Path("/var/trial")):
        p.mkdir(parents=True, exist_ok=True, mode=0o700)
        p.chmod(0o700)
    put(d.NORMAL / "tools/lan_pilot.py", STUB, 0o644)
    put(d.NORMAL / "tools/node_fleet_preflight.py", STUB, 0o644)
    put(d.NORMAL / "tools/node_renewal_survivors.py", HISTORY, 0o644)
    put(d.CHECK, "import sys\nfrom pathlib import Path\nassert sys.argv[1] == 'departure'\nsys.exit(Path('/run/trial/expired').exists())\n", 0o644)
    bundle = STATE / "bundle"
    put(bundle / "batch.json", dict(nodes=[dict(nodeId=n) for n in IDS.values()]))
    BATCH = d.digest((bundle / "batch.json").read_bytes())
    put(STATE / "private-state.json", json.dumps(dict(tenantId="t", epoch="e", adminDSN="-", nodes=[
        dict(nodeId=n, credentialRevoked=n == GONE) for n in IDS.values()])))
    put(STATE / "leaf-rotation-batch.json", json.dumps(dict(batchDigest=BATCH, phase="staging", bundlePath=str(bundle),
                                                            stagedNodeIds=sorted(IDS[s] for s in staged))))
    put(d.TRUST / "layout-state", str(STATE))
    put(d.SCOPE, dict(nodes=IDS))
    put(STATE / "departure/approval.json", dict(purpose=d.PURPOSES[0], batchSHA256=BATCH, removedNodeId=GONE, tenant="t", epoch="e"))
    APPROVAL = d.digest((STATE / "departure/approval.json").read_bytes())
    put(STATE / "revoked", "[1]")
    put(T / "rest", json.dumps([n for n in IDS.values() if n != GONE]))
    ledger()
    put(d.PLANS / BATCH / "checked.json", b"{}")
    for s in d.SLOTS[:4]:
        put(d.PLANS / BATCH / "install" / s / "issue/accepted.json", dict(nodeId=IDS[s]))


def proofs(nonce):
    for s in d.SLOTS[:4]:
        put(d.PROOFS / nonce / (IDS[s] + ".json"), b"{}")


def tool(*words):
    return subprocess.run([sys.executable, "-B", TOOL, *words], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)


def note():
    done = tool("write", str(STATE / "departure"), str(STATE / "revoked"))
    assert done.returncode == 0, done.stdout + done.stderr


def window(most=None, idle=None, word=WORD, ready=True):
    """In a real terminal. With shorter times only for the tests of the two limits."""
    if most is None and idle is None:
        args = [TOOL, "serve"]
    else:
        code = (f"import sys; sys.path.insert(0, {str(REPO / 'fieldtrial')!r}); import departure_note as d; import os; os.umask(0o77); "
                f"d.MOST = {most or 3600}; d.IDLE = {idle or 900}; d.serve('inside')")
        args = ["-c", code]
    cmd = [sys.executable, "-B", *args]
    if most is not None or idle is not None:
        cmd = ["systemd-run", "--quiet", "--scope", "-p", "MemorySwapMax=0", "systemd-inhibit", "--what=sleep", "--mode=block", *cmd]
    w = pexpect.spawn(cmd[0], cmd[1:], encoding="utf-8", timeout=40)
    w.logfile_read = sys.stdout
    if w.expect(["설치 계정 이름", "중단: [^\r\n]*", pexpect.EOF]):
        assert not ready, "the window did not open"
        return w
    w.sendline(NAME)
    w.expect("설치 계정 암호")
    w.sendline(word)
    if ready:
        w.expect("DEPARTURE_WINDOW_OPEN")
    return w


def inner():
    found = subprocess.run(["pgrep", "-f", "^" + sys.executable + " -B .*serve.*inside"], capture_output=True, text=True).stdout.split()
    assert len(found) == 1, found
    return int(found[0])


def calls():
    return (T / "calls").read_text().split() if (T / "calls").exists() else []


def refused(call, text=""):
    before = calls()
    try:
        call()
    except (ValueError, OSError) as error:
        assert text in str(error), str(error)
        assert calls() == before, "a refused question reached the product"
        return
    raise AssertionError("accepted")


def raw(question, uid=None):
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(20)
        s.connect(str(d.RUN / "window"))
        s.sendall(question if type(question) is bytes else d.canonical(question))
        s.shutdown(socket.SHUT_WR)
        got = b""
        while part := s.recv(65536):
            got += part
    return json.loads(got) if got else None


def question(**more):
    return dict(dict(kind="permit", batch=BATCH, value="node1", receipt=None, number=os.urandom(16).hex(), at=time.time()), **more)


def receipt(slot):
    return d.digest((d.PLANS / BATCH / "install" / slot / "issue/accepted.json").read_bytes())


def log():
    return [json.loads(x) for x in (d.HOME / (BATCH + ".log")).read_bytes().splitlines()]


def secret_free():
    """The login is on no disk, in no argument list, no environment and no system log."""
    for top in ("/etc/saintvision", "/run/sv-departure", "/var/trial", "/opt/saintvision/repo/fieldtrial"):
        assert subprocess.run(["grep", "-rlaF", WORD, top], capture_output=True).returncode == 1, top
    assert WORD not in subprocess.run(["journalctl", "-q", "--no-pager", "--since", "-20min"], capture_output=True, text=True).stdout
    for p in Path("/proc").glob("[0-9]*"):
        for name in ("cmdline", "environ"):
            try:
                data = (p / name).read_bytes()
            except OSError:
                continue
            assert WORD.encode() not in data, (p, name)


def case_normal():
    refused(lambda: d.ask("permit", BATCH, "node1"), "NB-45b")
    note()
    note()          # the same again is the same
    refused(lambda: d.ask("permit", BATCH, "node1"), "NB-46w")
    assert tool("serve").returncode and tool("serve", "90").returncode and tool("serve", "inside").returncode
    w = window()
    held = json.loads(subprocess.run(["busctl", "--json=short", "call", "org.freedesktop.login1", "/org/freedesktop/login1",
                                      "org.freedesktop.login1.Manager", "ListInhibitors"], capture_output=True).stdout)["data"][0]
    assert any("sleep" in x[0] and x[1] == "sv-departure" and x[3] == "block" for x in held)
    (T / "environ").touch()
    nonce = "a" * 64
    refused(lambda: d.ask("fleet", BATCH, nonce))       # no observations yet
    proofs(nonce)
    first = d.ask("fleet", BATCH, nonce)
    assert d.ask("fleet", BATCH, nonce) == first and calls().count("fleet") == 1
    for n, slot in enumerate(d.SLOTS[:4], 1):
        grant = d.ask("permit", BATCH, slot)
        assert json.loads(grant)["node"] == IDS[slot]
        assert d.ask("permit", BATCH, slot) == grant and calls().count("permit") == n
        refused(lambda: d.ask("stage", BATCH, slot, "b" * 64))
        if n < 4:
            assert d.ask("stage", BATCH, slot, receipt(slot)) == b"{}\n"
            assert d.ask("stage", BATCH, slot, receipt(slot)) == b"{}" and calls().count("stage-leaf-rotation-batch") == n
            refused(lambda: d.ask("permit", BATCH, slot))
    assert WORD.encode() not in (T / "environ").read_bytes() and NAME.encode() not in (T / "environ").read_bytes()
    limits = (T / "limits").read_text()
    assert [x.split()[4:6] for x in limits.splitlines() if x.startswith("Max core file size")] == [["1", "1"]], limits
    line = [x for x in limits.splitlines() if x.startswith("0::")][0][3:]
    assert Path("/sys/fs/cgroup" + line + "/memory.swap.max").read_text().strip() == "0"
    secret_free()
    done = tool("stage", "node4", receipt("node4"))
    assert done.returncode == 0 and "STAGED node4" in done.stdout, done.stderr
    w.expect("DEPARTURE_WINDOW_CLOSED 남은 노드")
    w.expect(pexpect.EOF)
    assert NAME not in w.before and not (d.RUN / "window").exists()
    refused(lambda: d.ask("permit", BATCH, "node1"), "NB-46w")
    rows = log()
    assert [r["event"] for r in rows if r.get("kind") == "stage"] == ["begin", "done"] * 4 and rows[-1]["event"] == "close"
    assert set().union(*rows) <= {"number", "kind", "value", "receipt", "event", "at", "settled"}
    secret_free()
    assert tool("gone", BATCH).stdout.strip() == GONE and tool("gone", "c" * 64).stdout == ""


def case_questions():
    note()
    w = window()
    good = question()
    assert raw(good)["ok"] is True and raw(good)["ok"] is False, "a used number was accepted"
    n = calls()
    bad = [question(value="node2", at=time.time() - 26), question(value="node2", at=time.time() + 5), question(value="node5"),
           question(value="../../x"), question(value="node2", extra="x"), question(value="node2", batch="0" * 64),
           question(kind="sql", value="select 1"), question(kind="stage", value="node2"), question(kind="stage", value="node2", receipt="../x"),
           question(kind="commit", value="node2"), question(value=["node2"]), question(value="node2", at="1"), question(value="node2\n"),
           question(value="node2", number="x"), question(kind="fleet", value="/etc"), b"", b"{", b"x" * 3000]
    for q in bad:
        answer = raw(q)
        assert answer == dict(ok=False, out=""), (q, answer)
    assert calls() == n
    # Another account cannot reach the socket, and would be refused if it could.
    probe = ("import socket,sys; s=socket.socket(socket.AF_UNIX); s.connect('/run/sv-departure/window'); "
             "s.sendall(sys.stdin.buffer.read()); s.shutdown(1); print(s.recv(999).decode())")
    other = lambda: subprocess.run(["setpriv", "--reuid=65534", "--regid=65534", "--clear-groups", "/usr/bin/python3", "-c", probe],
                                   input=d.canonical(question(value="node2")), capture_output=True)
    assert b"PermissionError" in other().stderr
    d.RUN.chmod(0o711), (d.RUN / "window").chmod(0o666)
    assert json.loads(other().stdout)["ok"] is False
    d.RUN.chmod(0o700), (d.RUN / "window").chmod(0o600)
    assert calls() == n
    # What changed since the opening is seen before the next command.
    for path in ("expired", "deny"):
        (T / path).touch()
        assert raw(question(value="node2"))["ok"] is False
        (T / path).unlink()
        assert len(calls()) == len(n) + (path == "deny")
    n = calls()
    for change in (dict(sha="0" * 64), dict(closed={}), dict(doc=dict(epoch="other")), dict(doc=dict(remaining=[]))):
        ledger(**change)
        assert raw(question(value="node2"))["ok"] is False
    ledger()
    j = STATE / "leaf-rotation-batch.json"
    assert calls() == n and raw(question(value="node2"))["ok"] is True
    w.sendline("")
    w.expect("DEPARTURE_WINDOW_CLOSED 사용자가 닫음")
    w.expect(pexpect.EOF)
    shown = w.before
    assert "secret detail" not in shown
    # A number stays used after the window was opened again, and a permit that may be alive is not given twice.
    w = window()
    assert raw(dict(good, at=time.time()))["ok"] is False and raw(question())["ok"] is False
    j.write_text(j.read_text().replace('"staging"', '"switched"'))
    w.expect("중단: this renewal is no longer")
    w.expect(pexpect.EOF)


def killed(slow, text, staged):
    w = window()
    (T / slow).touch()
    before = len([c for c in calls() if c.startswith("stage")])
    client = subprocess.Popen([sys.executable, "-B", TOOL, "stage", "node1", receipt("node1")], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    until = time.time() + 20
    while len([c for c in calls() if c.startswith("stage")]) == before:
        assert time.time() < until and client.poll() is None, client.stderr.read()
        time.sleep(0.1)
    time.sleep(0.5)
    pid = inner()
    child, = subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True).stdout.split()
    os.kill(pid, signal.SIGKILL)
    out = client.communicate(timeout=20)
    assert client.returncode and "Open it again" in out[1], out
    time.sleep(0.5)
    assert not Path("/proc", child).exists(), "the product command outlived the window"
    (T / slow).unlink()
    w.expect(pexpect.EOF)
    assert log()[-1]["event"] == "begin"
    secret_free()
    w = window(ready=False)
    w.expect(text)
    w.expect("DEPARTURE_WINDOW_OPEN")
    last = [r for r in log() if r.get("settled")][-1]
    assert last["event"] == ("done" if staged else "not-done")
    assert (IDS["node1"] in json.loads((STATE / "leaf-rotation-batch.json").read_bytes())["stagedNodeIds"]) is staged
    assert tool("stage", "node1", receipt("node1")).returncode == 0
    assert len([c for c in calls() if c.startswith("stage")]) == before + 1 + (not staged)
    w.sendline("")
    w.expect("DEPARTURE_WINDOW_CLOSED")
    w.expect(pexpect.EOF)


def case_killed_before():
    note()
    killed("slow-before", "SETTLED stage node1 반영되지 않음", False)


def case_killed_after():
    note()
    killed("slow-after", "SETTLED stage node1 반영됨", True)


def case_limits():
    note()
    w = window(idle=8)
    began = time.time()
    assert raw(question())["ok"]
    while time.time() - began < 6:      # neither a refusal nor the same question again keeps it open
        raw(question(value="node5")), d.ask("permit", BATCH, "node1")
        time.sleep(1)
    w.expect("DEPARTURE_WINDOW_CLOSED 15분 동안")
    assert time.time() - began < 14
    w = window(most=22)
    (T / "slow-before").touch()         # a command that hangs ends with the window
    began = time.time()
    refused(lambda: d.ask("permit", BATCH, "node5"))
    try:
        d.ask("permit", BATCH, "node2")
    except ValueError as error:
        assert "refused this step" in str(error)
    else:
        raise AssertionError("a hanging command was answered")
    w.expect("the command was stopped at its time limit")
    w.expect("DEPARTURE_WINDOW_CLOSED 상한")
    assert time.time() - began < 24 and not list(p for p in (T / "sessions").iterdir() if Path("/proc", p.name).exists())
    (T / "slow-before").unlink()
    # A wrong login opens nothing.
    w = window(word="wrong", ready=False)
    w.expect("중단: the product refused the login")
    assert not (d.RUN / "window").exists()


def case_dump():
    """A crash of the window leaves no copy of its memory, neither as a file nor through a helper."""
    note()
    helper = Path("/opt/trial-core")
    helper.write_text("#!/bin/sh\ncat > /var/trial/core-$1\n")
    helper.chmod(0o755)
    kept = Path("/proc/sys/kernel/core_pattern").read_text()
    try:
        for pattern in ("|/opt/trial-core %p", "/var/trial/file-%p"):
            Path("/proc/sys/kernel/core_pattern").write_text(pattern)
            plain = subprocess.Popen(["bash", "-c", "ulimit -c unlimited; exec sleep 60"])
            time.sleep(0.5)
            plain.send_signal(signal.SIGSEGV)
            plain.wait()
            time.sleep(1)
            assert list(Path("/var/trial").glob(f"*{plain.pid}")), "the control process left no dump"
            w = window()
            pid = inner()
            os.kill(pid, signal.SIGSEGV)
            w.expect(pexpect.EOF)
            time.sleep(1)
            assert not Path("/proc", str(pid)).exists() and not list(Path("/var/trial").glob(f"*{pid}*")), "the window was dumped"
    finally:
        Path("/proc/sys/kernel/core_pattern").write_text(kept)
    secret_free()
    # Without the group that forbids swap, or without the block against sleep, nothing is asked.
    for cmd, text in ((["systemd-inhibit", "--what=sleep", "--mode=block"], "swapped"),
                      (["systemd-run", "--quiet", "--scope", "-p", "MemorySwapMax=0"], "sleep is not blocked")):
        w = pexpect.spawn(cmd[0], [*cmd[1:], sys.executable, "-B", TOOL, "serve", "inside"], encoding="utf-8", timeout=30)
        assert w.expect(["설치 계정", text]) == 1
        w.expect(pexpect.EOF)


def case_notes():
    """No note, an early note, another renewal's note, a damaged or open note: always a stop."""
    ledger(sha="0" * 64)
    assert tool("write", str(STATE / "departure"), str(STATE / "revoked")).returncode, "noted before the ledger held it"
    assert not list(d.HOME.glob("*.json"))
    ledger()
    note()
    path = d.HOME / (BATCH + ".json")
    good = path.read_bytes()
    doc = json.loads(good)
    for raw_ in (b"", good[:-9], good + b"\n", d.canonical(dict(doc, batch="0" * 64)), d.canonical(dict(doc, node=IDS["node1"])),
                 d.canonical(dict(doc, approval="0" * 64)), d.canonical({k: v for k, v in doc.items() if k != "epoch"})):
        path.write_bytes(raw_)
        refused(lambda: d.departed(BATCH))
    path.write_bytes(good)
    for change in (lambda: path.chmod(0o644), lambda: os.chown(path, 65534, 0)):
        change()
        refused(lambda: d.departed(BATCH))
        os.chown(path, 0, 0), path.chmod(0o600)
    assert d.departed(BATCH) == doc
    refused(lambda: d.departed("0" * 64), "another renewal")
    state = STATE / "private-state.json"
    now = state.read_text()
    state.write_text(now.replace("true", "false"))      # a note, but nobody was revoked
    refused(lambda: d.departed(BATCH))
    path.unlink()
    assert d.departed(BATCH) is None                    # the ordinary renewal of five
    state.write_text(now)
    refused(lambda: d.departed(BATCH), "NB-45b")


if __name__ == "__main__":
    os.umask(0o077)
    name = sys.argv[1]
    build()
    globals()["case_" + name]()
    print("\nWINDOW PASS", name)
