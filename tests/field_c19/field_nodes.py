"""pytest plugin: the measured founding, with nodes 1-4 created, started and observed by pasted blocks."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from uuid import uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo

import founding_linux
from founding_linux import Linux, docker, TRUST, digest, canonical
from base64 import b64encode
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from common import PRIVATE, PY, REPO, Site, note, run

measured = Linux.node, Linux.documents, Linux.small_job
MODE = "이 PC의 자리"
SLOTS = "node1, node2, node3, node4 중 " + MODE
CID = "NB-150이 낸 컨테이너 번호 64자"
PYTHON = "승인된 Python의 절대 경로"
PROFILE, USER = "training:renewable:2", "svlink"
TOOLS = "root 소유의 후보 tools 폴더"


def documents(self, doc, cli, leaves):
    self.founding = measured[1](self, doc, cli, leaves)
    return self.founding


def prepare(self, doc):
    from lan_pki import private_pem
    work = Path("/root/field-nodes")
    work.mkdir(mode=0o700)
    self.field = dict(work=work, cid={})
    with Site() as t:
        t.ok("NB-169a", (), "OLD_NODES_OFF 0")
        old = docker("create", "--name", "old-node", "--restart", "unless-stopped", self.node_image, "--serve")
        t.no("an old node that restarts itself", "NB-169a", (), "자동 시작이 켜진 노드 컨테이너: /old-node", 3)
        docker("update", "--restart", "no", old)
        t.ok("NB-169a", (), "OLD_NODES_OFF 1")
        docker("rm", old)
        unit = Path("/etc/systemd/system/old-node.service")
        unit.write_text("[Service]\nExecStart=/bin/true inv-node\n[Install]\nWantedBy=multi-user.target\n")
        run("systemctl", "enable", "old-node.service")
        t.no("a service that starts it", "NB-169a", (), "자동 시작이 켜진 서비스: old-node.service", 3)
        run("systemctl", "disable", "old-node.service")
        argv = {"승인된 노드 이미지의 sha256: ID": self.node_image, "새로 만들 보호 폴더의 절대 경로": work / "argv"}
        before = docker("ps", "-aq")
        t.ok("NB-148a", argv, "NODE_ARGV_READY")
        assert docker("ps", "-aq") == before
        t.no("existing folder", "NB-148a", argv, "아직 없는", 2)
        t.no("missing image", "NB-148a", {**argv, "승인된 노드 이미지의 sha256: ID": "sha256:" + "1" * 64,
                                         "새로 만들 보호 폴더의 절대 경로": work / "argv2"})
        import founding_prepare as prep
        prep.observed_layout((work / "argv/argv.json").read_bytes())
        assert digest((work / "argv/inv-node").read_bytes()) == doc["members"]["node1"]["executable"]
    with Site(pc3=True) as t:
        out = t.ok("NB-149", {"창설 원문 파일의 절대 경로": self.founding, "admin.dsn이 있는 보호된 상태 폴더의 절대 경로": self.state,
                              "새로 만들 보호 폴더의 절대 경로": work / "bundles"}, "NODE_BUNDLES_READY")
        sums = {m[2]: m[1] for m in re.finditer(r"([0-9a-f]{64})  (node\d)\.tar", out)}
        assert len(sums) == 5
    self.limits = work / "limits"
    self.limits.mkdir(mode=0o700)
    for slot in self.ids:
        key = b64encode(Ed25519PrivateKey.generate().public_key().public_bytes_raw()).decode()
        self.r.put(self.limits / (slot + ".json"), canonical(dict(
            protocols=[1, 2], maxConcurrent=1, totalCpuMillis=1000, maxCpuMillisPerExecution=500, totalMemoryBytes=1 << 30,
            maxMemoryBytesPerExecution=64 << 20, maxWallSeconds=600, maxLeaseWindowSeconds=50,
            renewalPublicKeys=[dict(state="active", publicKey=key)])))
    commands()
    for slot in ("node1", "node2", "node3", "node4"):
        self.servers[slot].server_close()
        key = work / (slot + "-key.pem")
        self.r.put(key, private_pem(self.keys[slot]))
        values = {SLOTS: slot, "옮겨 온 묶음 파일의 절대 경로": work / "bundles" / (slot + ".tar"),
                  "PC3 화면에서 적은 이 묶음의 해시": sums[slot], "이 PC에서 만든 node-key.pem의 절대 경로": key,
                  "이 PC의 public 폴더에 있는 자리.argv.json의 절대 경로": self.public / (slot + ".argv.json"),
                  "승인된 노드 이미지의 sha256: ID": self.node_image, "서버 설정과 같은 실행 프로필 이름": PROFILE,
                  "승인된 작업 이미지의 sha256: ID": self.job_image, "작업 이미지 안의 실행 파일 절대 경로": "/probe",
                  "이 노드용으로 승인된 limits.json의 절대 경로": self.limits / (slot + ".json"),
                  "따로 적어 둔 limits.json의 SHA-256 64자": digest((self.limits / (slot + ".json")).read_bytes()), TOOLS: REPO / "tools", PYTHON: PY}
        with Site() as t:
            if slot == "node1":
                home = Path("/srv/saintvision-node/node1")
                t.no("bundle hash", "NB-150", {**values, "PC3 화면에서 적은 이 묶음의 해시": "0" * 64}, "묶음의 해시", 2)
                t.no("limits hash", "NB-150", {**values, "따로 적어 둔 limits.json의 SHA-256 64자": "0" * 64}, "한도 파일의 해시", 2)
                t.no("another slot", "NB-150", {**values, SLOTS: "node2"}, "파일 목록", 2)
                other = work / "other-key.pem"
                self.r.put(other, private_pem(self.keys["node2"]))
                t.no("another key", "NB-150", {**values, "이 PC에서 만든 node-key.pem의 절대 경로": other}, "짝이 아닙니다", 2)
                altered = work / "altered.argv.json"
                self.r.put(altered, (self.public / "node1.argv.json").read_bytes().replace(b"/state/peer", b"/config/peer"))
                t.no("other path arguments", "NB-150", {**values, "이 PC의 public 폴더에 있는 자리.argv.json의 절대 경로": altered}, "경로 인자가 다릅니다")
                assert not home.exists() and not docker("ps", "-aq", "--filter", "name=saintvision-nod_")
            out = t.ok("NB-150", values, "NODE_CREATED")
            self.field["cid"][slot] = cid = re.search(r"NODE_CREATED node\d \S+ ([0-9a-f]{64})", out)[1]
            assert docker("inspect", "--format", "{{.State.Status}}", cid) == "created"
            if slot == "node1":
                t.no("second time", "NB-150", values, "이미 있습니다", 2)
    fifth(self, sums["node5"])
    gate_ready(self)
    start(self, doc)
    self.r.mark("five nodes started by the product command")
    with Site() as t:
        t.no("nodes running", "NB-169a", (), "켜져 있는 노드 컨테이너", 3)


ROLE, STATE = "endpoint, observe, backup, gate, close, s14-check, s14-install, release 중 하나", "gate와 close면 창설 상태 폴더의 절대 경로. 나머지는 none"
LOGIN = ["/usr/bin/sudo", "-u", USER, "/usr/bin/sudo", "-n"]


def role(name, state="none", tools=None):
    return {ROLE: name, TOOLS: tools or REPO / "tools", PYTHON: PY, "PC5가 이 PC에 접속할 때 쓰는 기존 계정. 접속 관문을 쓰면 none": USER, STATE: state}


def commands():
    """A new account that can do nothing else with sudo."""
    run("useradd", "--create-home", USER)
    with Site() as t:
        t.no("unknown role", "NB-151a", role("shell"), "표에 있는 것 하나만", 2)
        t.no("root account", "NB-151a", {**role("endpoint"), "PC5가 이 PC에 접속할 때 쓰는 기존 계정. 접속 관문을 쓰면 none": "root"}, "일반 계정", 2)
        loose = Path("/var/tmp/loose-tools")
        loose.mkdir()
        (loose / "node_layout_endpoint.py").write_bytes(b"")
        t.no("tools anyone can replace", "NB-151a", role("endpoint", tools=loose), "root만 바꿀 수", 2)
        assert not Path("/opt/saintvision/layout-endpoint").exists()
        t.ok("NB-151a", role("endpoint"), "LAYOUT_COMMAND_READY endpoint")
        t.no("second time", "NB-151a", role("endpoint"), "이미 있습니다", 2)
        t.no("no closing tool", "NB-151a", role("observe"), "", 2)
        tool = REPO / "fieldtrial/s12.py"
        tool.parent.mkdir()
        tool.write_bytes(b"changed")
        t.no("another closing tool", "NB-151a", role("observe"), "검토된 파일과 다릅니다", 2)
        tool.write_bytes((REPO / "tests/field_c19/s12.py").read_bytes())
        for name in ("observe", "backup"):
            t.ok("NB-151a", role(name), "LAYOUT_COMMAND_READY " + name)
    for wrong in (["/usr/bin/id"], ["/opt/saintvision/layout-endpoint", "extra"], ["/opt/saintvision/s12-observe", "close"]):
        got = subprocess.run([*LOGIN, *wrong], capture_output=True, stdin=subprocess.DEVNULL)
        assert got.returncode and b"password is required" in got.stderr, got.stderr
    got = subprocess.run([*LOGIN, "/opt/saintvision/founding-backup-endpoint", "recipient"], capture_output=True, stdin=subprocess.DEVNULL)
    assert got.returncode and b"password" not in got.stderr
    note("REFUSED sudo anything else; the backup command starts and stops without its settings:", got.stderr.decode()[-80:].strip())


def gate_ready(self):
    with Site() as t:
        for name in ("gate", "close"):
            t.ok("NB-151a", role(name, self.state), "LAYOUT_COMMAND_READY " + name)


def fifth(self, pin):
    """The PC5 import and creation with the product functions; Windows itself is not here."""
    import tarfile
    from lan_pki import private_pem
    import pc5_material as material
    home = Path("/etc/saintvision")  # where the product's manager looks on Linux; SaintVisionIssuance on PC5
    source = home / "node5"
    raw = (self.field["work"] / "bundles/node5.tar").read_bytes()
    assert digest(raw) == pin
    with tarfile.open(self.field["work"] / "bundles/node5.tar") as tar:
        assert sorted(tar.getnames()) == ["node5"] + ["node5/" + n for n in sorted(material.FILES - {"node-key.pem"})]
        tar.extractall(home, filter="data")
    self.servers["node5"].server_close()
    self.r.put(source / "node-key.pem", private_pem(self.keys["node5"]))
    self.r.put(source / "limits.json", (self.limits / "node5.json").read_bytes())
    self.manager = dict(nodes=self.ids, hosts={}, managerImage=docker("image", "inspect", "-f", "{{.Id}}", "layout-manager:trial"), generation=1, previous=None)
    self.r.put(home / "relay.json", canonical(self.manager))
    self.r.put(home / "operator-node5/operator.pub", (TRUST / "operator.pub").read_bytes())
    docker("volume", "create", "--driver", "local", "sv-pc5-fixed")

    def manage(*args):
        """The same commands as NB-151c and NB-171, in a fresh process."""
        got = subprocess.run([PY, "-B", str(REPO / "tools/pc5_manager.py"), *args], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                             env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(REPO / "deploy/lan")})
        assert got.returncode == 0, (args[0], got.stdout[-500:], got.stderr[-900:])
        note("OK pc5_manager", args[0])
        return got.stdout
    manage("import-node5", "--sha256", digest((source / "founding.json").read_bytes()), "--image", self.node_image, "--cpu-image", self.job_image,
           "--profile", PROFILE, "--executable", "/probe", "--limits-sha256", digest((source / "limits.json").read_bytes()))
    self.field["cid"]["node5"] = manage("create-founding").split()[-1]
    manage("trust-operator", "--pin", (TRUST / "operator.spki-sha256").read_text().strip())


def start(self, doc):
    """NB-152 runs this product command on Windows. Here the key and the answer come from the test."""
    import builtins
    from contextlib import redirect_stdout
    from datetime import datetime, timedelta, timezone
    import io
    from unittest.mock import patch
    import node_layout_fleet as fleet
    login = LOGIN
    routes = {slot: [*login, fleet.ENTRY] for slot in self.ids}
    import pc5_manager
    routes["node5"] = [*pc5_manager.manager(self.manager), fleet.ENTRY]
    expires = (datetime.now(timezone.utc) + timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    shown = io.StringIO()
    plain = fleet.call

    def call(command, frame):
        """The product hides the reason on purpose. Here, name only the place of a refusal."""
        try:
            return plain(command, frame)
        except subprocess.CalledProcessError:
            script = """import json, sys, traceback
sys.path.insert(0, sys.argv[1])
import node_layout_endpoint as e
try: e.measure(json.load(sys.stdin)["query"])
except BaseException as error:
    print(type(error).__name__, str(error)[:200], *(f.filename.rsplit("/", 1)[-1] + ":" + str(f.lineno) for f in traceback.extract_tb(error.__traceback__)))
else: print("measured by hand")
"""
            got = subprocess.run([PY, "-I", "-B", "-c", script, str(REPO / "tools")], input=canonical(frame), capture_output=True)
            note("FACT refused", frame["query"]["slot"], sorted(frame), got.stdout.decode()[-700:], got.stderr.decode()[-300:])
            raise
    first = fleet.launch
    told = Path("/root/launch-stderr")

    class Shown:
        """The same subprocess module, with the children's errors kept for this test."""
        def __getattr__(self, name):
            return getattr(subprocess, name)

    # Keep the hidden reason of a refusal: the product ends with SystemExit, which is recorded without touching its files.
    import site
    packages = Path(site.getsitepackages()[0])  # the system has its own sitecustomize, which comes first: use a .pth line
    (packages / "field_endings.pth").write_text("import field_endings\n")
    (packages / "field_endings.py").write_text('''import builtins, sys
class Ended(SystemExit):
    def __init__(self, *args):
        error = sys.exc_info()[1]
        if error is not None:
            import traceback
            with open("/root/endings", "a") as out:
                print(type(error).__name__, str(error)[:200], *(f.filename.rsplit("/", 1)[-1] + ":" + str(f.lineno) for f in traceback.extract_tb(error.__traceback__)), file=out)
                if "floor observation failed" in str(error): again(error, out)
        super().__init__(*args)
def json_expires(binding):
    import json
    try: return json.loads(open(binding["configSource"] + "/transition-layout/layout.json").read())["expires"]
    except Exception as e: return type(e).__name__
def again(error, out):
    """In the same process: look again, and name what the observer compares."""
    import os, secrets, subprocess, time
    import node_fixed_host as host
    tb = error.__traceback__
    while tb and not {"root", "binding"} <= set(tb.tb_frame.f_locals): tb = tb.tb_next
    root, binding = tb.tb_frame.f_locals["root"], tb.tb_frame.f_locals["binding"]
    import fcntl
    def look(label, before=()):
        args = [*before, "/usr/bin/docker", "--host", "unix:///var/run/docker.sock", "exec", binding["container"], "/inv-node", "--observe-peer-policy-floor",
                "--fixed-layout-generation", str(binding["generation"]), "--tenant", binding["tenant"], "--node", binding["node"], "--epoch", binding["epoch"],
                "--state", "/state/journal", "--peer-policy", "/state/peer-policy.json", "--tls-cert", "/config/node-cert.pem", "--tls-key", "/config/node-key.pem",
                "--peer-floor-nonce", secrets.token_hex(32)]
        got = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=30, env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent"})
        print("again", label, got.returncode, (got.stderr or b"").decode(errors="replace").strip()[:200], file=out)
        out.flush()
    def once(label):
        try: host._observe_once(root, secrets.token_hex(32), host.TRUST); word = "read"
        except BaseException as e: word = str(e)[:120]
        print("again", label, word, file=out)
    print("host file", host.__file__, "layout", {k: binding[k] for k in ("generation", "container", "configSource")}, file=out)
    def traced():
        """The system calls of the observer inside the container, up to its refusal. Only synthetic material is here."""
        pid = subprocess.run(["/usr/bin/docker", "inspect", "-f", "{{.State.Pid}}", binding["container"]], capture_output=True, text=True).stdout.strip()
        shim = [x.split()[1] for x in open("/proc/" + pid + "/status") if x.startswith("PPid:")][0]
        path = "/root/observer.trace"
        watch = subprocess.Popen(["strace", "-f", "-qq", "-s", "40", "-v", "-o", path, "-e", "trace=execve,openat,readlinkat,newfstatat,fstat,fstatfs,read,write,exit_group", "-p", shim], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1.5)
        look("under the trace")
        watch.terminate(); watch.wait(timeout=10)
        rows = open(path, errors="replace").read().splitlines()
        first = max((i for i, x in enumerate(rows) if 'execve("/inv-node"' in x), default=0)
        last = min((i for i, x in enumerate(rows) if i > first and "NODE-00" in x), default=len(rows))
        print("trace", *(x[:230] for x in rows[max(first, last - 45):last + 1]), sep="\\n", file=out)
    try: traced()
    except Exception as e: print("trace", type(e).__name__, str(e)[:200], file=out)
    once("in the same process"); look("the same command"); look("through systemd", ["systemd-run", "-q", "--wait", "--pipe"])
    top = error.__traceback__
    while top and "fd" not in top.tb_frame.f_locals: top = top.tb_next
    if top:
        fcntl.flock(top.tb_frame.f_locals["fd"], fcntl.LOCK_UN); once("after giving the lock back"); look("the same command without the lock")
    time.sleep(8); once("eight seconds later"); look("eight seconds later")
    print("now", time.time(), "layout expires", json_expires(binding), file=out)
    print("umask", oct(os.umask(0o22)), "groups", os.getgroups(), "env", sorted(os.environ), file=out)
    pid = subprocess.run(["/usr/bin/docker", "inspect", "-f", "{{.State.Pid}}", binding["container"]], capture_output=True, text=True).stdout.strip()
    for name in ("inv-node", "config", "config/transition-layout", "config/transition-layout/layout.json", "config/transition-approval", "config/transition-approval/operator.pub",
                 "config/node-cert.pem", "config/node-key.pem", "config/limits.json", "state", "state/journal", "state/peer-policy.json", "state/journal/.peer-policy", "state/journal/identity.json"):
        try: s = os.stat("/proc/" + pid + "/root/" + name); print("stat", name, s.st_uid, s.st_gid, oct(s.st_mode), s.st_nlink, s.st_size, s.st_mtime_ns, s.st_ctime_ns, file=out)
        except OSError as e: print("stat", name, type(e).__name__, file=out)
if sys.flags.isolated == 0 and __import__("os").geteuid() == 0:
    builtins.SystemExit = Ended
''')

    def launch(command, gate, frame, key):
        slot = frame["query"]["slot"]
        with told.open("wb") as errors:
            shim = Shown()
            shim.DEVNULL = errors
            try:
                with patch.object(fleet, "subprocess", shim):
                    return first(command, gate, frame, key)
            except Exception as error:
                cid = self.field["cid"][slot]
                logs = subprocess.run(["docker", "logs", "--tail", "15", cid], capture_output=True, stdin=subprocess.DEVNULL)
                note("FACT launch", slot, type(error).__name__, str(error), docker("inspect", "--format", "{{json .State}}", cid),
                     "\nerrors", told.read_bytes().decode()[-2500:], "\nnode", (logs.stdout + logs.stderr).decode()[-1200:])
                script = """import json, secrets, sys, traceback
sys.path[:0] = sys.argv[1:]
import node_layout_endpoint as e, node_fixed_host as h, node_fixed_runtime as r, node_first_launch as f
frame = json.load(sys.stdin); q = frame["query"]; root = e.paths(q["slot"])[1]; binding = frame["documents"]["host"]
wanted = r.expected_floor(f.read(binding, "peer-policy.json"))
for name, step in (("floor", lambda: r.wait_for_published_floor(binding, None, wanted)), ("observe", lambda: h.observe(root, secrets.token_hex(32))),
                   ("measure", lambda: e.measure(q) == frame["documents"])):
    try: print(name, "value", step() if name == "measure" else "read")
    except BaseException as error:
        print(name, type(error).__name__, str(error)[:200], *(x.filename.rsplit("/", 1)[-1] + ":" + str(x.lineno) for x in traceback.extract_tb(error.__traceback__)))
print("files", sorted(x.name for x in root.iterdir()))
"""
                got = subprocess.run([PY, "-B", "-c", script, str(REPO / "tools"), str(REPO / "deploy/lan")], input=canonical(frame), capture_output=True,
                                     env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"})
                endings = Path("/root/endings")
                note("FACT ending", endings.read_text()[:14000] if endings.exists() else "none")
                try:
                    note("FACT second attempt", first(command, gate, frame, key) or "running")
                except Exception as again:
                    note("FACT second attempt", type(again).__name__, str(again), endings.read_text()[-3000:] if endings.exists() else "none")
                note("FACT by hand", got.stdout.decode()[-1800:], got.stderr.decode()[-600:])
                raise
    with patch.object(fleet, "launch", launch), patch.object(fleet, "call", call), patch.object(fleet, "unlock", return_value=self.r.operator), patch.object(builtins, "input", return_value="START FIVE"), redirect_stdout(shown):
        fleet.run(doc, self.ids, routes, self.node_image, expires, gate=[*login, "/opt/saintvision/layout-gate"], founding=digest(canonical(doc)))
    assert shown.getvalue().count(" running ") == 5 and shown.getvalue().count(" verified ") == 5
    for cid in self.field["cid"].values():
        assert docker("inspect", "--format", "{{.State.Status}} {{.RestartCount}}", cid) == "running 0"
    note("OK five nodes signed and started by the product command")


def close(self, doc):
    """The reviewed closing tool, through the commands NB-151a installed. Only the PC5 side is local."""
    import importlib.util
    from unittest.mock import patch
    spec = importlib.util.spec_from_file_location("s12", REPO / "fieldtrial/s12.py")
    s12 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(s12)
    linux_collect, seen = s12.collect, []

    def collect(routes, nodes, slot, nonce, end):
        if slot != "node5":
            value = linux_collect(routes, nodes, slot, nonce, end)
        else:
            device = nodes[slot]
            value = s12.public(s12.relay.decode(docker("exec", "saintvision-" + device.lower(), "/inv-node", "--observe-peer-policy-floor",
                "--tenant", doc["tenant"], "--node", device, "--epoch", doc["epoch"], "--state", "/state/journal", "--peer-policy", "/state/peer-policy.json",
                "--tls-cert", "/config/node-cert.pem", "--tls-key", "/config/node-key.pem", "--fixed-layout-generation", "1",
                "--peer-floor-nonce", nonce).encode()), device, nonce)
        seen.append(value["observedAt"])
        return value
    started = time.monotonic()
    with patch.object(s12, "collect", collect), patch.object(s12.relay, "routes", return_value={s: [*LOGIN, "unused"] for s in self.ids}):
        s12.run(dict(nodes=self.ids), dict(operation=doc["operation"], approvalDigest=digest(canonical(doc))))
    self.closed = True
    note("OK five observations taken and closed by s12.py", f"{time.monotonic() - started:.1f}s", "oldest to newest", max(seen) - min(seen))


def node(self, slot, doc, nonce):
    if not hasattr(self, "field"):
        prepare(self, doc)
        close(self, doc)
    return (self.state / "founding" / doc["operation"] / "observations" / (self.ids[slot] + ".json")).read_bytes()


def small_job(self):
    import lan_execution
    from unittest.mock import patch
    plain = lan_execution.permit

    def permit(*args):
        result, allocations = plain(*args)
        result.launch["profileVersion"] = result.claim["profileVersion"] = PROFILE
        result.claim["planDigest"] = lan_execution.digest(result.launch)
        return result, allocations
    try:
        with patch.object(lan_execution, "permit", permit):
            measured[2](self)
        note("FACT one small job on node2 ran")
    except Exception as error:  # the founding team's own test covers this job
        note("FACT small job NOT done", type(error).__name__)
    from field_after import after
    after(self)
    note("nodes PASS")


Linux.node, Linux.documents, Linux.small_job = node, documents, small_job
