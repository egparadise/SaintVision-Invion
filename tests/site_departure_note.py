"""PC3 only, root only. One member left during a renewal. The remaining ones are finished through this file.

departure_note.py write DEPARTURE REVOCATIONS    once, after the departure is applied (NB-45b)
departure_note.py serve                          the owner's own window while the remaining nodes are installed (NB-46w)
departure_note.py stage SLOT RECEIPT_SHA256      first renewal only, in place of the stage command of NB-140
departure_note.py gone BATCH                     the node ID that the note of this batch names, or nothing

The note only names one departure of one batch. It proves nothing. The product checks the approval, the isolation,
the revocation and the roster against its own ledger in every command, and so does the window before every command.
The installation login is typed once into the window. It stays in that process and goes to the product by pipe only.
The window does three fixed things for the relay: one fleet check, one install permit, one recorded receipt.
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
sys.path[:0] = [str(BASE / "tools"), str(BASE / "deploy/lan")]
from node_transition_approval import HEX, NODE, TRUST, digest, require, secure, unique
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
OLD = 25                    # seconds after which a question is no longer answered
CHILD = 100                 # seconds for one product command, never beyond the end of the window
LIVE = {"permit": 60, "fleet": 600}     # how long the product itself accepts the answer
SLOTS = ("node1", "node2", "node3", "node4", "node5")
PURPOSES = ("saintvision/renewal-revoked-install/v1", "saintvision/renewal-revoked-switched/v1")
KEYS = {"batch", "approval", "node", "departure", "revocations", "tenant", "epoch"}


class Missing(ValueError):
    """The owner has to do something on PC3 first. This text may be shown on the other machines."""


def boot():
    """Keeps counting while the machine sleeps."""
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def read(path):
    path = secure(Path(path))
    info = path.lstat()
    require(path.is_file() and info.st_nlink == 1 and 0 < info.st_size <= LIMIT, "one regular file required")
    return path.read_bytes()


def loads(raw):
    doc = json.loads(raw, object_pairs_hook=unique)
    require(type(doc) is dict, "unexpected document")
    return doc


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


def product(script, *words, doc, login, seconds=CHILD):
    """One product command with both departure arguments. The login goes in by pipe and nowhere else."""
    args = [sys.executable, str(secure(NORMAL / "tools" / script)), *map(str, words), "--departure", doc["departure"],
            "--revocations", doc["revocations"], "--installation-login", "-", "--stopped-node", doc["node"]]
    with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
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


# ---- the relay's side. It never sees the login. It can only ask the window one of three fixed things.

def ask(kind, batch, value, receipt=None, wait=CHILD):
    """fleet NONCE | permit SLOT | stage SLOT RECEIPT_SHA256. Returns the product's own answer."""
    require(departed(batch) is not None, "no departure here")
    question = dict(kind=kind, batch=batch, value=value, receipt=receipt, number=secrets.token_hex(16), at=time.time())
    with socket.socket(socket.AF_UNIX) as line:
        line.settimeout(wait)
        try:
            line.connect(str(RUN / "window"))
        except (FileNotFoundError, ConnectionRefusedError):
            raise Missing("DEPARTURE: open the departure window on PC3 first (NB-46w).") from None
        line.sendall(canonical(question))
        line.shutdown(socket.SHUT_WR)
        raw = b""
        while part := line.recv(65536):
            raw += part
            require(len(raw) <= 2 * LIMIT, "oversized answer")
    require(raw, "the departure window closed before it answered. Open it again and repeat the same step")
    answer = loads(raw)
    if answer["ok"] is not True:
        raise Missing("DEPARTURE: the window on PC3 refused this step. Read its last line there.")
    return bytes.fromhex(answer["out"])


# ---- the owner's side

def guarded():
    """Before anything is typed: no swap, no core dump, no sleep while this window is open."""
    libc = ctypes.CDLL(None, use_errno=True)
    # A limit of 1 also stops a dump that core_pattern would hand to a program. 0 does not.
    import resource
    resource.setrlimit(resource.RLIMIT_CORE, (1, 1))
    require(libc.prctl(4, 0) == 0 and libc.prctl(3) == 0, "memory could still be dumped")      # PR_SET/GET_DUMPABLE
    line, = [row for row in Path("/proc/self/cgroup").read_text().splitlines() if row.startswith("0::")]
    require(Path("/sys/fs/cgroup" + line[3:] + "/memory.swap.max").read_text().strip() == "0", "memory could still be swapped")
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
        self.path, self.seen, self.open, self.last = HOME / (batch + ".log"), set(), None, {}
        if os.path.lexists(self.path):
            info = secure(self.path).lstat()
            require(info.st_uid == 0 and info.st_mode & 0o777 == 0o600 and info.st_nlink == 1, "window record is not private")
            rows = self.path.read_bytes().split(b"\n")
            if rows.pop():      # the power went while this line was written; its command had not started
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
        with open(self.path, "ab") as out:
            out.write(canonical(row) + b"\n")
            out.flush()
            os.fsync(out.fileno())
        self.take(row)


class Window:
    def __init__(self):
        self.end = boot() + MOST
        self.state, self.bundle, journal, members, _ = now()
        self.batch = journal["batchDigest"]
        self.doc = departed(self.batch)
        require(self.doc is not None, "no departure in this renewal. The window is not needed")
        self.ids = loads(read(SCOPE))["nodes"]
        require(sorted(self.ids) == list(SLOTS) and len(set(self.ids.values())) == 5 and members <= set(self.ids.values()),
                "wrong slot map")
        self.rest = members - {self.doc["node"]}
        self.first = (FIRST / self.batch).is_dir()
        self.answers = {}
        self.log = Journal(self.batch)

    def left(self):
        return self.end - boot()

    def staged(self):
        _, _, journal, _, gone = now()
        require(journal["batchDigest"] == self.batch and journal["phase"] in ("prepared", "staging", "staged")
                and gone == [self.doc["node"]], "this renewal is no longer in its installation stage")
        return set(journal["stagedNodeIds"])

    def still(self, kind, slot=None):
        """Right before every command: note, ledger, members, stage and the time of the signed confirmation."""
        require(departed(self.batch) == self.doc and ledger(self.doc, self.state) == self.rest, "the departure changed")
        words = [sys.executable, "-B", str(secure(CHECK)), "departure", kind, self.batch, *([slot] if slot else [])]
        env = dict(PATH="/usr/bin:/bin", PYTHONPATH=f"{BASE / 'tools'}:{BASE / 'deploy/lan'}")
        require(subprocess.run(words, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=30).returncode == 0,
                "the signed confirmation does not allow this step now")
        return self.staged()

    def settle(self):
        """A command whose end we never saw. Nothing new starts before its effect is read from the product's own record."""
        row = self.log.open
        if row is None:
            return
        import lan_pilot as pilot
        until = boot() + 15
        while sessions(self.state, self.login[0]) - self.others:
            require(boot() < until, "a database session of the last command is still open")
            time.sleep(0.5)
        with pilot.leaf_writer(self.state / "leaf-rotation.lock"):      # nobody is writing any more
            done = row["kind"] == "stage" and self.ids[row["value"]] in self.staged()
        keep = {k: row[k] for k in ("number", "kind", "value", "receipt")}
        # A permit or a fleet check changes nothing in the ledger. It may have been signed, so it counts as given.
        self.log.add("done" if done or row["kind"] != "stage" else "not-done", **keep, settled=True)
        print("SETTLED", row["kind"], row["value"][:8], "반영됨" if done else "반영되지 않음" if row["kind"] == "stage" else "", flush=True)

    def words(self, kind, value, receipt):
        """The only three commands. Nothing of the question reaches them except a checked slot or nonce."""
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

    def handle(self, raw):
        """Returns the answer and whether this was new, valid work."""
        q = loads(raw)
        require(set(q) == {"kind", "batch", "value", "receipt", "number", "at"} and q["batch"] == self.batch
                and type(q["at"]) is float and re.fullmatch("[0-9a-f]{32}", q["number"]), "unknown question")
        kind, value, receipt = q["kind"], q["value"], q["receipt"]
        require(type(value) is str and ((kind == "fleet" and HEX.fullmatch(value) and receipt is None)
                or (kind == "permit" and value in SLOTS and receipt is None)
                or (kind == "stage" and value in SLOTS and type(receipt) is str and HEX.fullmatch(receipt))), "unknown question")
        require(kind == "fleet" or self.ids[value] in self.rest, "not a remaining node")
        require(-2 <= time.time() - q["at"] <= OLD, "old question")
        require(q["number"] not in self.log.seen, "used question")
        kept = self.answers.get((kind, value, receipt))
        staged = self.still(kind, None if kind == "fleet" else value)
        if kept and boot() < kept[1]:
            return kept[0], False           # the same work again: the same answer, no second command
        if kind != "fleet" and self.ids[value] in staged:
            require(kind == "stage", "already recorded")
            self.words(kind, value, receipt)
            return b"{}", False
        before = self.log.last.get((kind, value))
        require(kind == "stage" or before is None or not 0 <= time.time() - before <= LIVE[kind],
                "an earlier answer may still be valid. Wait for it to expire")
        words = self.words(kind, value, receipt)
        require(time.time() - q["at"] <= OLD and self.left() > 5, "no time left for this question")
        mark = dict(number=q["number"], kind=kind, value=value, receipt=receipt)
        self.log.add("begin", **mark)
        began = boot()
        try:
            code, out, err = product(*words, doc=self.doc, login=self.login, seconds=min(CHILD, self.left() - 2))
        except subprocess.TimeoutExpired:
            self.settle()
            raise ValueError("the command was stopped at its time limit") from None
        if code:
            known = re.search(rb"[(]([A-Za-z]{1,40})[)]\s*$|^([A-Za-z]{1,40}): ", err.strip().split(b"\n")[-1])
            # A refusal leaves nothing behind, but only the product's record can say so for a receipt.
            self.settle() if kind == "stage" else self.log.add("refused", **mark)
            raise ValueError("product: " + ((known[1] or known[2]).decode() if known else "refused"))
        require(0 < len(out) <= LIMIT, "unexpected answer")
        self.log.add("done", **mark)
        if kind in LIVE:
            self.answers = {k: v for k, v in self.answers.items() if k[0] != kind or k[1] != value}
            self.answers[kind, value, receipt] = (out, began + LIVE[kind] - 5)
        return out, True

    def one(self, line):
        new, kind = False, "?"
        try:
            line.settimeout(3)
            _, uid, _ = struct.unpack("3i", line.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            require(uid == 0, "not from root")
            raw = b""
            while part := line.recv(4096):
                raw += part
                require(len(raw) <= 2048, "unknown question")
            began = boot()
            out, new = self.handle(raw)
            kind = " ".join(str(loads(raw)[k])[:8] for k in ("kind", "value"))
            print(time.strftime("%H:%M:%S"), kind, "OK" if new else "AGAIN", f"{boot() - began:.1f}s", flush=True)
            answer = dict(ok=True, out=out.hex())
        except Exception as error:
            # Our own short sentences or the name of an error. Never a text of the product or the database.
            text = str(error) if type(error) in (ValueError, Missing) else type(error).__name__
            print(time.strftime("%H:%M:%S"), "REFUSED", text, flush=True)
            answer = dict(ok=False, out="")
        try:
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
            self.still("fleet")
            self.login = ask_login()
            self.others = set()
            require(not sessions(self.state, self.login[0]), "another session of this login is open. Close it first")
            self.settle()
            code, out, _ = product("lan_pilot.py", "--state", self.state, "authorize-renewal-departure", "--bundle", self.bundle,
                                   "--check", doc=self.doc, login=self.login, seconds=min(CHILD, self.left()))
            # The product checks the isolation, the closed assignments, the revocation and the members in this command.
            require(code == 0 and loads(out)["confirm"] == self.doc["approval"]
                    and set(loads(out)["remaining"]) == self.rest, "the product refused the login or the departure")
            path = RUN / "window"
            path.unlink(missing_ok=True)
            why = "상한 60분"
            with socket.socket(socket.AF_UNIX) as door:
                door.bind(str(path))
                os.chmod(path, 0o600)
                door.listen(4)
                self.log.add("open")
                print("DEPARTURE_WINDOW_OPEN 최대 60분, 새 일이 15분 없으면 닫힙니다. 먼저 닫으려면 Enter", flush=True)
                try:
                    quiet = boot() + IDLE
                    parent = os.getppid()
                    while self.left() > 5:
                        if self.rest <= self.staged():
                            why = "남은 노드의 설치가 모두 기록됨"
                            break
                        if boot() > quiet:
                            why = "15분 동안 새 일이 없음"
                            break
                        require(os.getppid() == parent, "sleep is no longer blocked")
                        ready = select.select([door, sys.stdin], [], [], 1)[0]
                        if sys.stdin in ready:
                            sys.stdin.readline()
                            why = "사용자가 닫음"
                            break
                        if door in ready:
                            awake()
                            line = door.accept()[0]
                            with line:
                                if self.one(line):
                                    quiet = boot() + IDLE
                finally:
                    path.unlink(missing_ok=True)
                    name, self.login, self.answers = self.login[0], None, {}
                    until = boot() + 15
                    while (rest := sessions(self.state, name)) and boot() < until:
                        time.sleep(0.5)
                    self.log.add("close")
            require(not rest, "창은 닫혔지만 DB 접속이 남았습니다. 알려 주세요")
        print("DEPARTURE_WINDOW_CLOSED", why)


def serve(*inner):
    """Starts itself again inside a group without swap and under a block against sleep."""
    if inner != ("inside",):
        require(not inner and sys.stdin.isatty(), "only in the owner's own window, without further words")
        os.execv("/usr/bin/systemd-run", ["systemd-run", "--quiet", "--scope", "-p", "MemorySwapMax=0", "-p", f"RuntimeMaxSec={MOST + 60}",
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
        {"write": write, "serve": serve, "stage": stage, "gone": gone}[sys.argv[1]](*sys.argv[2:])
    except (Exception, KeyboardInterrupt) as error:
        sys.exit("중단: " + (str(error) if type(error) in (ValueError, Missing) else type(error).__name__))
