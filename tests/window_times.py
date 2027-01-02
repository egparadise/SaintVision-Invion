"""Disposable hosted trial. The owner's real departure window over the real product: how long a first permit's last sample
keeps its database locks, and what the operator's stop sees meanwhile.

Real: the window, its login pipe, the packaged measurement, the database, the stop and its approval. Stand-ins: one host, test
logins, and the check of the signed confirmation's hours (its own trial covers that).
"""
import json
import os
from pathlib import Path
import shutil
import secrets
import signal
import subprocess as sp
import sys
import threading
import time
from uuid import uuid4

import pexpect
import psycopg

import single_operator_db as auth
from inv.approvals import Principal
from inv.containment import Containment
from inv.containment_approvals import ControlApprovals
from inv.db import Database
from node_departure_receipt import canonical
from node_transition_approval import TRUST, digest

ROOT = Path(__file__).resolve().parents[1]
OPT, ETC = Path("/opt/saintvision"), Path("/etc/saintvision")
PY, TOOL = OPT / "venv/bin/python", OPT / "repo/fieldtrial/departure_note.py"
M, F, C = b'"measure"\n', b'"final"\n', b'"close"\n'
SLOTS = ("node1", "node2", "node3", "node4", "node5")


def say(*words):
    print("WINDOW TIME", *words, flush=True)


def put(path, raw, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_bytes(raw)
    path.chmod(mode)


def place(linux, cycle, commits):
    """What the field has on PC3 when the window is opened after the switch."""
    sp.run("setfacl -b -k /opt; chown root:root / /opt /etc /usr /usr/local /usr/local/sbin /run; chmod 755 / /opt /etc /usr /usr/local /usr/local/sbin /run",
           shell=True, check=True)
    for name in ("tools", "deploy/lan", "services/control-plane/src", "src", "contracts/proposed/fleet5-node-ca-r3", "fieldtrial"):
        shutil.copytree(ROOT / name, OPT / "repo" / name, dirs_exist_ok=True)
    shutil.copytree(cycle.pilot.parents[1], OPT / "normal", dirs_exist_ok=True)
    sp.run(["chown", "-R", "root:root", str(OPT)], check=True)
    sp.run(["chmod", "-R", "go-w", str(OPT)], check=True)
    assert sp.run([str(PY), "-c", "import inv"], cwd="/", env={}, capture_output=True).returncode, "the field's environment does not have inv"
    batch = digest((cycle.bundle / "batch.json").read_bytes())
    if (TRUST / "layout-state").exists():
        assert (TRUST / "layout-state").read_text().strip() == str(cycle.state)
    else:
        put(TRUST / "layout-state", str(cycle.state).encode())
    put(ETC / "sv-approval/scope.json", canonical(dict(nodes={s: linux.ids[s] for s in SLOTS})))
    put(Path("/usr/local/sbin/sv-renewal-approval"), b"raise SystemExit(0)\n", 0o755)
    (ETC / "s14" / batch).mkdir(parents=True, mode=0o700, exist_ok=True)
    for path in Path(commits).glob("*.json"):
        put(ETC / "s14-files" / batch / "commits" / path.name, path.read_bytes())
    for path in (ETC / "s14-files", ETC / "s14-files" / batch, ETC / "s14", ETC / "sv-approval"):
        path.chmod(0o700)
    folder, registry = cycle.departure_options[1], cycle.departure_options[3]
    done = sp.run([str(PY), "-B", str(TOOL), "write", str(folder), str(registry)], cwd="/", env={"PATH": "/usr/bin:/bin"}, capture_output=True, text=True)
    assert done.returncode == 0 and "DEPARTURE_NOTED" in done.stdout, done.stdout[-200:] + done.stderr[-300:]


def opened(login):
    w = pexpect.spawn(str(PY), ["-B", str(TOOL), "serve"], encoding="utf-8", timeout=60, cwd="/", env={"PATH": "/usr/bin:/bin", "TERM": "dumb", "LANG": "C.UTF-8"})
    said = w.expect(["설치 계정 이름", "중단: [^\r\n]*", pexpect.EOF])
    assert said == 0, w.after if said == 1 else w.before[-300:]
    w.sendline(login[0])
    w.expect("설치 계정 암호")
    w.sendline(login[1])
    said = w.expect(["DEPARTURE_WINDOW_OPEN", "중단: [^\r\n]*", pexpect.EOF])
    assert said == 0, w.after if said == 1 else w.before[-300:]
    return w


class Signer:
    """The forced command, as the signer's machine holds it."""

    def __init__(self, scope):
        self.p = sp.Popen([str(PY), "-B", str(TOOL), "measure"], stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.DEVNULL, cwd="/", env={"PATH": "/usr/bin:/bin"})
        self.say(canonical(scope) + b"\n")

    def say(self, raw):
        self.p.stdin.write(raw)
        self.p.stdin.flush()

    def sample(self, word):
        self.say(word)
        line = self.p.stdout.readline()
        assert line, "no sample"
        return json.loads(line)

    def done(self):
        try:
            self.p.stdin.close()
        except OSError:
            pass
        self.p.wait(30)


def windows():
    out = sp.run(["pgrep", "-f", "^" + str(PY) + " -B .*serve inside"], capture_output=True, text=True).stdout.split()
    assert len(out) == 1, out
    return int(out[0])


def measure_all(linux, cycle, commits, scope):
    r = linux.r
    place(linux, cycle, commits)
    login = Path(cycle.departure_login[1]).read_text().splitlines()
    db = Database(r.runtime, recovery_epoch=r.epoch)
    actor = Principal(r.tenant, r.jwt.subject("requester"))
    ops, approvals = Containment(db), ControlApprovals(db)
    word = secrets.token_hex(16)            # the window accepts no second session of its own login
    with psycopg.connect(r.owner, autocommit=True) as conn:
        conn.execute("DROP ROLE IF EXISTS window_probe")
        conn.execute("CREATE ROLE window_probe SUPERUSER LOGIN PASSWORD '" + word + "'")
    probe = psycopg.connect(r.owner, user="window_probe", password=word, autocommit=True)
    probe.execute("SELECT set_config('inv.tenant_id',%s,false)", (r.tenant,))
    node = scope["node"]

    def held():
        try:
            with probe.transaction():
                probe.execute("SELECT 1 FROM inv.tenant_controls WHERE tenant_id=%s FOR UPDATE NOWAIT", (r.tenant,))
                probe.execute("SELECT 1 FROM inv.nodes WHERE tenant_id=%s AND node_id=%s FOR UPDATE NOWAIT", (r.tenant, node))
            return False
        except psycopg.errors.LockNotAvailable:
            return True

    def free(since):
        while held():
            assert time.monotonic() - since < 30, "locks are kept"
            time.sleep(0.01)
        return time.monotonic() - since

    def stop_ready():
        body = dict(expectedVersion=ops.get(actor)["version"], reasonCode="incident")
        ref = approvals.propose(actor, dict(body, operation="kill", nodeId=None), str(uuid4()))
        assert approvals.decide(actor, ref["approvalId"], dict(decision="protective", contentDigest=ref["contentDigest"]), str(uuid4()))["status"] == "approved"
        key = str(uuid4())
        return lambda: ops.change(actor, "kill", dict(body, approvalId=ref["approvalId"]), key)

    def stop(call, since):
        """The operator's stop, repeated at once when the database says busy. Returns seconds and refusals."""
        refused = []
        while True:
            try:
                result = call()
                assert result["control"]["killSwitchActive"]
                return time.monotonic() - since, refused
            except psycopg.Error as error:
                refused.append(type(error).__name__)
            except Exception as error:
                refused.append(getattr(error, "code", type(error).__name__))
            assert time.monotonic() - since < 30 and len(refused) < 200, refused[-3:]
            time.sleep(0.05)

    def ending(how, s, w):
        if how == "close":
            s.say(C)
        elif how == "cut":              # the line to the signer's machine is lost
            s.p.kill()
        elif how == "part":
            s.say(b'"cl')
        elif how == "late":
            time.sleep(1.5)
            s.say(C)
        elif how == "window":           # the owner's window is killed
            os.kill(windows(), signal.SIGKILL)
        elif how == "enter":
            w.sendline("")
        else:
            assert how == "silent"

    assert not held()
    w = opened(login)
    try:
        t = time.monotonic()
        stop(stop_ready(), t)
        say("stop alone", round(time.monotonic() - t, 3))
        # Between two ordinary samples nothing is held.
        s = Signer(scope)
        s.sample(M)
        time.sleep(0.2)
        assert not held(), "an ordinary sample keeps its locks"
        say("ordinary sample keeps no lock")
        s.say(C)
        s.done()
        for how in ("close", "late", "silent", "part", "cut", "enter", "window"):
            for stopping in (False, True):
                for turn in range(3):
                    call = stop_ready() if stopping else None
                    s = Signer(scope)
                    s.sample(M)
                    s.sample(F)
                    began = time.monotonic()
                    was = held()
                    got = {}
                    if stopping:
                        th = threading.Thread(target=lambda: got.update(stop=stop(call, began)))
                        th.start()
                    ending(how, s, w)
                    lock = free(began) if not stopping else None
                    if stopping:
                        th.join(40)
                        assert "stop" in got, "the stop did not end"
                        say(how, turn, "held", was, "stop done", round(got["stop"][0], 3), "refused first", len(got["stop"][1]), sorted(set(got["stop"][1])))
                    else:
                        say(how, turn, "held", was, "locks free", round(lock, 3))
                    s.done()
                    if how in ("window", "enter"):
                        w.expect(pexpect.EOF)
                        w = opened(login)
        # Many samples while the operator stops again and again.
        quit_, times = threading.Event(), []

        def again():
            while not quit_.is_set():
                call, t = stop_ready_patient(), time.monotonic()
                times.append(stop(call, t))

        def stop_ready_patient():
            while True:
                try:
                    return stop_ready()
                except Exception:
                    time.sleep(0.05)
        th = threading.Thread(target=again)
        th.start()
        good = bad = 0
        for _ in range(10):
            s = Signer(scope)
            try:
                for _ in range(3):
                    s.sample(M)
                s.sample(F)
                s.say(C)
                good += 1
            except (AssertionError, BrokenPipeError):
                bad += 1
            s.done()
        quit_.set()
        th.join(40)
        say("measured with stops in between", good, "refused", bad, "stops", len(times), "slowest", round(max(t for t, _ in times), 3),
            "refused first", sum(len(x) for _, x in times))
        w.sendline("")
        w.expect("DEPARTURE_WINDOW_CLOSED")
        w.expect(pexpect.EOF)
        assert not held() and not list(Path("/run/sv-departure").glob("*w"))
        say("DONE")
    finally:
        log = ETC / "renewal-departure"
        for path in log.glob("*.log"):
            rows = [json.loads(x) for x in path.read_bytes().splitlines() if x != b"{}"]
            say("record", {k: sum(x["event"] == k for x in rows) for k in ("begin", "done", "refused", "open", "close")},
                sorted({x["why"] for x in rows if x.get("why")}))
        if w.isalive():
            w.close(force=True)
