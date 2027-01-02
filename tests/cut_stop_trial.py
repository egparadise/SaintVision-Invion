"""The checked stop of one cut closing, with the real node, container, database and permit. One host stands in for five."""
import json
from pathlib import Path
import shutil
import subprocess as sp
import sys
import time

from install_departure import read, say
from node_departure_receipt import canonical
from node_transition_approval import TRUST, digest

ROOT, OPT, ETC = Path(__file__).resolve().parents[1], Path("/opt/saintvision"), Path("/etc/saintvision")
TOOL = OPT / "repo/fieldtrial/cut_stop.py"
ENV = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "PYTHONUTF8": "1"}


def place(linux, cycle):
    if TOOL.exists():
        return
    sp.run("setfacl -b -k /opt; chown root:root / /opt /etc; chmod 755 / /opt /etc", shell=True, check=True)
    for name in ("tools", "deploy/lan", "services/control-plane/src", "src", "contracts/proposed/fleet5-node-ca-r3", "contracts/proposed/fleet5-node-ca-founding", "fieldtrial"):
        shutil.copytree(ROOT / name, OPT / "repo" / name, dirs_exist_ok=True)
    shutil.copytree(cycle.pilot.parents[1], OPT / "normal", dirs_exist_ok=True)
    sp.run(["chown", "-R", "root:root", str(OPT)], check=True)
    sp.run(["chmod", "-R", "go-w", str(OPT)], check=True)
    for path, raw in ((TRUST / "layout-state", str(cycle.state).encode()), (ETC / "sv-approval/scope.json", canonical(dict(nodes=linux.ids)))):
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.write_bytes(raw)
        path.chmod(0o600)


def login(dsn):
    from psycopg.conninfo import conninfo_to_dict
    at = conninfo_to_dict(dsn)
    return at["user"] + "\n" + (at.get("password") or "none") + "\n"


def tool(*args, typed=""):
    done = sp.run([sys.executable, "-B", str(TOOL), *map(str, args)], input=typed, capture_output=True, text=True, cwd="/", env=ENV, timeout=150)
    return done.returncode, (done.stdout + done.stderr).strip().splitlines()[-1:]


def allowed(linux, cycle, slot):
    place(linux, cycle)
    batch = digest((cycle.bundle / "batch.json").read_bytes())
    owner, own = login(linux.r.owner), login(json.loads((cycle.state / "private-state.json").read_text())["adminDSN"])
    assert owner != own
    for name, args, typed in (("another renewal", ("0" * 64, slot), owner), ("no slot", (batch, "node9"), owner),
                              ("no login", (batch, slot), ""), ("the server's own login", (batch, slot), own)):
        code, out = tool("server", *args, typed=typed)
        assert code and "CUT_STOP_ALLOWED" not in str(out), name
    import field_paste
    out = [field_paste.allowed(batch, slot, owner)]
    assert out[0].startswith("CUT_STOP_ALLOWED " + slot), out
    say("CUT_STOP server agrees", slot)
    return out[0]


def arguments(cycle, node, more):
    at = lambda key: more[more.index(key) + 1]
    bundle = cycle.bundle / "nodes" / node
    return [cycle.workers[node], bundle, cycle.bundle / "batch.json", at("--commit-receipt"), at("--first-release"), at("--first-release-signature")]


def never(linux, cycle, slot, more, why, running):
    """A state in which nobody may stop the node."""
    line = allowed(linux, cycle, slot)
    code, out = tool("node", slot, line, *arguments(cycle, linux.ids[slot], more))
    assert code and why in str(out) and running(slot), out
    say("CUT_STOP refused", slot, why)


def patched(change, *args):
    """The same tool with one thing in it replaced."""
    code = ("import sys; sys.path.insert(0,sys.argv[1]); import cut_stop as t, time as real\n" + change + "\nt.main(*sys.argv[2:])")
    done = sp.run([sys.executable, "-B", "-c", code, str(TOOL.parent), *map(str, args)], capture_output=True, text=True, cwd="/", env=ENV, timeout=150)
    return done.returncode, (done.stdout + done.stderr).strip().splitlines()[-1:]


LATE = """
class Clock:
    asked = 0
    sleep = staticmethod(real.sleep)
    def time(self):
        self.asked += 1
        return real.time() + (121 if self.asked == 3 else 0)
t.time = Clock()
"""
BLIND = """
t.modules()
import node_fixed_host as host, node_fixed_runtime as runtime
now, act = [host.inspect_target], runtime.docker_action
def blind(*a, **k):
    raise ValueError("no answer")
def stop(*a):
    act(*a)
    now[0] = blind
runtime.docker_action = stop
host.inspect_target = lambda *a, **k: now[0](*a, **k)
"""


# The stop itself is played, so that the real node keeps running and every later failure can be tried on it.
PLAYED = """
import contextlib
t.modules()
import fixed_worker_leaf_rotation as worker, node_fixed_host as host, node_fixed_runtime as runtime
look, off = host.inspect_target, []
def inspect(*a, **k):
    binding, entry = look(*a, **k)
    return binding, dict(entry, running=entry["running"] and not off)
runtime.docker_action = lambda *a: off.append(a)
host.inspect_target = inspect
def failing(held, error):
    @contextlib.contextmanager
    def lock(*a, **k):
        try:
            with held(*a, **k):
                yield
        finally:
            raise error
    return lock
class Out:
    def write(self, text):
        raise KeyboardInterrupt
    def flush(self):
        pass
"""
INNER = "worker._exclusive = failing(worker._exclusive, OSError('release'))"
OUTER = "runtime.exclusive = failing(runtime.exclusive, KeyboardInterrupt())"
AFTER = (("nothing fails", "", 0), ("the inner lock is not released", INNER, 3), ("interrupted at the outer lock", OUTER, 3),
         ("the output is full", "sys.stdout = open('/dev/full', 'w')", 3), ("interrupted at the output", "sys.stdout = Out()", 3))


def unseen(linux, cycle, slot, more, running):
    """The time runs out between the second reading and the stop; then a stop whose outcome is not seen."""
    args = ["node", slot, allowed(linux, cycle, slot), *arguments(cycle, linux.ids[slot], more)]
    code, out = patched(LATE, *args)
    assert code == 4 and "older than two minutes" in str(out) and running(slot), out
    say("CUT_STOP refused right before the stop", *out)
    for name, change, want in AFTER:
        code, out = patched(PLAYED + change, *args)
        assert code == want and running(slot) and str(out).count("상태 미확인" if want else "CUT_STOPPED") == 1, (name, code, out)
        say("CUT_STOP after the stop:", name, code)
    old = " ".join([*args[2].split()[:-1], str(int(args[2].split()[-1]) - 121)])
    code, out = patched(PLAYED + INNER, *args[:2], old, *args[3:])
    assert code == 4 and "중단" in str(out) and running(slot), (code, out)
    say("CUT_STOP before the stop: the lock is not released", code)
    code, out = patched(BLIND, *args)
    assert code == 3 and out[0].startswith("상태 미확인") and not running(slot), (code, out)
    say("CUT_STOP unseen outcome", *out)
    manager()


def manager():
    """What the program around the manager says for each way in which the manager can end."""
    from tempfile import TemporaryDirectory
    sys.path.insert(0, str(TOOL.parent))
    import cut_stop
    with TemporaryDirectory() as home:
        folder = Path(home) / "renewal-node5" / ("a" * 64) / "finalize"
        folder.mkdir(parents=True)
        for name in ("commit-receipt.json", "first-release.json", "first-release.sig"):
            (folder / name).write_bytes(b"x")
        for ends, want in (("exit 0", "done"), ("exit 4", "Told"), ("exit 1", "Unsure"), ("exit 3", "Unsure"), ("exit 125", "Unsure"), ("kill -9 $$", "Unsure"), (None, "Unsure")):
            real = cut_stop.subprocess.run
            if ends is None:
                def late(*a, **k):
                    raise sp.TimeoutExpired("manager", 150)
                cut_stop.subprocess.run = late
            try:
                cut_stop.inside({}, Path(home), "a" * 64, "line", lambda _: ["/bin/bash", "-c", ends or "", "image"], "/base", lambda _: "k", b"")
                found = "done"
            except (cut_stop.Told, cut_stop.Unsure) as error:
                found = type(error).__name__
            finally:
                cut_stop.subprocess.run = real
            assert found == want and cut_stop.asked is (ends != "exit 4"), (ends, found)
    say("CUT_STOP manager endings", "ok")


def stop(linux, cycle, slot, more, running):
    line, node = allowed(linux, cycle, slot), linux.ids[slot]
    args, root = arguments(cycle, node, more), cycle.workers[node]
    words = line.split()
    other = next(s for s in linux.ids if s != slot)
    wrong = [("an old line", slot, [" ".join([*words[:-1], str(int(words[-1]) - 121)]), *args]),
             ("another slot", other, [line, *args]),
             ("another node", slot, [" ".join([words[0], slot, linux.ids[other], *words[3:]]), *args]),
             ("another renewal", slot, [" ".join([*words[:3], "0" * 64, words[-1]]), *args]),
             ("another bundle", slot, [line, args[0], cycle.bundle / "nodes" / linux.ids[other], *args[2:]]),
             ("another commit", slot, [line, *args[:3], cycle.output / "commits" / (linux.ids[other] + ".json"), *args[4:]]),
             ("a wrong signature", slot, [line, *args[:5], args[3]]),
             ("a missing permit", slot, [line, *args[:4], "/nowhere", args[5]])]
    for name, where, words_ in wrong:
        code, out = tool("node", where, *words_)
        assert code and running(slot), (name, out)
        say("CUT_STOP refused", name, *out)
    policy = Path(read(root / "fixed-host.json")["stateSource"]) / "peer-policy.json"      # as the product's own table says
    kept = policy.read_bytes()
    assert kept == (args[1] / "peer-policy-final.json").read_bytes()
    try:                                    # the new settings are only partly in place
        policy.write_bytes((args[1] / "peer-policy-overlap.json").read_bytes())
        code, out = tool("node", slot, line, *args)
    finally:
        policy.write_bytes(kept)
    assert code and "not completely in place" in str(out) and running(slot), out
    say("CUT_STOP refused", *out)
    held = sp.Popen([sys.executable, "-c", "import fcntl,os,sys,time; fd=os.open(sys.argv[1],os.O_RDWR|os.O_CREAT,0o600); fcntl.flock(fd,fcntl.LOCK_EX); print(1,flush=True); time.sleep(60)",
                     str(root / "leaf-rotation.lock.v4")]      # the file the product itself locks; the plain name would stay behind as an old lock
                    , stdout=sp.PIPE)
    held.stdout.readline()
    code, out = tool("node", slot, line, *args)
    held.kill(), held.wait()
    assert code and running(slot), out
    say("CUT_STOP refused while another command works")
    began = time.monotonic()
    line = allowed(linux, cycle, slot)
    import field_paste
    old = " ".join([*line.split()[:-1], str(int(line.split()[-1]) - 121)])
    field_paste.stop(linux, cycle, slot, old, more, want=4)
    assert running(slot)
    field_paste.stop(linux, cycle, slot, line, more)
    assert not running(slot)
    say("CUT_STOPPED", slot, "seconds", round(time.monotonic() - began, 1))
    code, out = tool("node", slot, line, *args)
    assert code and not running(slot), out
    say("CUT_STOP refused twice", *out)
