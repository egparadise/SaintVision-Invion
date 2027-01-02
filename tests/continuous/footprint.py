"""Fails the acceptance rehearsal when anything but an official block changed a machine.

A paste counts as a block only if it is, line for line, an official block with its blanks filled.
Every machine is read right before and right after each block. What changed while no block ran was
done by the trial itself, whoever did it and whether or not it was noted. Such a change needs an
entry in rehearsal-allow.json. Anything not understood is a violation, never a pass.
Names and paths are printed. Contents, values and pasted text are not."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from fnmatch import fnmatchcase
from hashlib import sha256
from pathlib import Path
import json, os, re, subprocess, sys, threading, time

CATEGORIES = ("virtual-pc", "human-stand-in", "time-shortened")
KINDS = ("file", "account", "package", "container", "volume", "network", "image", "unit",
         "db-role", "db-grant", "db-rows", "env", "value", "action", "mount", "process")
# The product and the field blocks own these. The trial may never be excused for touching them.
PROTECTED = ("/etc/saintvision", "/opt/saintvision", "/var/lib/saintvision", "/var/lib/saintvision-issuance",
             "/var/lib/sv-old-stack", "/var/lib/sv-drain", "/root/sv-tools", "/root/sv-images", "/root/sv-wheels",
             "/root/c19-inputs", "/root/s3-product", "/root/identity315.py", "/root/place_public.py",
             "/root/inputs.py", "/root/SaintVisionIssuance", "/run/sv-install-db", "/run/sv-record-db")
# Read only at the first and last reading on the host: too large to walk around every block.
SLOW = ("/usr", "/opt")
FAST = ("/usr/local/bin", "/usr/local/sbin", "/usr/local/etc", "/usr/local/lib/systemd", "/usr/lib/systemd/system", "/opt/saintvision")
SAFE = r"[A-Za-z0-9_./:@%+,=-]+"
FORMAT = r"%y\t%m\t%U\t%G\t%s\t%T@\t%C@\t%n\t%i\t%l\t%p\0"
# The engine makes and drops these around every command sent into a machine.
# The service manager does the same with an empty folder for a service. What is put inside is still read.
ENGINE = re.compile(r"/tmp/runc-process\d+|/(?:var/)?tmp/systemd-private-[0-9a-f]{32}-[A-Za-z0-9@_.-]+\.service-[A-Za-z0-9]{6}(?:/tmp)?")
# Small system services which are started on a question and leave by themselves when idle. None belongs to the product.
IDLE = {"systemd-timedated.service", "systemd-hostnamed.service", "systemd-localed.service", "netavark-dhcp-proxy.service", "packagekit.service", "fwupd.service"}
# The hosted runner's own programs, and the sudo this runs under.
RUNNER = re.compile(r"provjobd\d*|Runner\.[A-Za-z]+|sudo")
# Set anew by the hosted runner or by sudo for every step.
STEP = ("GITHUB_", "RUNNER_", "ACTIONS_", "SUDO_", "INPUT_")
FIELDS = ("type", "mode", "owner", "group", "size", "written", "touched", "links", "inode", "target")


class Refused(Exception):
    pass


def need(ok, why):
    if not ok:
        raise Refused(why)


def sha(data):
    return sha256(data if isinstance(data, bytes) else data.encode()).hexdigest()


# ---- official blocks -------------------------------------------------------------------------

def names_now():
    return {k: sha(v) for k, v in os.environ.items() if not k.startswith(STEP) and k not in ("_", "PWD", "OLDPWD", "SHLVL")}


def label(argv):
    """What a process is, without the rest of its command line."""
    more = [Path(a).name for a in argv[1:2] if re.fullmatch(r"[\w./-]+\.(py|sh|js|mjs|cjs)", a)]
    return " ".join([Path(argv[0]).name or "?", *more])


def processes(ids):
    """Processes that no service manager of the machine owns. Left behind by the trial, they could write during a block."""
    mine, out, parents = Path("/proc/self/cgroup").read_text(), {name: {} for name in ["pc3", *ids]}, {}
    homes = {cid: name for name, cid in ids.items()}
    rows = []
    for folder in Path("/proc").iterdir():
        if not folder.name.isdigit():
            continue
        try:
            stat = (folder / "stat").read_text("utf8", "replace").rsplit(")", 1)[1].split()
            group = (folder / "cgroup").read_text()
            argv = [os.fsdecode(a) for a in (folder / "cmdline").read_bytes().split(b"\0") if a]
            inner = re.search(r"^NSpid:(.*)$", (folder / "status").read_text("utf8", "replace"), re.M).group(1).split()[-1]
        except (OSError, IndexError, AttributeError):
            continue   # it ended meanwhile
        parents[folder.name] = stat[1]
        if argv and stat[0] != "Z":
            rows.append((folder.name, group, argv, inner, stat[19]))
    above, pid = set(), str(os.getpid())
    while pid in parents:
        above.add(pid)
        pid = parents[pid]
    since = next((int(began) for pid, *_, began in rows if pid == str(os.getpid())), 0)
    for pid, group, argv, inner, began in rows:
        if RUNNER.fullmatch(label(argv)) and int(began) <= since:
            continue   # anything else they started is listed itself
        cid = re.search(r"docker[-/]([0-9a-f]{64})(?:\.scope)?(/init(?:\.scope)?)?$", group.strip())
        name = homes.get(cid.group(1)) if cid else "pc3" if group == mine and pid not in above else None
        if name and not (cid and inner == "1"):
            out[name].setdefault(label(argv), set()).add(pid + ":" + began)
    return out


def blocks_in(text):
    """Every fenced command of one document, in order."""
    return [b for lang, b in re.findall(r"(?ms)^```(\w*)[ \t]*\n(.*?)^```", text.replace("\r\n", "\n"))
            if lang in ("bash", "sh", "powershell", "ps1")]


def official(paths):
    """Hashes only, taken from the field documents and never from the rehearsal's own copies."""
    out = {}
    for path in paths:
        for i, body in enumerate(blocks_in(Path(path).read_text("utf8")), 1):
            out.setdefault(sha(body), Path(path).name + "#" + str(i))
    return out


def pattern(line):
    """A blank may take one plain word. It can never add a command."""
    out, names, end = "", [], 0
    blank = re.compile(r"(?P<q>(?:(?P<n>\$?[A-Za-z_]\w*)(?P<eq>\s*=\s*))?'<[^'\n]+>')"
                       r"|(?P<e>\b(?P<m>[A-Z][A-Z0-9_]*)='')|(?P<c>\{\{[A-Z0-9_]+\}\})|(?P<k><[^'\"<>$;|&`\n]*[가-힣][^'\"<>$;|&`\n]*>)")
    for m in blank.finditer(line):
        out += re.escape(line[end:m.start()])
        name = m["n"] or m["m"] or (m["c"] or "").strip("{}") or "blank"
        if m["q"]:
            out += re.escape((m["n"] or "") + (m["eq"] or "")) + "('[^'\\n]*'|" + SAFE + ")"
        elif m["e"]:
            out += re.escape(m["m"] + "=") + "('[^'\\n]*'|" + SAFE + ")"
        elif m["c"]:
            out += "(" + SAFE + ")"
        else:
            out += "(" + re.escape(m["k"]) + "|" + SAFE + ")"
        names.append((name.lstrip("$"), m.group()))
        end = m.end()
    return out + re.escape(line[end:]), names


class Block:
    def __init__(self, label, text):
        self.label, self.names = label, []
        rows = []
        for line in text.strip("\n").split("\n"):
            row, names = pattern(line)
            rows.append(row)
            self.names += names
        self.lines, self.whole = len(rows), re.compile("\n".join(rows) + r"(?=\n|\Z)")


class Blocks:
    """Terminal set-up blocks may precede a block. They do nothing by themselves."""
    def __init__(self, known, standins=()):
        self.known, self.rows, self.standins = known, [], {s["template"]: s for s in standins}

    def add(self, label, text):
        body = text if text.endswith("\n") else text + "\n"
        pin = sha(body)
        standin = self.standins.get(pin)
        need(pin in self.known or standin, "not an official block: " + label)
        self.rows.append(Block(label + ("~" if standin else ""), body))
        self.rows.sort(key=lambda b: -b.lines)

    def read(self, script):
        """The labels and filled blanks, or None when one character is not official."""
        script, at, found = script.replace("\r\n", "\n").strip("\n"), 0, []
        if script.startswith("set -e\n"):
            at = 7
        while at < len(script):
            if script[at] == "\n":
                at += 1
                continue
            for block in self.rows:
                m = block.whole.match(script, at)
                if m:
                    found.append((block.label, list(zip(block.names, m.groups()))))
                    at = m.end()
                    break
            else:
                return None
        return found if any(not re.fullmatch(r"(NB-)?[TP]\d?(\.1)?", label) for label, _ in found) else None


# ---- allow list ------------------------------------------------------------------------------

def check_allow(doc):
    need(set(doc) == {"format", "noise", "services", "standins", "allow"} and doc["format"] == "sv-rehearsal-allow/1", "allow list shape")
    def literal(path):
        return re.split(r"[*?\[]", path, maxsplit=1)[0]
    def narrow(path, depth, what):
        head = literal(path)
        need(path.startswith("/") and ".." not in path and len([p for p in (head if head == path else head[:head.rfind("/")]).split("/") if p]) >= depth, what + " is too broad: " + path)
        for p in PROTECTED:
            need(not (head.rstrip("/") + "/").startswith(p + "/") and not (p + "/").startswith(head.rstrip("/") + "/" if head.endswith("/") or head == path else head),
                 what + " touches a field path: " + path)
    for row in doc["noise"]:
        need(set(row) == {"path", "reason"} and len(row["reason"]) >= 10, "noise entry")
        need(not re.search(r"[*?\[]", row["path"]), "noise is a plain path")
        narrow(row["path"], 1, "noise")
        need(row["path"].rstrip("/") not in ("/etc", "/root", "/home", "/srv", "/opt", "/var", "/var/lib", "/usr", "/run", "/mnt"), "noise is too broad: " + row["path"])
    for row in doc["services"]:
        need(set(row) == {"machine", "kind", "what", "running", "reason"} and row["kind"] in KINDS and len(row["reason"]) >= 10 and
             re.fullmatch(r"(container|unit):[A-Za-z0-9@_.-]+", row["running"]), "service entry")
        if row["kind"] == "file":
            need(row["what"].startswith("/") and len([p for p in literal(row["what"]).split("/") if p]) >= 3 and not row["what"].startswith(("/etc/", "/root/", "/opt/", "/run/sv-")), "service path is too broad: " + row["what"])
        else:
            need(row["what"].strip("*?[]./: "), "service entry is too broad")
    for row in doc["standins"]:
        need(set(row) == {"block", "template", "category", "reason"} and row["category"] in CATEGORIES and
             re.fullmatch("[0-9a-f]{64}", row["template"]) and len(row["reason"]) >= 10, "stand-in entry")
    seen = set()
    for row in doc["allow"]:
        need(set(row) - {"stage"} == {"id", "machine", "kind", "what", "change", "category", "reason"}, "allow entry shape")
        need(row["id"] not in seen, "duplicate id " + row["id"])
        seen.add(row["id"])
        need(row["category"] in CATEGORIES and row["kind"] in KINDS and len(row["reason"]) >= 10, "allow entry " + row["id"])
        need(row["machine"] in ("pc1", "pc2", "pc3", "pc4", "pc5", "ubuntu24"), "one machine for " + row["id"])
        need(isinstance(row["change"], list) and row["change"] and "*" not in row["change"], "changes of " + row["id"])
        if row["kind"] == "file":
            narrow(row["what"], 2, row["id"])
        else:
            need(len(row["what"].strip("*?[]./: ")) >= 2, row["id"] + " is too broad")
    return doc


# ---- reading one machine ---------------------------------------------------------------------

READ_DB = r"""
q() { psql -XAtqw -F "$(printf '\t')" -v ON_ERROR_STOP=1 -U "${POSTGRES_USER:-postgres}" -d "$1" -c "$2"; }
q postgres "select 'role', rolname::text, md5(a::text) from pg_authid a where rolname !~ '^pg_'
 union all select 'role', 'member:'||roleid::regrole||':'||member::regrole, md5(m::text) from pg_auth_members m where member::regrole::text !~ '^pg_'
 union all select 'role', 'setting:'||setdatabase||':'||setrole, md5(s::text) from pg_db_role_setting s
 union all select 'grant', 'database:'||datname::text, md5(coalesce(datacl::text,'')||datallowconn||datconnlimit) from pg_database" || exit 9
for d in $(q postgres "select datname from pg_database where datallowconn and not datistemplate"); do
 q "$d" "select 'grant', current_database()||':'||n.nspname||'.'||c.relname, md5(coalesce(c.relacl::text,'')||c.relowner||c.relrowsecurity||c.relkind::text) from pg_class c join pg_namespace n on n.oid=c.relnamespace where n.nspname !~ '^(pg_|information_schema)' and c.relkind in ('r','p','v','m','S')
 union all select 'grant', current_database()||':'||p.oid::regprocedure::text, md5(coalesce(p.proacl::text,'')||p.proowner||p.prosecdef||md5(coalesce(p.prosrc,''))) from pg_proc p join pg_namespace n on n.oid=p.pronamespace where n.nspname !~ '^(pg_|information_schema)'
 union all select 'grant', current_database()||':schema:'||nspname, md5(coalesce(nspacl::text,'')||nspowner) from pg_namespace where nspname !~ '^(pg_|information_schema)'
 union all select 'rows', current_database()||':'||schemaname||'.'||relname, n_tup_ins||' '||n_tup_upd||' '||n_tup_del from pg_stat_user_tables" || exit 9
done
"""


class Machine:
    def __init__(self, name, prefix, noise, own=()):
        self.name, self.prefix, self.noise, self.own = name, list(prefix), noise, set(own)
        self.error, self.timed = "", None

    def run(self, *args, data=None, ok=(0,), limit=120):
        p = subprocess.run([*self.prefix, *args], input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=limit)
        self.error = p.stderr[-600:].decode("utf8", "replace")
        need(p.returncode in ok, self.name + " could not be read: " + Path(args[0]).name)
        return p.stdout

    def files(self, whole=False):
        host = not self.prefix
        cut = ["/proc", "/sys", "/dev", *self.noise, *([] if whole or not host else SLOW)]
        roots = ["/"] + ([] if whole or not host else [p for p in FAST if os.path.isdir(p)])
        skip = [x for p in cut for x in ("-path", p, "-o")][:-1]
        jobs = [("find", "/", "(", *skip, ")", "-prune", "-o", "-printf", FORMAT)]
        if len(roots) > 1:
            jobs.append(("find", *roots[1:], "-printf", FORMAT))
        if whole and host:
            # A hosted machine reads its large folders from a cold disk, so they are walked side by side.
            jobs[0] = ("find", "/", "(", *skip, *[x for p in SLOW for x in ("-o", "-path", p + "/*")], ")", "-prune", "-o", "-printf", FORMAT)
            jobs += [("find", os.path.join(p, name), "-printf", FORMAT) for p in SLOW if os.path.isdir(p) for name in sorted(os.listdir(p))]
        with ThreadPoolExecutor(8) as pool:
            raw = b"".join(pool.map(lambda job: self.run(*job, ok=(0, 1), limit=900 if whole else 120), jobs))
        late = [p for p in self.noise if p.startswith(tuple(s + "/" for s in SLOW))]   # not cut by the walk of the large folders
        out = {}
        for row in raw.split(b"\0")[:-1]:
            *info, path = row.decode("utf8", "backslashreplace").split("\t", 10)
            if ENGINE.fullmatch(path) or any(inside(path, p) for p in late):
                continue
            out[path] = tuple(info)
        need("/etc" in out and "/root" in out, self.name + " file list is incomplete")
        return out

    def rest(self):
        out = {}
        for name in ("passwd", "group"):
            for line in self.run("cat", "/etc/" + name).decode().splitlines():
                out["account", name + ":" + line.split(":")[0]] = line
        for line in self.run("dpkg-query", "-W", "-f", "${db:Status-Status}\t${Package}:${Architecture}\t${Version}\n").decode().splitlines():
            status, package, version = line.split("\t")
            if status == "installed":
                out["package", package] = version
        listing = "command -v systemctl >/dev/null && test -d /run/systemd/system && systemctl list-units --no-legend --plain "
        if self.timed is None:
            # What the machine's own timers start comes and goes by itself. Timers that appear later are not among these.
            self.timed = {line.split()[0].rsplit(".", 1)[0] + ".service" for line in self.run("sh", "-c", listing + "--all --type=timer || :").decode().splitlines()}
        for line in self.run("sh", "-c", listing + "--type=service,socket,timer --state=active,failed || :").decode().splitlines():
            fields = line.split()
            if fields[0] not in self.timed | IDLE:
                out["unit", fields[0]] = fields[2]
        if self.run("sh", "-c", "command -v docker >/dev/null && docker info >/dev/null 2>&1 && echo yes || :").strip():
            self.engine(out)
        return out

    def engine(self, out):
        ids = self.run("docker", "ps", "-aq", "--no-trunc").decode().split()
        running = []
        if ids:
            form = "{{.Id}}\t{{.Name}}\t{{.Image}}\t{{.State.Running}}\t{{.State.Paused}}\t{{.State.StartedAt}}\t{{.Config.Image}}"
            # A container that went away while this ran is an answer, not a failure.
            for line in self.run("docker", "inspect", "-f", form, *ids, ok=(0, 1)).decode().splitlines():
                cid, name, image, up, paused, since, ref = line.split("\t")
                if cid in self.own:
                    continue
                out["container", name.lstrip("/")] = " ".join((cid, image, up, paused, since))
                if up == "true" and paused == "false" and re.search("postgres", ref + name):
                    running.append(name.lstrip("/"))
        for kind, args in (("volume", ("volume", "ls", "--format", "{{.Name}}\t")), ("network", ("network", "ls", "--no-trunc", "--format", "{{.Name}}\t{{.ID}}")),
                           ("image", ("image", "ls", "-a", "--no-trunc", "--format", "{{.Repository}}:{{.Tag}}@{{.ID}}\t"))):
            for line in self.run("docker", *args).decode().splitlines():
                name, _, value = line.partition("\t")
                out[kind, name] = value
        for name in running:
            for attempt in range(30):
                try:
                    raw = self.run("docker", "exec", "-i", name, "sh", "-s", data=READ_DB.encode(), limit=60)
                    break
                except Refused:
                    time.sleep(1)
            else:
                out["db-role", name + "/unreadable"] = "unreadable"
                continue
            for line in raw.decode().splitlines():
                kind, what, value = line.split("\t")
                out["db-" + kind, name + "/" + what] = value

    def read(self, whole=False):
        return dict(files=self.files(whole), rest=self.rest())


def compare(before, after):
    """(kind, what, changes) for everything that differs."""
    a, b = before["files"], after["files"]
    for path in sorted(set(a) | set(b)):
        x, y = a.get(path), b.get(path)
        if x == y:
            continue
        if x is None:
            yield "file", path, ("made",)
        elif y is None:
            yield "file", path, ("removed",)
        else:
            diff = [f for f, p, q in zip(FIELDS, x, y) if p != q]
            if x[0] == y[0] == "d":
                # A folder's times and size follow its entries, which are listed themselves.
                diff = [f for f in diff if f in ("mode", "owner", "group", "inode")]
            elif diff != ["touched"]:
                diff = [f for f in diff if f not in ("touched", "links")] or diff
            if diff:
                yield "file", path, tuple(diff)
    a, b = before["rest"], after["rest"]
    for key in sorted(set(a) | set(b)):
        if key[0] == "process":
            if b.get(key, set()) - a.get(key, set()):
                yield *key, ("started",)
        elif a.get(key) != b.get(key):
            change = "made" if key not in a else "removed" if key not in b else "changed"
            if key[0] == "container" and change == "changed":
                x, y = a[key].split(" "), b[key].split(" ")
                change = "replaced" if x[:2] != y[:2] else "stopped" if (x[2], y[2]) == ("true", "false") else "started" if y[2] == "true" else "changed"
            yield key[0], key[1], (change,)


def inside(path, root):
    return path == root or path.startswith(root + "/")


# ---- the guard -------------------------------------------------------------------------------

WRITES = {"os.mkdir", "os.chmod", "os.chown", "os.rename", "os.remove", "os.rmdir", "os.link", "os.symlink", "os.truncate",
          "shutil.copyfile", "shutil.move", "shutil.rmtree", "os.utime", "os.setxattr"}
STARTS = {"subprocess.Popen", "os.posix_spawn", "os.system", "os.fork", "os.forkpty", "os.exec"}


class Guard:
    def __init__(self, known, allow, out=None, here=None):
        raw = Path(allow).read_bytes()
        self.doc, self.allow_pin = check_allow(json.loads(raw)), sha(raw)
        self.blocks = Blocks(known, self.doc["standins"])
        self.out, self.here = out or sys.stdout, Path(here or Path(__file__).parent).resolve()
        self.lock, self.local = threading.RLock(), threading.local()
        self.machines, self.state, self.open, self.changes = {}, None, 0, 0
        self.found, self.used, self.windows, self.labels = [], set(), 0, set()
        self.stage_name, self.last, self.sites, self.seen = "begin", "-", [], []
        self.ids = {}
        self.env0, self.done, self.slow0, self.block_dirs = None, False, None, set()
        self.pid = os.getpid()
        sys.addaudithook(self.hook)

    # -- reporting
    def say(self, *words):
        print(*words, file=self.out, flush=True)

    def violation(self, kind, machine, what, change):
        key = kind, machine, what, "+".join(change)
        with self.lock:
            self.found.append(key)
        self.say("GUARD_VIOLATION", kind, machine, json.dumps(what, ensure_ascii=False), key[3], "stage=" + self.stage_name, "after=" + self.last, "near=" + ",".join(self.sites[-3:]))

    def judge(self, kind, machine, what, change, rest=None):
        for row in self.doc["allow"]:
            if (row["machine"], row["kind"]) == (machine, kind) and fnmatchcase(what, row["what"]) and set(change) <= set(row["change"]) \
                    and ("stage" not in row or fnmatchcase(self.stage_name, row["stage"])) and not (kind == "file" and any(inside(what, p) for p in PROTECTED)):
                self.used.add(row["id"])
                return
        for row in self.doc["services"] if rest else ():
            if (row["machine"], row["kind"]) == (machine, kind) and fnmatchcase(what, row["what"]) and not (kind == "file" and set(change) & {"mode", "owner", "group"}):
                how, name = row["running"].split(":", 1)
                value = rest.get((how, name), "")
                if value.split(" ")[2:3] == ["true"] if how == "container" else value == "active":
                    return
        self.violation(kind, machine, what, change)

    # -- what the trial's own process does while a block is running
    def hook(self, event, args):
        if event not in WRITES and event not in STARTS and event != "open":
            return
        if os.getpid() != self.pid or getattr(self.local, "quiet", False) or self.done or self.env0 is None:
            return
        if event == "open":
            path, mode, flags = args
            if not isinstance(path, (str, bytes)) or not isinstance(flags, int) or not flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC):
                return
            path = os.fsdecode(path)
            if path.startswith(("/dev/", "/proc/")):
                return
        frame, site = sys._getframe(1), None
        while frame:
            name = Path(frame.f_code.co_filename)
            if name.name != "footprint.py" and name.parent == self.here:
                site = name.name + ":" + str(frame.f_lineno)
                break
            frame = frame.f_back
        site = site or "outside"
        if site not in self.sites[-3:]:
            self.sites.append(site)
        if event in STARTS and getattr(self.local, "start", 0):
            # The one process that carries the block itself.
            self.local.start -= 1
            return
        if self.open:
            self.judge("action", "pc3", site.split(":")[0] + ":" + event, ("made",))

    # -- readings
    def snapshot(self, whole=False):
        def one(m):
            self.local.quiet = True
            try:
                return m.name, m.read(whole and not m.prefix)
            finally:
                self.local.quiet = False
        with ThreadPoolExecutor(len(self.machines)) as pool:
            out = dict(pool.map(one, list(self.machines.values())))
        for name, found in processes(self.ids).items():
            if name in out:
                out[name]["rest"].update({("process", what): began for what, began in found.items()})
        return out

    def settle(self, mine):
        """Read everything. `mine` is true when a block was running since the last reading."""
        quiet, self.local.quiet = getattr(self.local, "quiet", False), True
        try:
            now = self.snapshot()
            self.readable(now)
            for name, state in now.items():
                for kind, what, change in compare(self.state[name], state):
                    self.changes += 1
                    if mine:
                        if kind == "file" and not self.machines[name].prefix:
                            self.block_dirs.add(str(Path(what).parent))
                        continue
                    self.judge(kind, name, what, change, state["rest"])
            self.state = now
        finally:
            self.local.quiet = quiet

    def readable(self, now):
        """A database that gave no answer is never taken as unchanged, and no entry can allow it."""
        for name, state in now.items():
            for kind, what in state["rest"]:
                if kind == "db-role" and what.endswith("/unreadable"):
                    self.violation(kind, name, what, ("unreadable",))

    def begin(self, origin):
        """Before the trial builds anything. `origin` was written by the job's very first step."""
        hosted()
        noise = [r["path"] for r in self.doc["noise"]]
        host = self.machines["pc3"] = Machine("pc3", [], noise)
        self.env0 = names_now()
        self.say("GUARD_BEGIN allow=" + self.allow_pin)
        self.origin = None
        try:
            doc = json.loads(Path(origin).read_bytes())
            self.origin = dict(files={k: tuple(v) for k, v in doc["files"].items()}, rest={tuple(k.split("\0", 1)): v for k, v in doc["rest"].items()})
            self.env0 = doc["env"]
        except (OSError, ValueError, KeyError):
            self.violation("file", "pc3", "origin", ("removed",))
        self.local.quiet = True
        try:
            self.slow0 = host.files(True)
        finally:
            self.local.quiet = False

    def seal(self, ids, bases):
        """The machines are built. What they hold beyond a plain system must be on the list."""
        noise = [r["path"] for r in self.doc["noise"]]
        need(self.env0 is not None and ids and set(ids) == set(bases), "machines")
        self.stage_name = "machines"
        self.machines["pc3"].own, self.ids = set(ids.values()), dict(ids)
        for name, cid in ids.items():
            self.machines[name] = Machine(name, ["docker", "exec", "-i", cid], noise)
        self.local.quiet = True
        try:
            self.state = self.snapshot()
            plain = {}
            for base in sorted(set(bases.values())):
                # A plain image, started only to be read.
                cid = subprocess.run(["docker", "run", "-d", "--rm", "--network", "none", "--entrypoint", "sleep", base, "600"], capture_output=True, text=True, check=True, timeout=300).stdout.strip()
                try:
                    plain[base] = Machine("base", ["docker", "exec", "-i", cid], noise).read()
                finally:
                    subprocess.run(["docker", "rm", "-f", cid], capture_output=True, timeout=60)
            self.state = self.snapshot()
        finally:
            self.local.quiet = False
        self.readable(self.state)
        for name, state in self.state.items():
            start = self.origin if name == "pc3" else plain[bases[name]]
            if start is None:
                continue
            owned, mounts = self.packaged(name, start["rest"], state["rest"]), set()
            if name != "pc3":
                self.local.quiet = True
                try:
                    raw = subprocess.run(["docker", "inspect", "-f", "{{json .Mounts}}", ids[name]], capture_output=True, check=True, timeout=60).stdout
                    mounts = {m["Destination"] for m in json.loads(raw)}
                finally:
                    self.local.quiet = False
                for path in sorted(mounts):
                    self.judge("mount", name, path, ("made",))
            for kind, what, change in compare(start, state):
                if kind == "file" and (what in mounts and state["files"].get(what, "?")[0] == "d" or any(inside(what, p) for p in PROTECTED) and what not in PROTECTED):
                    continue   # the mount is judged above, a field path below
                if kind == "file" and (what in owned or state["files"].get(what, "?")[0] == "d" and what + "/" in owned):
                    continue   # the package itself needs an entry
                if kind == "file" and change != ("made",) and name != "pc3" and set(change) <= {"written", "touched", "inode", "links", "size"} and start["files"][what][:4] == state["files"][what][:4] and start["files"][what][4] == state["files"][what][4]:
                    continue   # a layer copy of the same file
                self.judge(kind, name, what, change, state["rest"])
            for path in PROTECTED:
                held = [p for p in state["files"] if inside(p, path) and (p != path or state["files"][p][0] != "d")]
                for p in held:
                    self.violation("file", name, p, ("made",))
        self.say("GUARD_SEALED machines=" + str(len(self.machines)), "violations=" + str(len(self.found)))

    def packaged(self, name, before, after):
        """Files of the packages that came or changed between two readings. A file of any other package has no excuse."""
        changed = sorted(k[1] for k, v in after.items() if k[0] == "package" and before.get(k) != v)
        if not changed:
            return set()
        self.local.quiet = True
        try:
            raw = self.machines[name].run("sh", "-c", 'cd /var/lib/dpkg/info; for p; do cat "$p.list" 2>/dev/null || cat "${p%:*}.list"; done', "sh", *changed).decode()
        finally:
            self.local.quiet = False
        rows = set(raw.splitlines())
        rows |= {"/usr" + p for p in rows if p.startswith(("/lib", "/bin/", "/sbin/"))}
        return rows | {p + "/" for p in rows}

    # -- blocks
    def environment(self):
        now = names_now()
        for name in sorted(set(now) | set(self.env0)):
            if now.get(name) != self.env0.get(name):
                self.judge("env", "pc3", name, ("made" if name not in self.env0 else "removed" if name not in now else "changed",))
        self.env0 = now

    def values(self, pc, found):
        for label, filled in found:
            for (name, blank), value in filled:
                value = value[1:-1] if value[:1] == "'" else value
                listed = re.search(r"(?<![\w-])" + re.escape(value) + r"(?![\w-])", blank)
                if not value or value.startswith("<") or listed or value in self.state[pc]["files"] or any(value in text for text in self.seen):
                    continue
                self.seen.append(value)
                self.judge("value", pc, label + ":" + name, ("made",))

    @contextmanager
    def window(self, pc, script):
        """Yields a list for what the block showed. Unknown text is not a block and gets no window."""
        machine = pc.split("-")[0]
        found = self.blocks.read(script) if self.state else None
        if not found:
            # While another block runs, what this text does would be taken for the block's work. So its machine is read on its own.
            before = self.alone(machine) if self.open else None
            yield []
            if before:
                for kind, what, change in compare(before, self.alone(machine)):
                    self.judge(kind, machine, what, change, before["rest"])
            return
        with self.lock:
            if not self.open:
                self.settle(False)
            self.open += 1
            self.windows += 1
            self.labels |= {label for label, _ in found}
            self.last = found[-1][0]
            self.environment()
            self.values(machine, found)
        shown = []
        self.local.start = 1
        try:
            yield shown
        finally:
            self.local.start = 0
            with self.lock:
                self.seen += [s for s in shown if isinstance(s, str)]
                self.open -= 1
                if not self.open:
                    self.settle(True)

    def alone(self, name):
        quiet, self.local.quiet = getattr(self.local, "quiet", False), True
        try:
            return self.machines[name].read()
        finally:
            self.local.quiet = quiet

    def attach(self, ctx):
        """Right after job_channels.attach and before anything wraps these again."""
        def wrap_channel(pc, call):
            def run(script, stdin):
                with self.window(pc, script) as shown:
                    rc, text = call(script, stdin)
                    shown.append(text)
                    return rc, text
            return run
        ctx["channels"] = {pc: wrap_channel(pc, f) for pc, f in ctx["channels"].items()}
        ctx["run"] = ctx["channels"]["pc3"]
        inner, spawn = ctx["prompt"], ctx["spawn"]
        def prompt(pc, script, steps=()):
            with self.window(pc, script) as shown:
                rc, text = inner(pc, script, steps)
                shown.append(text)
                return rc, text
        @contextmanager
        def terminal(pc, script):
            with self.window(pc, script), spawn(pc, script) as child:
                yield child
        ctx.update(prompt=prompt, paste=prompt, spawn=terminal,
                   user_prompt=lambda pc, script, steps=(): prompt(pc + "-user", script, steps), guard=self)
        return ctx

    def stage(self, name):
        with self.lock:
            if self.state and not self.open:
                self.settle(False)
            self.stage_name = name

    def finish(self, complete=True):
        """The only place that can say PASS. A run that stopped early never reaches it with complete=True."""
        need(not self.open, "a block is still running")
        if self.state:
            self.stage("finish")
            self.local.quiet = True
            try:
                last = self.machines["pc3"].files(True)
            finally:
                self.local.quiet = False
            # Packages that came with the trial itself were judged at the seal.
            owned = self.packaged("pc3", (self.origin or self.state["pc3"])["rest"], self.state["pc3"]["rest"])
            # Large system folders are read only twice, so a change there is matched to a package or a block's folder.
            for kind, what, change in compare(dict(files=self.slow0, rest={}), dict(files=last, rest={})):
                if any(inside(what, p) for p in SLOW) and not any(inside(what, p) for p in FAST) and what not in owned and what + "/" not in owned \
                        and not any(inside(what, d) for d in self.block_dirs if d.count("/") > 1):
                    self.judge(kind, "pc3", what, change)
        else:
            self.violation("file", "pc3", "seal", ("removed",))
        if complete:
            for row in self.doc["allow"]:
                if row["id"] not in self.used:
                    self.violation(row["kind"], row["machine"], "unused entry " + row["id"], ("removed",))
            if not self.windows:
                self.violation("action", "pc3", "no official block ran", ("removed",))
        self.done = True
        good = complete and not self.found
        self.say("GUARD_" + ("PASS" if good else "FAIL"), "blocks=" + str(len(self.labels)), "windows=" + str(self.windows), "changes=" + str(self.changes),
                 "allowed=" + str(len(self.used)), "violations=" + str(len(self.found)), "allow=" + self.allow_pin, "complete=" + str(int(complete)))
        return good


def hosted():
    need(os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted", "only on a hosted throwaway machine, never on a real PC")


def origin(path, allow):
    hosted()
    doc = check_allow(json.loads(Path(allow).read_bytes()))
    # The hosted image's own timers (package updates, disk checks) would change files hours later.
    timers = [line.split()[0] for line in subprocess.run(["systemctl", "list-units", "--no-legend", "--plain", "--type=timer"], capture_output=True, text=True, check=True, timeout=60).stdout.splitlines()]
    subprocess.run(["systemctl", "stop", *timers], check=True, timeout=120)
    state = Machine("pc3", [], [r["path"] for r in doc["noise"]]).read()
    Path(path).write_text(json.dumps(dict(files=state["files"], rest={"\0".join(k): v for k, v in state["rest"].items()}, env=names_now())), "utf8")
    print("GUARD_ORIGIN", len(state["files"]), "stopped", *timers)


if __name__ == "__main__":
    if sys.argv[1:2] == ["origin"]:
        origin(*sys.argv[2:])
    elif sys.argv[1:2] == ["official"]:
        Path(sys.argv[2]).write_text(json.dumps(official(sys.argv[3:]), indent=0, sort_keys=True) + "\n", "utf8", newline="\n")
    else:
        raise SystemExit("origin FILE ALLOW | official OUT DOCUMENT...")
