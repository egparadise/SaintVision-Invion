"""PC3 only, root only. One member left during a renewal. The remaining ones are finished through this file.

departure_note.py write DEPARTURE REVOCATIONS    once, after the departure is applied (NB-45b)
departure_note.py serve                          the owner's own window, once for the installs and once after the switch (NB-46w)
departure_note.py roster BATCH STEP              the product's roster. Through the window only when this batch has a departure
departure_note.py measure                        first renewal only: the measurement of NB-142a after a departure, over stdin and stdout
departure_note.py stage SLOT RECEIPT_SHA256      first renewal only, in place of the stage command of NB-140
departure_note.py gone BATCH                     the node ID that the note of this batch names, or nothing

The note only names one departure of one batch. It proves nothing. The product checks the approval, the isolation,
the revocation and the roster against its own ledger in every command, and so does the window before every command.
The installation login is typed once into the window. It stays in that process and goes to the product by pipe only.
The window does four fixed things for the relay: fleet check, install permit, recorded receipt, roster. The measurement
for the first permits has its own door. Both doors take a slot, a step or a number, never a path, a command or an option.
"""
import ctypes
from getpass import GetPassWarning, getpass
import json
import os
from pathlib import Path
import re
import secrets
import select
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
import warnings

BASE = Path(__file__).resolve().parents[1]
# The server's own modules, which the product's commands import. The virtual environment holds only their packages.
SOURCES = [str(BASE / name) for name in ("services/control-plane/src", "src", "contracts/proposed/fleet5-node-ca-r3")]
sys.path[:0] = [str(BASE / "tools"), str(BASE / "deploy/lan"), *SOURCES]
from node_transition_approval import HEX, NODE, TRUST, digest, secure, unique
from node_renewal_stop import canonical

HOME = Path("/etc/saintvision/renewal-departure")
RUN = Path("/run/sv-departure")                 # memory only, root only, empty after a restart
NORMAL = Path("/opt/saintvision/normal")
PLANS, FIRST = Path("/etc/saintvision/renewal-relay"), Path("/etc/saintvision/s14")
PROOFS, FILES = Path("/etc/saintvision/renewal-proofs"), Path("/etc/saintvision/s14-files")
SCOPE = Path("/etc/saintvision/sv-approval/scope.json")
CHECK = Path("/usr/local/sbin/sv-renewal-approval")
LIMIT = 1 << 20
MOST, IDLE = 3600, 900      # seconds. Fixed by the owner. There is no way to ask for more
SPARE = 40                  # of MOST: no new work, only the end of the last command and of its database session
HARD = 6                    # of MOST: whatever is still there, asleep or waiting for a key, is killed as a whole
OLD = 25                    # seconds after which a question is no longer answered
CHILD = 100                 # seconds for one product command, never beyond the end of the window
SESSION, SAMPLES = 600, 30              # one measurement of a first permit, however many samples the signer needs
FRAME = 65536               # the product's own limit for one line of a measurement
ENDPOINT = Path("/opt/saintvision/renewal-endpoint")
INSTALLING = ("prepared", "staging", "staged")
DOORS = {"window": ("fleet", "permit", "stage", "roster"), "measure": ("measure",)}
STEPS = {"install": ("fleet", "permit", "stage", "roster"), "finalize": ("roster", "measure")}
SAMPLE = {"checkpoint", "previous", "members", "certificate", "commit", "expected", "departure", "isolation"}
# The only texts of the product that are ever shown or written. Anything else becomes the name of the error.
PHRASES = frozenset((
    "active CP writer", "approved founding departure required", "approved membership differs", "assignments must be closed",
    "assignments must remain closed", "channel stage differs", "complete waiting or restarting handoff first",
    "CP journal changed during measurement", "departure isolation changed", "incomplete CP commit",
    "installation authority differs", "installation history changed", "installation login unavailable",
    "membership writer busy", "missing ledger writer", "open departure evidence differs", "outside stop window",
    "publication changed", "renewal channel changed", "signed quarantine differs", "stop confirmation differs",
    "unexpected surviving nodes", "unfinished departure", "wrong active publication", "wrong installation identity"))
LIVE = {"permit": 60, "fleet": 600}     # how long the product itself accepts the answer
SLOTS = ("node1", "node2", "node3", "node4", "node5")
PURPOSES = ("saintvision/renewal-revoked-install/v1", "saintvision/renewal-revoked-switched/v1")
KEYS = {"batch", "approval", "node", "departure", "revocations", "tenant", "epoch"}


class Stop(Exception):
    """Nothing more may be asked of this window."""


class Told(ValueError):
    """One of our own fixed sentences. No other error text is ever shown or written, only its type."""


def require(condition, text):
    if not condition:
        raise Told(text)


class Missing(ValueError):
    """The owner has to do something on PC3 first. This text may be shown on the other machines."""


def boot():
    """Keeps counting while the machine sleeps."""
    return time.clock_gettime(time.CLOCK_BOOTTIME)


START = boot()


def read(path):
    path = secure(Path(path))
    info = path.lstat()
    require(path.is_file() and info.st_nlink == 1 and 0 < info.st_size <= LIMIT, "one regular file required")
    return path.read_bytes()


def loads(raw):
    doc = json.loads(raw, object_pairs_hook=unique)
    require(type(doc) is dict, "unexpected document")
    return doc


def line_of(sock, until, most):
    """Exactly one line, within one total time however it is cut up. What follows it is left for the next reading."""
    raw = b""
    while not raw.endswith(b"\n"):
        sock.settimeout(max(0.01, until - boot()))
        part = sock.recv(1)
        require(part and boot() < until, "the other side stopped")
        raw += part
        require(len(raw) <= most, "unknown question")
    return raw


def reason(err):
    """The name of the last error and, only for a text that we know by heart, that text."""
    last = err.strip().split(b"\n")[-1].decode("utf-8", "replace")
    found = re.fullmatch(r"(?:[A-Za-z_]+[.])*([A-Za-z]{1,40})(?:: (.*))?", last) or \
        re.fullmatch(r"(?:.*[(]|refused )([A-Za-z]{1,40})[)]?()", last)
    if found and found[1] and found[2] in PHRASES:
        return found[1] + ": " + found[2]
    return found[1] if found and re.search("(Error|Exception|Privilege|Canceled|Available|Timeout|refused)$", found[1]) else "refused"


def private(path):
    """Ours, for root alone, complete and in the one form that we write."""
    info = secure(path).lstat()
    require(info.st_uid == 0 and info.st_mode & 0o777 == 0o600, "departure note is not private")
    raw = read(path)
    doc = loads(raw)
    require(canonical(doc) == raw, "departure note is damaged")
    return doc


def sync(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def folder(path):
    if not os.path.lexists(path):
        secure(path.parent)
        path.mkdir(mode=0o700)
        sync(path.parent)
    info = secure(path).lstat()
    require(path.is_dir() and info.st_uid == 0 and info.st_mode & 0o777 == 0o700, "private root folder required")
    return path


def put(path, raw):
    """Whole or not at all. Never replaces another content."""
    if os.path.lexists(path):
        require(read(path) == raw, "another departure note is already there")
        return
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".new-")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
        os.link(name, path)
    finally:
        os.unlink(name)
    sync(path.parent)


def now():
    """The renewal that the controller itself is working on."""
    state = secure(Path(read(TRUST / "layout-state").decode("utf-8").strip()))
    journal = loads(read(state / "leaf-rotation-batch.json"))
    bundle = secure(Path(journal["bundlePath"]))
    raw = read(bundle / "batch.json")
    require(digest(raw) == journal["batchDigest"], "batch changed")
    members = {row["nodeId"] for row in loads(raw)["nodes"]}
    gone = sorted(row["nodeId"] for row in json.loads(read(state / "private-state.json"))["nodes"]
                  if row.get("credentialRevoked") is True and row["nodeId"] in members)
    return state, bundle, journal, members, gone


def departed(batch):
    """None while every member is there. Otherwise the checked note. Any other combination is a stop."""
    _, _, journal, _, gone = now()
    require(journal["batchDigest"] == batch, "another renewal is in progress")
    path = HOME / (batch + ".json")
    there = os.path.lexists(path)
    if not gone and not there:
        return None
    if not there:
        raise Missing("DEPARTURE: a node of this renewal is revoked but its departure is not noted on PC3. Finish NB-45b there.")
    doc = private(path)
    require(set(doc) == KEYS and doc["batch"] == batch and NODE.fullmatch(doc["node"]) and HEX.fullmatch(doc["approval"]),
            "departure note is for another renewal")
    require(gone == [doc["node"]], "departure note differs from the revoked node")
    require(digest(read(Path(doc["departure"]) / "approval.json")) == doc["approval"], "departure approval differs from the note")
    return doc


def ledger(doc, state):
    """The product's own history. It takes its usual short locks, and nothing is kept."""
    sys.path[:0] = [p for p in (str(NORMAL / "tools"), str(NORMAL / "deploy/lan")) if p not in sys.path]
    import lan_pilot as pilot
    from node_renewal_survivors import history
    saved = pilot.load(state)
    with pilot.psycopg.connect(saved["adminDSN"], connect_timeout=5) as conn:
        try:
            records = history(conn, saved)
        finally:
            conn.rollback()
    require(doc["node"] in records, "the departure is not applied")
    found, sha, closed = records[doc["node"]]
    require(sha == doc["approval"] and closed is None and found["purpose"] in PURPOSES and found["batchSHA256"] == doc["batch"]
            and (found["tenant"], found["epoch"]) == (doc["tenant"], doc["epoch"]) == (saved["tenantId"], saved["epoch"]),
            "the applied departure differs from the note")
    return {row["nodeId"] for row in found["remaining"]}


def sessions(state, name):
    """Database sessions of the installation login. The number only."""
    import lan_pilot as pilot
    with pilot.psycopg.connect(pilot.load(state)["adminDSN"], connect_timeout=5) as conn:
        return {row[0] for row in conn.execute("SELECT pid FROM pg_catalog.pg_stat_activity WHERE datname=current_database() "
                                               "AND usename=%s", (name,)).fetchall()}


def bound():
    """In the child: dies with the window, even when the window is killed."""
    libc = ctypes.CDLL(None)
    parent = os.getppid()
    libc.prctl(1, signal.SIGKILL)       # PR_SET_PDEATHSIG
    if os.getppid() != parent or parent == 1:
        os._exit(1)


def piped(args, login, doc, **more):
    """A product command that takes the login from one more pipe, which only this child gets and reads once."""
    departure, = (loads(read(Path(doc["departure"]) / "approval.json"))["authorization"],)
    require(re.fullmatch("[0-9a-f-]{36}", departure), "departure number differs")
    get, give = os.pipe()
    try:
        child = subprocess.Popen([*map(str, args), "--installation-fd", str(get), "--stopped-node", doc["node"], "--departure-id",
                                  departure], stderr=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True,
                                 preexec_fn=bound, pass_fds=(get,), **more)
    except BaseException:
        os.close(give)
        raise
    finally:
        os.close(get)
    try:
        os.write(give, (login[0] + "\n" + login[1] + "\n").encode())
    except BrokenPipeError:
        pass        # it ended before it read the login; its own exit says why
    finally:
        os.close(give)
    return child


def end(child):
    if child.poll() is None:
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    child.wait()


def product(script, *words, doc, login, seconds=CHILD):
    """One product command with both departure arguments. The login goes in by pipe and nowhere else."""
    args = [sys.executable, str(secure(NORMAL / "tools" / script)), *map(str, words), "--departure", doc["departure"],
            "--revocations", doc["revocations"], "--installation-login", "-", "--stopped-node", doc["node"]]
    env = dict(PATH="/usr/bin:/bin", HOME="/root", LC_ALL="C.UTF-8", PYTHONPATH=":".join(SOURCES))
    with subprocess.Popen(args, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          start_new_session=True, preexec_fn=bound) as child:
        try:
            out, err = child.communicate((login[0] + "\n" + login[1] + "\n").encode(), timeout=max(1, seconds))
        except BaseException:
            os.killpg(child.pid, signal.SIGKILL)
            child.wait()
            raise
    return child.returncode, out, err


def ask_login():
    require(sys.stdin.isatty(), "only in the owner's own window")
    with warnings.catch_warnings():
        warnings.simplefilter("error", GetPassWarning)
        name, word = (getpass(text + "(화면에 나오지 않음): ") for text in ("설치 계정 이름", "설치 계정 암호"))
    require(name and word and not re.search(r"[\0\r\n]", name + word), "empty login")
    return name, word


def write(departure, revocations):
    """Names the departure that the ledger already holds. This never applies one."""
    departure, revocations = (secure(Path(p)) for p in (departure, revocations))
    raw = read(departure / "approval.json")
    proposal = loads(raw)
    state, _, journal, members, gone = now()
    batch, node = journal["batchDigest"], proposal["removedNodeId"]
    require(proposal["purpose"] in PURPOSES and proposal["batchSHA256"] == batch and gone == [node],
            "this approval is not a departure of this renewal")
    read(revocations)
    doc = dict(batch=batch, approval=digest(raw), node=node, departure=str(departure), revocations=str(revocations),
               tenant=proposal["tenant"], epoch=proposal["epoch"])
    require(ledger(doc, state) == members - {node}, "the remaining nodes differ")
    put(folder(HOME) / (batch + ".json"), canonical(doc))
    require(departed(batch) == doc, "departure note differs")
    print("DEPARTURE_NOTED", node, batch)


# ---- the relay's side. It never sees the login. It can only ask the window one of these fixed things.

def ask(kind, batch, value, receipt=None, wait=CHILD):
    """fleet NONCE | permit SLOT | stage SLOT RECEIPT_SHA256 | roster STEP. Returns the product's own answer."""
    require(departed(batch) is not None, "no departure here")
    question = dict(kind=kind, batch=batch, value=value, receipt=receipt, number=secrets.token_hex(16), at=time.time())
    with socket.socket(socket.AF_UNIX) as line:
        line.settimeout(wait)
        try:
            line.connect(str(RUN / "window"))
        except (FileNotFoundError, ConnectionRefusedError):
            raise Missing("DEPARTURE: open the departure window on PC3 first (NB-46w).") from None
        line.sendall(canonical(question) + b"\n")
        raw = b""
        while part := line.recv(65536):
            raw += part
            require(len(raw) <= 2 * LIMIT, "oversized answer")
    require(raw, "the departure window closed before it answered. Open it again and repeat the same step")
    answer = loads(raw)
    if answer["ok"] is not True:
        raise Missing("DEPARTURE: the window on PC3 refused this step. Read its last line there.")
    return bytes.fromhex(answer["out"])


def roster(batch, step):
    """What the relay asks before each stop permit. Without a departure this is the product's command, unchanged."""
    require(HEX.fullmatch(batch) and step in STEPS, "unknown operation")
    if departed(batch) is None:
        os.execv(str(secure(ENDPOINT)), [str(ENDPOINT), "roster", batch, step])
    sys.stdout.buffer.write(ask("roster", batch, step, wait=55))


def measure():
    """Started by the one forced command of NB-175c. Carries lines between the signer's machine and the window."""
    door, far = sys.stdin.buffer.raw, sys.stdout.buffer.raw
    _, _, journal, _, _ = now()
    batch = journal["batchDigest"]
    require(departed(batch) is not None, "no departure here")
    until, scope = boot() + 30, b""
    while not scope.endswith(b"\n"):
        require(select.select([door], [], [], max(0, until - boot()))[0], "no scope arrived")
        part = door.read(1)         # the next line may already be there
        require(part, "no scope arrived")
        scope += part
        require(len(scope) <= 2048, "unknown scope")
    slots = {node: slot for slot, node in loads(read(SCOPE))["nodes"].items()}
    question = dict(kind="measure", batch=batch, value=slots[loads(scope)["node"]], receipt=digest(scope),
                    number=secrets.token_hex(16), at=time.time())
    with socket.socket(socket.AF_UNIX) as line:
        line.settimeout(20)
        try:
            line.connect(str(RUN / "measure"))
        except (FileNotFoundError, ConnectionRefusedError):
            raise Missing("DEPARTURE: open the departure window on PC3 first (NB-46w).") from None
        line.sendall(canonical(question) + b"\n")
        require(line.recv(1) == b"+", "the window on PC3 refused this measurement. Read its last line there")
        line.sendall(scope)
        until, both = boot() + SESSION, [door, line]
        while True:
            ready = select.select(both, [], [], max(0, until - boot()))[0]
            require(ready, "measurement took too long")
            if line in ready:
                part = line.recv(65536)
                if not part:
                    return          # the window ended it. The product on the other machine knows whether that was early
                while part:
                    part = part[far.write(part):]
            if door in ready:
                part = door.read(65536)
                if part:
                    line.sendall(part)
                else:
                    line.shutdown(socket.SHUT_WR)
                    both = [line]


# ---- the owner's side

def guarded():
    """Before anything is typed: no swap, no core dump, no sleep while this window is open."""
    libc = ctypes.CDLL(None, use_errno=True)
    # A limit of 1 also stops a dump that core_pattern would hand to a program. 0 does not.
    import resource
    resource.setrlimit(resource.RLIMIT_CORE, (1, 1))
    require(libc.prctl(4, 0) == 0 and libc.prctl(3) == 0, "memory could still be dumped")      # PR_SET/GET_DUMPABLE
    line, = [row for row in Path("/proc/self/cgroup").read_text().splitlines() if row.startswith("0::")]
    group = Path("/sys/fs/cgroup" + line[3:])
    require((group / "memory.swap.max").read_text().strip() == "0", "memory could still be swapped")
    # Only this window and its commands are in the group, so the end can take all of them at once.
    require(re.fullmatch(r"run-[A-Za-z0-9-]+[.]scope", group.name) and (group / "cgroup.kill").exists(), "the window has no group of its own")

    def tick(*_):
        if boot() >= START + MOST - HARD:
            try:
                (group / "cgroup.kill").write_text("1")
            finally:
                os._exit(3)
    signal.signal(signal.SIGALRM, tick)
    signal.setitimer(signal.ITIMER_REAL, 1, 1)
    awake()


def awake():
    """Our parent is systemd-inhibit. It must still be holding the block against sleep and hibernation."""
    raw = subprocess.run(["/usr/bin/busctl", "--json=short", "call", "org.freedesktop.login1", "/org/freedesktop/login1",
                          "org.freedesktop.login1.Manager", "ListInhibitors"], stdin=subprocess.DEVNULL, capture_output=True,
                         timeout=10, check=True).stdout
    require(any("sleep" in what.split(":") and mode == "block" and uid == 0 and pid == os.getppid()
                for what, _, _, mode, uid, pid in json.loads(raw)["data"][0]), "sleep is not blocked")


class Journal:
    """What was asked and how it ended. A number is on the disk before its command starts."""

    def __init__(self, batch):
        self.path, self.seen, self.open, self.last, self.broken = HOME / (batch + ".log"), set(), None, {}, False
        if os.path.lexists(self.path):
            info = secure(self.path).lstat()
            require(info.st_uid == 0 and info.st_mode & 0o777 == 0o600 and info.st_nlink == 1, "window record is not private")
            rows = self.path.read_bytes().split(b"\n")
            if rows.pop():      # the writing of this line was cut. A begin had not started its command; any other leaves its begin open
                with open(self.path, "ab") as out:
                    out.write(b"\n")
            for raw in rows:
                try:
                    self.take(loads(raw))
                except ValueError:
                    continue
        else:
            put(self.path, b"{}\n")

    def take(self, row):
        if row.get("number"):
            self.seen.add(row["number"])
            self.open = row if row["event"] == "begin" else None
            if row["event"] == "done":
                self.last[row["kind"], row["value"]] = row["at"]

    def add(self, event, **more):
        row = dict(more, event=event, at=int(time.time()))
        try:
            require(not self.broken, "")            # never a second line behind a torn one
            with open(self.path, "ab") as out:
                out.write(canonical(row) + b"\n")
                out.flush()
                os.fsync(out.fileno())
        except (OSError, Told):
            self.broken = True
            raise Stop("the record of this window could not be written. Nothing more is done here") from None
        self.take(row)


class Window:
    def __init__(self):
        self.end = START + MOST - SPARE
        self.state, self.bundle, journal, members, _ = now()
        self.batch = journal["batchDigest"]
        self.doc = departed(self.batch)
        require(self.doc is not None, "no departure in this renewal. The window is not needed")
        self.ids = loads(read(SCOPE))["nodes"]
        require(sorted(self.ids) == list(SLOTS) and len(set(self.ids.values())) == 5 and members <= set(self.ids.values()),
                "wrong slot map")
        self.rest = members - {self.doc["node"]}
        self.first = (FIRST / self.batch).is_dir()
        self.step = "install" if journal["phase"] in INSTALLING else "finalize"
        self.kinds = [k for k in STEPS[self.step] if k != "measure" or self.first]
        self.answers = {}
        self.log = Journal(self.batch)

    def left(self):
        return self.end - boot()

    def staged(self):
        _, _, journal, _, gone = now()
        require(journal["batchDigest"] == self.batch and journal["phase"] in (INSTALLING if self.step == "install" else ("switched",))
                and gone == [self.doc["node"]], "this renewal is no longer in the stage of this window")
        return set(journal["stagedNodeIds"])

    def still(self, kind, slot=None):
        """Right before every command: note, ledger, members, stage and the time of the signed confirmation."""
        require(departed(self.batch) == self.doc and ledger(self.doc, self.state) == self.rest, "the departure changed")
        words = [sys.executable, "-B", str(secure(CHECK)), "departure", kind, self.batch, *([slot] if slot else [])]
        env = dict(PATH="/usr/bin:/bin", PYTHONPATH=f"{BASE / 'tools'}:{BASE / 'deploy/lan'}")
        require(subprocess.run(words, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=30).returncode == 0,
                "the signed confirmation does not allow this step now")
        return self.staged()

    def quiet(self):
        """The command is over only when the database has no session of this login any more."""
        until = boot() + 15
        try:
            while sessions(self.state, self.login[0]):
                require(boot() <= until, "")
                time.sleep(0.3)
        except Exception:
            raise Stop("the end of the last database session was not seen. Nothing more is done here") from None

    def known(self):
        """The login itself, and the closed assignments, before the doors open. Each command proves the departure again."""
        import lan_pilot as pilot
        saved = pilot.load(self.state)
        with pilot.psycopg.connect(saved["adminDSN"], user=self.login[0], password=self.login[1], connect_timeout=5) as conn:
            conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (self.doc["tenant"],))
            closed = conn.execute("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s", (self.doc["tenant"],)).fetchone()
            conn.rollback()
        require(closed == (True,), "assignments are not closed")
        self.quiet()

    def listed(self, step, seconds):
        """The product's roster with the departure."""
        env = dict(PATH="/usr/bin:/bin", LC_ALL="C.UTF-8")
        child = piped([secure(ENDPOINT), "roster", self.batch, step], self.login, self.doc, stdin=subprocess.DEVNULL, env=env)
        try:
            out, err = child.communicate(timeout=max(1, seconds))
        finally:
            end(child)
        return child.returncode, out, err

    def expected(self, kind, step, out):
        """Of a roster only its own four fields, and only the members that we expect."""
        if kind != "roster":
            return 0 < len(out) <= LIMIT
        try:
            answer = loads(out)
            return (set(answer) == {"batch", "action", "active", "closed"} and answer["batch"] == self.batch and answer["action"] == step
                    and answer["active"] == sorted(self.rest) and type(answer["closed"]) is list and self.doc["node"] in answer["closed"]
                    and all(type(n) is str and NODE.fullmatch(n) for n in answer["closed"]))
        except (ValueError, TypeError):
            return False

    def settle(self):
        """A command whose end we never saw. Nothing new starts before its effect is read from the product's own record."""
        row = self.log.open
        if row is None:
            return
        import lan_pilot as pilot
        self.quiet()
        try:
            with pilot.leaf_writer(self.state / "leaf-rotation.lock"):      # nobody is writing any more
                done = row["kind"] == "stage" and self.ids[row["value"]] in now()[2]["stagedNodeIds"]
        except Exception:
            raise Stop("the result of the last command could not be read. Nothing more is done here") from None
        keep = {k: row[k] for k in ("number", "kind", "value", "receipt")}
        # A permit or a fleet check changes nothing in the ledger. It may have been signed, so it counts as given.
        self.log.add("done" if done or row["kind"] != "stage" else "not-done", **keep, settled=True)
        print("SETTLED", row["kind"], row["value"][:8], "반영됨" if done else "반영되지 않음" if row["kind"] == "stage" else
              "나갔을 수 있으므로 나간 것으로 셈", flush=True)
        return done

    def words(self, kind, value, receipt):
        """The only three commands that go through --installation-login. Nothing of the question reaches them except a checked slot or nonce."""
        fleet = ("node_fleet_preflight.py", "--state", self.state, "--bundle", self.bundle)
        if kind == "fleet":
            proofs = secure(PROOFS / value)
            require({p.name for p in proofs.iterdir()} == {node + ".json" for node in self.rest},
                    "observations of every remaining node required")
            return (*fleet, "--proofs", proofs, "--nonce", value)
        if kind == "permit":
            return (*fleet, "--checked", secure((FIRST if self.first else PLANS) / self.batch / "checked.json"),
                    "--node", self.ids[value])
        path = FILES / self.batch / "receipts" / (value + ".json") if self.first else \
            PLANS / self.batch / "install" / value / "issue/accepted.json"
        raw = read(path)
        require(digest(raw) == receipt and loads(raw)["nodeId"] == self.ids[value], "another receipt")
        return ("lan_pilot.py", "--state", self.state, "stage-leaf-rotation-batch", "--bundle", self.bundle, "--node-receipt", path)

    def asked(self, raw, door):
        """One of the fixed questions, new, recent, for this batch and for a door and a stage that know it."""
        q = loads(raw)
        require(set(q) == {"kind", "batch", "value", "receipt", "number", "at"} and q["batch"] == self.batch
                and type(q["at"]) is float and re.fullmatch("[0-9a-f]{32}", q["number"]), "unknown question")
        kind, value, receipt = q["kind"], q["value"], q["receipt"]
        require(type(kind) is str and kind in DOORS[door], "unknown question")
        require(kind in self.kinds, "not in this stage")
        require(type(value) is str and ((kind == "fleet" and HEX.fullmatch(value) and receipt is None)
                or (kind == "permit" and value in SLOTS and receipt is None)
                or (kind == "roster" and value == self.step and receipt is None)
                or (kind in ("stage", "measure") and value in SLOTS and type(receipt) is str and HEX.fullmatch(receipt))),
                "unknown question")
        require(kind in ("fleet", "roster") or self.ids[value] in self.rest, "not a remaining node")
        require(-2 <= time.time() - q["at"] <= OLD, "old question")
        require(q["number"] not in self.log.seen, "used question")
        return q

    def handle(self, q):
        """Returns the answer and whether this was new, valid work."""
        kind, value, receipt = q["kind"], q["value"], q["receipt"]
        kept = self.answers.get((kind, value, receipt))
        staged = self.still(kind, value if value in SLOTS else None)
        if value in SLOTS and self.ids[value] in staged:
            require(kind == "stage", "already recorded")
            self.words(kind, value, receipt)
            return b"{}", False
        if kept and boot() < kept[1]:
            return kept[0], False           # the same work again: the same answer, no second command
        before = self.log.last.get((kind, value))
        require(kind not in LIVE or before is None or not 0 <= time.time() - before <= LIVE[kind],
                "an earlier answer may still be valid. Wait for it to expire")
        words = None if kind == "roster" else self.words(kind, value, receipt)
        require(time.time() - q["at"] <= OLD and self.left() > 5, "no time left for this question")
        mark = dict(number=q["number"], kind=kind, value=value, receipt=receipt)
        self.log.add("begin", **mark)
        began = boot()
        try:
            code, out, err = self.listed(value, min(40, self.left() - 2)) if words is None else \
                product(*words, doc=self.doc, login=self.login, seconds=min(CHILD, self.left() - 2))
        except subprocess.TimeoutExpired:
            # The number stays open in the record. Only a new window, after reading the product's record, goes on.
            raise Stop("the command was stopped at its time limit. Open the window again") from None
        except Exception:
            raise Stop("the result of the last command is not known. Open the window again") from None
        self.quiet()
        good = code == 0 and self.expected(kind, value, out)
        if not good:
            # A failed command may have recorded the receipt all the same. Only the product's record says so, not its exit.
            if kind == "stage":
                if self.settle():
                    return b"{}", True
            else:                   # an answer that came but is not as expected may have been signed: it counts as given
                self.log.add("refused" if code else "done", **mark, why=reason(err) if code else "unexpected answer")
            raise Told("product: " + reason(err) if code else "unexpected answer")
        self.log.add("done", **mark)
        if kind in LIVE:
            self.answers = {k: v for k, v in self.answers.items() if k[0] != kind or k[1] != value}
            self.answers[kind, value, receipt] = (out, began + LIVE[kind] - 5)
        return out, True

    def sample(self, raw, slot):
        """One measurement as the signer's product reads it. Its fields are fixed and name this departure."""
        doc = loads(raw)
        require(set(doc) == SAMPLE and doc["departure"] == self.doc["approval"] and type(doc["isolation"]) is dict
                and doc["isolation"].get("device") == self.doc["node"] and type(doc["checkpoint"]) is str
                and HEX.fullmatch(doc["checkpoint"]) and type(doc["expected"]) is dict
                and doc["expected"].get("nodeId") == self.ids[slot], "unexpected measurement")

    def measured(self, line, q):
        """The product's own measurement over one connection: measure as often as asked, then final and close."""
        slot, until = q["value"], boot() + min(SESSION, self.left() - 5)
        self.still("measure", slot)
        require(time.time() - q["at"] <= OLD and self.left() > 20, "no time left for this question")
        line.sendall(b"+")
        raw = line_of(line, min(until, boot() + 5), 2048)
        scope = loads(raw)
        require(digest(raw) == q["receipt"] and set(scope) == {"operation", "node", "batch", "tenant", "epoch", "generation"}
                and (scope["node"], scope["batch"], scope["tenant"], scope["epoch"])
                == (self.ids[slot], self.batch, self.doc["tenant"], self.doc["epoch"])
                and type(scope["operation"]) is str and re.fullmatch("[0-9a-f-]{36}", scope["operation"])
                and type(scope["generation"]) is int, "another scope")
        mark = {k: q[k] for k in ("number", "kind", "value", "receipt")}
        require(time.time() - q["at"] <= OLD and self.left() > 15, "no time left for this question")
        self.log.add("begin", **mark)
        env = dict(PATH="/usr/bin:/bin", HOME="/root", LC_ALL="C.UTF-8", PYTHONPATH=":".join(SOURCES))
        try:
            child = piped([sys.executable, "-B", secure(NORMAL / "deploy/lan/node_first_release_cli.py"), "serve", "--state", self.state,
                           "--batch", self.bundle, "--commits", secure(FILES / self.batch / "commits")], self.login, self.doc,
                          stdin=subprocess.PIPE, env=env, bufsize=0)
        except Exception:
            raise Stop("the result of the last command is not known. Open the window again") from None
        last, count, good, why = None, 0, False, "ended early"
        try:
            child.stdin.write(raw)
            while last != b'"close"\n':
                # After the last sample the product itself waits two seconds for the end, with its locks held.
                limit = min(until, boot() + 2) if last == b'"final"\n' else until
                while line not in (ready := select.select([line, sys.stdin], [], [], max(0, min(1, limit - boot())))[0]):
                    require(boot() < limit and child.poll() is None, "measurement took too long")
                    if sys.stdin in ready:
                        sys.stdin.readline()
                        raise Stop("사용자가 닫음")
                word = line_of(line, min(limit, boot() + 2), 16)
                require(word in ((b'"close"\n',) if last == b'"final"\n' else (b'"measure"\n', b'"final"\n', b'"close"\n')), "unknown question")
                if word != b'"close"\n':
                    count += 1
                    require(count <= SAMPLES, "too many measurements")
                    self.still("measure", slot)
                child.stdin.write(word)
                if word != b'"close"\n':
                    answer, stop = b"", min(until, boot() + 14)
                    while not answer.endswith(b"\n"):
                        require(select.select([child.stdout], [], [], max(0, stop - boot()))[0], "measurement took too long")
                        part = os.read(child.stdout.fileno(), FRAME)
                        require(part, "the product ended the measurement")
                        answer += part
                        require(len(answer) <= FRAME, "unexpected measurement")
                    self.sample(answer, slot)
                    line.settimeout(max(0.01, min(3, until - boot())))
                    line.sendall(answer)
                done, last = last, word
            good = child.wait(timeout=5) == 0 and done == b'"final"\n'
            why = None if good else "ended without a last sample"
        except (OSError, subprocess.TimeoutExpired):
            pass
        finally:
            early = child.poll() not in (None, 0)
            end(child)
            if early:
                why = reason(child.stderr.read(FRAME))
            for pipe in (child.stdin, child.stdout, child.stderr):
                try:
                    pipe.close()
                except OSError:
                    pass
            self.quiet()        # not seen: the number stays open in the record and the window closes
            self.log.add("done" if good else "refused", **mark, **({} if good else {"why": why or "ended early"}))
        require(good, "measurement: " + str(why))

    def one(self, line, door):
        new, answer = False, None
        try:
            _, uid, _ = struct.unpack("3i", line.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            require(uid == 0, "not from root")
            began = boot()
            q = self.asked(line_of(line, began + 3, 2048), door)
            if door == "measure":
                self.measured(line, q)
                new = True
            else:
                out, new = self.handle(q)
                answer = dict(ok=True, out=out.hex())
            print(time.strftime("%H:%M:%S"), q["kind"], q["value"][:8], "OK" if new else "AGAIN", f"{boot() - began:.1f}s", flush=True)
        except Stop:
            raise
        except Exception as error:
            if self.log.open is not None:       # something began and its end is not in the record
                raise Stop("the result of the last command is not known. Open the window again") from None
            # Our own short sentences or the name of an error. Never a text of the product or the database.
            text = str(error) if type(error) in (Told, Missing) else type(error).__name__
            print(time.strftime("%H:%M:%S"), "REFUSED", text, flush=True)
            answer = None if door == "measure" else dict(ok=False, out="")
        try:
            if answer is not None:
                line.settimeout(3)
                line.sendall(canonical(answer))
        except OSError:
            pass
        return new

    def run(self):
        import fcntl
        folder(RUN)
        with open(RUN / "lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            guarded()
            self.still("fleet" if self.step == "install" else "roster")
            self.login = ask_login()
            require(self.left() > 30, "too long without a login. Open the window again")
            require(not sessions(self.state, self.login[0]), "another session of this login is open. Close it first")
            self.known()
            self.settle()
            if not self.first:
                code, out, _ = self.listed(self.step, min(40, self.left()))
                self.quiet()
                require(code == 0 and self.expected("roster", self.step, out), "the product refused the departure")
            why, rest, doors = "상한 60분", None, {}
            try:
                for name in DOORS:
                    (RUN / name).unlink(missing_ok=True)
                    if name == "window" or "measure" in self.kinds:
                        doors[door := socket.socket(socket.AF_UNIX)] = name
                        door.bind(str(RUN / name))
                        os.chmod(RUN / name, 0o600)
                        door.listen(4)
                self.log.add("open")
                print("DEPARTURE_WINDOW_OPEN", "설치" if self.step == "install" else "마감",
                      "최대 60분, 새 일이 15분 없으면 닫힙니다. 먼저 닫으려면 Enter", flush=True)
                quiet, parent = boot() + IDLE, os.getppid()
                while self.left() > 5:
                    staged = self.staged()
                    if self.step == "install" and self.rest <= staged:
                        why = "남은 노드의 설치가 모두 기록됨"
                        break
                    if boot() > quiet:
                        why = "15분 동안 새 일이 없음"
                        break
                    require(os.getppid() == parent, "sleep is no longer blocked")
                    ready = select.select([*doors, sys.stdin], [], [], 1)[0]
                    if sys.stdin in ready:
                        sys.stdin.readline()
                        why = "사용자가 닫음"
                        break
                    for door in ready:
                        awake()
                        line = door.accept()[0]
                        with line:
                            if self.one(line, doors[door]):
                                quiet = boot() + IDLE
            except Stop as stop:
                why = str(stop)
            finally:
                for door, name in doors.items():
                    door.close()
                    (RUN / name).unlink(missing_ok=True)
                name, self.login, self.answers = self.login[0], None, {}
                until = boot() + 15
                try:
                    while (rest := sessions(self.state, name)) and boot() < until:
                        time.sleep(0.5)
                except Exception:
                    rest = True         # not seen is not gone
                try:
                    self.log.add("close")
                except Stop:
                    pass                # said below, after the sessions
            require(not rest, f"창은 닫혔지만({why}) DB 접속이 끝난 것을 확인하지 못했습니다. 알려 주세요")
            require(not self.log.broken, f"창은 닫혔지만({why}) 기록을 쓰지 못했습니다. 디스크를 확인하고 알려 주세요")
        print("DEPARTURE_WINDOW_CLOSED", why)


def serve(*inner):
    """Starts itself again inside a group without swap and under a block against sleep."""
    if inner != ("inside",):
        require(not inner and sys.stdin.isatty(), "only in the owner's own window, without further words")
        os.execv("/usr/bin/systemd-run", ["systemd-run", "--quiet", "--scope", "-p", "MemorySwapMax=0",
                                          "-p", f"RuntimeMaxSec={MOST - HARD + 1}", "-p", "TimeoutStopSec=4",
                                          "/usr/bin/systemd-inhibit", "--what=sleep:idle:handle-lid-switch", "--mode=block",
                                          "--who=sv-departure", "--why=renewal", sys.executable, "-B", str(Path(__file__).resolve()),
                                          "serve", "inside"])
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, lambda *_: sys.exit(1))
    Window().run()


def stage(slot, receipt):
    require(slot in SLOTS and HEX.fullmatch(receipt), "slot and receipt number required")
    ask("stage", now()[2]["batchDigest"], slot, receipt)
    print("STAGED", slot, receipt)


def gone(batch):
    """For closing the folders. A departure that came only after the closing has no note."""
    require(HEX.fullmatch(batch), "wrong batch")
    path = HOME / (batch + ".json")
    if os.path.lexists(path):
        doc = private(path)
        require(set(doc) == KEYS and doc["batch"] == batch and NODE.fullmatch(doc["node"]), "departure note is for another renewal")
        print(doc["node"])


if __name__ == "__main__":
    os.umask(0o077)
    try:
        require(os.geteuid() == 0, "root only")
        {"write": write, "serve": serve, "stage": stage, "gone": gone, "roster": roster, "measure": measure}[sys.argv[1]](*sys.argv[2:])
    except (Exception, KeyboardInterrupt) as error:
        sys.exit("중단: " + (str(error) if type(error) in (Told, Missing, Stop) else type(error).__name__))
