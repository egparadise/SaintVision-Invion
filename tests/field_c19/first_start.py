"""NB-152 pasted whole, stopped by an empty first record, looked at with NB-204/205 and pasted again; then an empty record that stays."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import time

from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg import connect, sql

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from common import PY, REPO, Site, note
from field_lines import LOGIN
from founding_linux import docker, digest, canonical
from terminal import block

WORK, FLAG, ENDINGS = Path("/root/field-nodes"), Path("/root/empty-once"), Path("/root/endings")
FOUNDED = "창설일. 창설을 시작한 UTC 시각. 예: 2027-01-10T03:00:00Z"
CID = "NB-152 목록에서 멈춘 자리의 container 64자"
SOCKET = "unix:///var/run/docker.sock"

# The product's file stays as it is. This only holds the node's own new file at its first, empty stage while the product reads it.
HOLD = '''
import os
if os.geteuid() == 0 and os.path.exists("/root/empty-once"):
    import atexit, json, subprocess, time
    plain = subprocess.run
    def watched(args, *more, **kw):
        got = plain(args, *more, **kw)
        if isinstance(args, list) and args[:1] == ["/usr/bin/docker"] and args[3:4] == ["start"] and os.path.exists("/root/empty-once") and open("/root/empty-once").read() == args[4]:
            os.unlink("/root/empty-once")
            mounts = json.loads(plain([*args[:3], "inspect", "--format", "{{json .Mounts}}", args[4]], capture_output=True, check=True).stdout)
            path = next(m["Source"] for m in mounts if m["Destination"] == "/state") + "/journal/.peer-policy"
            end = time.monotonic() + 20
            while not (os.path.exists(path) and os.path.getsize(path)):
                assert time.monotonic() < end
                time.sleep(0.01)
            time.sleep(0.5)
            whole = open(path, "rb").read()
            os.truncate(path, 0)
            def finish():
                with open(path, "r+b") as out: out.write(whole)
            atexit.register(finish)
            open("/root/endings", "a").write("HELD EMPTY\\n")
        return got
    subprocess.run = watched
'''

# NB-152 calls this instead of the PC5's Python. Only what Windows provides is answered here; the arguments and main() are the product's.
PC5 = '''#!{py} -B
import builtins, json, sys
from pathlib import Path
from types import SimpleNamespace
assert sys.argv[1:4] == ["-B", "tools/node_layout_fleet.py", "--first"], sys.argv
sys.argv = sys.argv[2:]
sys.path[:0] = ["{repo}/tools", "{repo}/deploy/lan"]
import node_layout_fleet as fleet, renewal_relay as relay
from cryptography.hazmat.primitives.serialization import load_pem_private_key
given = json.loads(Path("/root/field-nodes/pc5.json").read_text())
console = SimpleNamespace(isatty=lambda: True)
fleet.os = SimpleNamespace(name="nt")
fleet.sys = SimpleNamespace(stdin=console, stdout=console)
fleet.secure = lambda path, **_: Path(path).resolve(strict=True)
relay.protected = lambda path: Path("/root/field-nodes/pc5-relay.json")
relay.routes = lambda cfg: given["routes"]
fleet.unlock = lambda: load_pem_private_key(Path("/root/field-nodes/" + ("wrong.pem" if Path("/root/field-nodes/use-wrong").exists() else "operator.pem")).read_bytes(), None)
builtins.input = lambda text: (print(text, "START FIVE"), "START FIVE")[1]
try:
    fleet.main()
except Exception as exc:
    raise SystemExit("Layout workflow refused (" + type(exc).__name__ + ")") from None
'''


def pwsh(name, values):
    """The block text in PowerShell, with the Windows pipe of Docker Desktop answered by this machine's Docker."""
    text = block(name, values).replace("npipe:////./pipe/dockerDesktopLinuxEngine", SOCKET)
    script = WORK / (name + ".ps1")
    script.write_text(text, encoding="utf-8")
    got = subprocess.run(["pwsh", "-NoProfile", "-NonInteractive", "-File", str(script)], capture_output=True, stdin=subprocess.DEVNULL, timeout=600,
                         env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root", "ProgramFiles": str(WORK / "program"), "NO_COLOR": "1", "POWERSHELL_TELEMETRY_OPTOUT": "1", "PYTHONDONTWRITEBYTECODE": "1"})
    return got.returncode, (got.stdout + got.stderr).decode(errors="replace")


def flat(text):
    """PowerShell breaks an error over several lines."""
    return re.sub(r"[\s|]+", "", text)


def ledger(self):
    """Every row of the product's tables, as one digest for each table."""
    with connect(make_conninfo(os.environ["INV_TEST_ADMIN_DSN"], dbname=conninfo_to_dict(self.r.owner)["dbname"])) as c:
        names = c.execute("SELECT schemaname,tablename FROM pg_tables WHERE schemaname IN ('inv','sv_transition') ORDER BY 1,2").fetchall()
        assert len(names) > 50
        return {n: c.execute(sql.SQL("SELECT count(*),md5(coalesce(string_agg(t::text,'|' ORDER BY t::text),'')) FROM {} t").format(sql.Identifier(*n))).fetchone() for n in names}


def hosts(self):
    from node_layout_endpoint import paths
    seen = {}
    for slot in ("node1", "node2", "node3", "node4"):
        for path in paths(slot)[1].iterdir():
            info = path.stat()
            seen[slot, path.name] = digest(path.read_bytes()), info.st_ino, info.st_mtime_ns
    return seen


def states(self):
    return {slot: docker("inspect", "--format", "{{.State.Status}} {{.RestartCount}} {{.State.Pid}} {{.State.StartedAt}} {{.State.FinishedAt}}", cid)
            for slot, cid in self.field["cid"].items()}


def prepare(self, doc):
    import pc5_manager
    import site
    from cryptography.hazmat.primitives import serialization as ser
    import node_layout_fleet as fleet
    packages = Path(site.getsitepackages()[0])
    with (packages / "field_endings.py").open("a") as out:
        out.write(HOLD)
    (WORK / "program/Docker/Docker/resources/bin").mkdir(parents=True)
    (WORK / "program/Docker/Docker/resources/bin/docker.exe").symlink_to("/usr/bin/docker")
    manager = pc5_manager.manager(self.manager)
    assert Path(manager[0]).name == "docker"
    routes = {slot: [*LOGIN, "unused"] for slot in self.ids}
    routes["node5"] = [str(WORK / "program/Docker/Docker/resources/bin/docker.exe"), *manager[1:], fleet.ENTRY]
    self.r.put(WORK / "pc5.json", json.dumps(dict(routes=routes)).encode())
    self.r.put(WORK / "pc5-relay.json", canonical(dict(nodes=self.ids)))
    self.r.put(WORK / "operator.pem", self.r.operator.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()))
    self.r.put(WORK / "wrong.pem", Ed25519PrivateKey.generate().private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()))
    self.r.put(WORK / "founding.json", canonical(doc))
    python = WORK / "pc5-python"
    python.write_text(PC5.format(py=PY, repo=REPO))
    python.chmod(0o700)
    expires = (datetime.now(timezone.utc) + timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"승인된 Python의 절대 경로": python, "후보 저장소 폴더의 절대 경로": REPO, "SaintVisionIssuance 아래 founding.json의 절대 경로": WORK / "founding.json",
            "따로 적어 둔 창설 원문의 SHA-256 64자": digest(canonical(doc)), "승인된 노드 이미지의 sha256: ID": self.node_image,
            "창설일. 창설을 시작한 UTC 시각. 예: 2027-01-10T03:00:00Z": (datetime.now(timezone.utc) - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "발급 CA가 끝나는 시각": expires, "승인된 종료일과 교체일 가운데 가장 이른 시각": "2099-01-01T00:00:00Z"}


def look(self, t, slot, good=True):
    cid = self.field["cid"][slot]
    if slot == "node5":
        code, out = pwsh("NB-205", {"NB-152 목록에서 node5의 container 64자": cid})
        assert (code == 0 and "FIRST_START_ALIVE " + self.ids[slot] in out) if good else (code and flat("NB-152를 다시 붙이지 말고") in flat(out)), (slot, code, out[-600:])
        return note("OK" if good else "REFUSED", "NB-205", docker("inspect", "--format", "{{.State.Status}}", cid))
    if good:
        t.ok("NB-204", {CID: cid}, "FIRST_START_ALIVE " + self.ids[slot])
    else:
        t.no("the node is " + docker("inspect", "--format", "{{.State.Status}}", cid), "NB-204", {CID: cid}, "NB-152를 다시 붙이지 말고", 3)


def five(self, doc):
    values, slots = prepare(self, doc), list(self.ids)
    assert slots == ["node1", "node2", "node3", "node4", "node5"] and not FLAG.exists()
    rows, stopped = ledger(self), []
    with Site() as t:
        look(self, t, "node4", good=False)
        look(self, t, "node5", good=False)
        none_started(self, values, rows)
        FLAG.write_text(self.field["cid"]["node4"])
        while True:
            before, files, told = states(self), hosts(self), len(ENDINGS.read_text()) if ENDINGS.exists() else 0
            code, out = pwsh("NB-152", values)
            after, kept = states(self), hosts(self)
            running = re.findall(r"(?m)^(node\d) running [0-9a-f]{64}\r?$", out)
            assert "NODE_GRANT_UNTIL " + values["발급 CA가 끝나는 시각"] in out
            assert re.findall(r"(?m)^(node\d) verified ", out) == slots and running == slots[:len(running)], (code, out[-900:])
            # Nothing that had run is started again, and no record on a host is replaced.
            assert all(after[s] == before[s] for s in slots if before[s].startswith("running"))
            assert all(kept[k] == v for k, v in files.items() if k[1] not in ("boot.lock",)), sorted(k for k in files if kept.get(k) != files[k])
            assert rows == ledger(self), "a table changed"
            if code == 0:
                assert "FIVE_NODES_STARTED" in out and len(running) == 5
                break
            slot = slots[len(running)]
            why = ENDINGS.read_text()[told:] if ENDINGS.exists() else ""
            note("FACT stopped at", slot, "made" if "HELD EMPTY" in why else "by itself", re.sub(r"[0-9a-f]{32,}", "<hex>", why)[:700])
            # The documented procedure: the node is alive, its first record is whole, and it is the first stop of this slot.
            assert flat("중단: 다섯 대가 모두 켜졌는지") in flat(out) and "FIVE_NODES_STARTED" not in out and slot not in stopped
            assert after[slot].startswith("running 0 ") and (slot == "node5" or "ValueError fixed credential changed" in why)
            assert "HELD EMPTY" not in why or (slot == "node4" and "node_fixed_files.py:126" in why)
            stopped.append(slot)
            if slot != "node5":
                assert {n for s, n in kept if s == slot} == {"boot.lock", "fixed-host.json", "fixed-host.sig", "founding-start.json", "founding-start.sig"}
            look(self, t, slot)
            assert states(self) == after and hosts(self) == kept
        assert "node4" in stopped and not FLAG.exists() and ENDINGS.read_text().count("HELD EMPTY") == 1
        assert {(s, n) for s, n in kept if n == "founding-start.done"} == {(s, "founding-start.done") for s in slots[:4]}
        note("OK NB-152")
        look(self, t, "node5")
        note("OK pasted again after an empty first record:", *stopped, "; no table, restart or receipt changed")
        left_empty(self, t, values, rows)
    for cid in self.field["cid"].values():
        assert docker("inspect", "--format", "{{.State.Status}} {{.RestartCount}}", cid) == "running 0"


def none_started(self, values, rows):
    """Fewer than five verified lines: no node was started. A wrong number, a wrong key, and a stop after two places."""
    from node_layout_endpoint import paths
    before, wrong, odd = states(self), WORK / "use-wrong", paths("node3")[1] / "fixed-host.sig"
    assert all(s.startswith("created ") for s in before.values())

    first, second, third = [k for k in values if k.startswith("창설일. ")] + ["발급 CA가 끝나는 시각", "승인된 종료일과 교체일 가운데 가장 이른 시각"]
    at = lambda hours: (datetime.now(timezone.utc) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    for label, change, say in (("no end date agreed", {third: "미정"}, "정해지지 않은 것이 있으면"), ("a day no calendar has", {second: "2027-06-31T00:00:00Z", third: "2027-06-20T00:00:00Z"}, "실제로 있는 UTC 시각이 아닙니다"),
                               ("a founding day to come", {first: at(1)}, "4시간이 넘었습니다"), ("a founding of yesterday", {first: at(-24)}, "4시간이 넘었습니다"),
                               ("an end already past", {second: "2026-01-01T00:00:00Z"}, "이미 지난 시각입니다")):
        code, out = pwsh("NB-152", {**values, **change})
        assert code and flat(say) in flat(out) and " verified " not in out and states(self) == before and rows == ledger(self), (label, code, out[-600:])
        note("REFUSED NB-152", label)
    # The year counts from the founding, to the same day and hour of the next year, and only when nothing ends earlier.
    code, out = pwsh("NB-152", {**values, second: "2098-01-01T00:00:00Z", "따로 적어 둔 창설 원문의 SHA-256 64자": "0" * 64})
    began = datetime.strptime(values[first], "%Y-%m-%dT%H:%M:%SZ")
    try:
        end = began.replace(year=began.year + 1)
    except ValueError:
        end = began.replace(year=began.year + 1, day=28)
    assert code and "NODE_GRANT_UNTIL " + end.strftime("%Y-%m-%dT%H:%M:%SZ") in out and states(self) == before, out[-600:]
    note("OK NB-152 the year counts from the founding")

    def stop(label, verified, **change):
        code, out = pwsh("NB-152", {**values, **change})
        assert code and re.findall(r"(?m)^(node\d) verified ", out) == verified and " running " not in out and "FIVE_NODES_STARTED" not in out, (label, code, out[-600:])
        assert states(self) == before and rows == ledger(self)
        note("REFUSED NB-152", label, "verified", len(verified), "; every node still created, no table changed")
    stop("another founding hash", [], **{"따로 적어 둔 창설 원문의 SHA-256 64자": "0" * 64})
    wrong.touch()
    stop("another operator key", [])
    wrong.unlink()
    self.r.put(odd, b"x" * 64)
    odd.chmod(0o400)
    stop("another file in the third place", ["node1", "node2"])
    odd.unlink()


def left_empty(self, t, values, rows):
    """The node dies right after it made the empty file. What the product does next; the repair here is the test's own."""
    from node_layout_endpoint import paths
    cid, root = self.field["cid"]["node1"], paths("node1")[1]
    mounts = json.loads(docker("inspect", "--format", "{{json .Mounts}}", cid))
    journal = Path(next(m["Source"] for m in mounts if m["Destination"] == "/state")) / "journal"
    done, aside = root / "founding-start.done", WORK / "done-aside"
    docker("stop", "-t", "10", cid)
    os.rename(done, aside)
    for name in (".peer-policy", "identity.json"):
        whole = (journal / name).read_bytes()
        os.truncate(journal / name, 0)
        for turn in ("first", "second"):
            docker("start", cid)
            for _ in range(60):
                if docker("inspect", "--format", "{{.State.Status}}", cid) == "exited":
                    break
                time.sleep(0.5)
            state = docker("inspect", "--format", "{{.State.Status}} {{.State.ExitCode}}", cid)
            logs = subprocess.run(["docker", "logs", "--tail", "3", cid], capture_output=True, stdin=subprocess.DEVNULL)
            words = re.findall(r"NODE-\d{4}[^\n\"]*", (logs.stdout + logs.stderr).decode())
            note("FACT empty", name, turn, "start:", state, "size", (journal / name).stat().st_size, *words[-1:])
            assert state.startswith("exited ") and state != "exited 0" and (journal / name).stat().st_size == 0
        before, files = states(self), hosts(self)
        look(self, t, "node1", good=False)
        code, out = pwsh("NB-152", values)
        assert code and "FIVE_NODES_STARTED" not in out and " verified " not in out, (code, out[-600:])
        assert states(self) == before and hosts(self) == files and rows == ledger(self)
        note("REFUSED NB-152 a node that stopped with an empty", name, "; not started, nothing changed")
        with (journal / name).open("r+b") as out_file:
            out_file.write(whole)
    docker("start", cid)
    os.rename(aside, done)
    time.sleep(3)
    code, out = pwsh("NB-152", values)
    assert code == 0 and "FIVE_NODES_STARTED" in out, (code, out[-600:])
    note("OK the same node serves again once the test put the bytes back: the empty file was the only cause")
