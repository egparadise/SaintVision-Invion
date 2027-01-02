"""Fails the acceptance rehearsal when anything but an official block changed a machine.

A paste counts as a block only if it is, line for line, an official block with its blanks filled.
Every machine is read right before and right after each block. A block answers only for its own
machine and for those the list says it reaches. Everything else, and everything that changes while
no block runs or while a block waits for an answer the trial is working out, was done by the trial
itself. Such a change needs an entry in rehearsal-allow.json. What cannot be read or understood is a
violation or stops the run, never a pass.
Names and paths are printed. Contents, values and pasted text are not."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from fnmatch import fnmatchcase
from hashlib import sha256
from pathlib import Path
import json, os, posixpath, re, subprocess, sys, threading, time

CATEGORIES = ("virtual-pc", "human-stand-in", "time-shortened")
KINDS = ("file", "account", "package", "container", "volume", "network", "image", "unit",
         "db-role", "db-grant", "db-rows", "db-schema", "container-file", "setting", "clock", "sysctl", "env", "value", "action", "mount", "process")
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
ENGINE = re.compile(r"/tmp/runc-process\d+|/(?:var/)?tmp/systemd-private-[0-9a-f]{32}-[A-Za-z0-9@_.-]+\.service-[A-Za-z0-9]{6}(?:/tmp)?"
                    # The files of a scope say nothing that the container list and the process list do not.
                    r"|/run/systemd/transient(?:/(?:docker-[0-9a-f]{64}|session-\w+)\.scope)?|/run/systemd/transient/docker-[0-9a-f]{64}\.scope\.d(?:/50-Device(?:Allow|Policy)\.conf)?|/run/credentials/getty@tty1\.service")
# Small system services which are started on a question and leave by themselves when idle. None belongs to the product.
# The login prompt of the first console is here because every virtual PC opens the same console of the shared kernel, and the last one wins.
# The login prompt of a screen nobody has is left out in every state. Whether it works is not seen here.
IDLE = {"getty@tty1.service", "systemd-timedated.service", "systemd-hostnamed.service", "systemd-localed.service", "netavark-dhcp-proxy.service", "packagekit.service", "fwupd.service"}
# The hosted runner's own programs, and the sudo this runs under.
RUNNER = re.compile(r"provjobd\d*|Runner\.[A-Za-z]+|sudo")
# Set anew by the hosted runner or by sudo for every step.
STEP = ("GITHUB_", "RUNNER_", "ACTIONS_", "SUDO_", "INPUT_")
FIELDS = ("type", "mode", "owner", "group", "size", "written", "touched", "links", "inode", "target", "xattr")
REACHED = {"made", "removed", "size", "written", "touched", "inode", "started"}
ENGINE_KINDS = ("container", "volume", "network", "image", "db-role", "db-grant", "db-rows", "db-schema")
# What a running database server keeps in its own folder. Its contents are read through the server, its settings as files.
PGDATA = re.compile(r"(?:.*/)?(?:(?:base|global|pg_[a-z_]+)(?:/.*)?|postmaster\.(?:pid|opts))")
SYSCTL = ("net/ipv4/ip_forward", "net/ipv4/ip_nonlocal_bind", "net/ipv4/ip_unprivileged_port_start", "net/ipv4/conf/all/forwarding", "net/ipv4/conf/all/rp_filter",
          "net/ipv4/conf/all/route_localnet", "net/ipv6/conf/all/forwarding", "net/ipv6/conf/all/disable_ipv6", "net/bridge/bridge-nf-call-iptables", "net/core/somaxconn",
          "vm/overcommit_memory", "vm/max_map_count", "vm/swappiness", "fs/inotify/max_user_instances", "fs/inotify/max_user_watches", "fs/protected_regular", "fs/protected_symlinks",
          "kernel/apparmor_restrict_unprivileged_userns", "kernel/unprivileged_userns_clone", "kernel/yama/ptrace_scope")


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
    # Some servers write what they are doing into their name.
    return " ".join([Path(re.split(r"[ :]", argv[0])[0] or "?").name, *more])


def clock():
    """How far the wall clock is from the time since the machine started. Moving the clock changes it."""
    return time.time() - time.clock_gettime(time.CLOCK_BOOTTIME)


def place(group, homes):
    """The machine a control group belongs to, the container inside that machine, and what is left of the name."""
    group = group.strip().split("::", 1)[-1]
    name, box, tail = "pc3", None, group
    for m in re.finditer(r"/(?:[\w.-]+/)*?docker[-/]([0-9a-f]{64})(?:\.scope)?(?=/|$)", group):
        if box is None and name == "pc3" and m[1] in homes:
            name, tail = homes[m[1]], group[m.end():]
        else:
            box, tail = m[1], group[m.end():]
    return name, box, tail


def managed(tail):
    """A service which the unit list shows. Services of one user's own manager and scopes are not in that list."""
    return bool(re.fullmatch(r"(?:/[^/]+\.slice)*/[^/]+\.service(?:/.*)?", tail)) and not (tail.startswith("/user.slice/") and not re.search(r"/user@\d+\.service/init\.scope$", tail))


def processes(ids, boxes):
    """Processes that no service manager of the machine owns. Left behind by the trial, they could write during a block.

    `boxes` tells each machine's containers: id -> (name, health check). Nothing is left out for being unknown."""
    mine, out, parents = Path("/proc/self/cgroup").read_text(), {name: {} for name in ["pc3", *ids]}, {}
    homes = {cid: name for name, cid in ids.items()}
    rows = {}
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
        if stat[0] != "Z":
            rows[folder.name] = (group, argv, inner, stat[19])
    above, pid, me = set(), str(os.getpid()), str(os.getpid())
    while pid in parents:
        above.add(pid)
        pid = parents[pid]
    since = int(rows[me][3]) if me in rows else 0
    for pid, (group, argv, inner, began) in rows.items():
        if not argv:
            continue
        what = label(argv)
        name, box, tail = place(group, homes)
        if box:
            title, test = boxes.get(name, {}).get(box, ("container", ()))
            line, up = [pid], parents.get(pid)
            while up in rows and rows[up][0] == group:
                line.append(up)
                up = parents.get(up)
            if inner == "1" or test and any(rows[p][1] == list(test) or rows[p][1][-1:] == list(test[-1:]) for p in line):
                continue
            # Started into the container from outside, or a program the container did not run before.
            entered = rows[line[-1]][2] != "1" if line else True
            out[name].setdefault(title + ":" + what, set()).add(pid + ":" + began if entered else "its own")
            continue
        if managed(tail) and not (name == "pc3" and group == mine):
            continue
        if inner == "1" or pid in above:
            continue
        if name == "pc3" and group == mine:
            if RUNNER.fullmatch(what) and int(began) <= since:
                continue   # anything else they started is listed itself
            if parents.get(pid) == me and Path(argv[0]).name == "docker" and argv[1:2] == ["exec"] and set(argv[2:5]) & set(homes):
                continue   # it only carries a command into a machine, where the command itself is listed
        out[name].setdefault(what, set()).add(pid + ":" + began)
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


def empties(text):
    """Empty settings a person fills in: alone on their line and never set again. Any other NAME='' is the block's own working variable. Using $NAME after read or for does not set it."""
    out = set()
    for line in text.split("\n"):
        if re.fullmatch(r"\s*(?:[A-Z][A-Z0-9_]*=''[; \t]*)+(?:#.*)?", line):
            for name in re.findall(r"\b([A-Z][A-Z0-9_]*)=''", line):
                if len(re.findall(r"(?<![\w$])" + name + r"(?:\+?=|\()", text)) == 1 and not re.search(r"\b(?:read|mapfile|readarray|printf -v|for)\b[^\n;|&]*(?<![\w${#!])" + name + r"\b", text):
                    out.add(name)
    return out


def pattern(line, empty=()):
    """A blank may take one plain word. It can never add a command."""
    out, names, end = "", [], 0
    blank = re.compile(r"(?P<q>(?:(?P<n>\$?[A-Za-z_]\w*)(?P<eq>\s*=\s*))?'<[^'\n]+>')"
                       r"|(?P<e>\b(?P<m>[A-Z][A-Z0-9_]*)='')|(?P<c>\{\{[A-Z0-9_]+\}\})|(?P<k><[^'\"<>$;|&`\n]*[가-힣][^'\"<>$;|&`\n]*>)")
    for m in blank.finditer(line):
        if m["e"] and m["m"] not in empty:
            continue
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
        rows, empty = [], empties(text)
        for line in text.strip("\n").split("\n"):
            row, names = pattern(line, empty)
            rows.append(row)
            self.names += names
        self.lines, self.whole = len(rows), re.compile("\n".join(rows) + r"(?=\n|\Z)")


class Blocks:
    """Terminal set-up blocks may precede a block. They do nothing by themselves."""
    def __init__(self, known, standins=(), joined=()):
        self.known, self.rows, self.standins = known, [], {s["template"]: s for s in standins}
        self.joined, self.pairs = {tuple(j["blocks"]) for j in joined}, set()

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
        real = [label for label, _ in found if not re.fullmatch(r"(NB-)?[TP]\d?(\.1)?", label)]
        pairs = set(zip(real, real[1:]))
        if not real or not pairs <= self.joined:
            return None   # two originals in one paste only where the document says so
        self.pairs |= pairs
        return found


# ---- allow list ------------------------------------------------------------------------------

def check_allow(doc):
    need(set(doc) == {"format", "channels", "noise", "services", "standins", "recipes", "reaches", "joined", "allow"} and doc["format"] == "sv-rehearsal-allow/2" and
         re.fullmatch("[0-9a-f]{64}", doc["channels"]), "allow list shape")
    machines = ("pc1", "pc2", "pc3", "pc4", "pc5", "ubuntu24")
    def literal(path):
        return re.split(r"[*?\[]", path, maxsplit=1)[0]
    def narrow(path, depth, what, change=()):
        if path in SLOW and set(change) <= {"mode", "xattr"} and change:
            return   # this one folder's own access, nothing in it
        head = literal(path)
        need(path.startswith("/") and ".." not in path and len([p for p in (head if head == path else head[:head.rfind("/")]).split("/") if p]) >= depth, what + " is too broad: " + path)
        for p in PROTECTED:
            need(not (head.rstrip("/") + "/").startswith(p + "/") and not (p + "/").startswith(head.rstrip("/") + "/" if head.endswith("/") or head == path else head),
                 what + " touches a field path: " + path)
    for row in doc["noise"]:
        need(set(row) == {"path", "reason"} and len(row["reason"]) >= 10, "noise entry")
        need(not re.search(r"[*?\[]", row["path"]), "noise is a plain path")
        narrow(row["path"], 1, "noise")
        need(row["path"].rstrip("/") not in ("/etc", "/root", "/home", "/srv", "/opt", "/var", "/var/lib", "/usr", "/run", "/mnt", "/var/lib/docker", "/var/lib/docker/volumes", "/run/systemd", "/run/systemd/system", "/run/systemd/transient", "/var/lib/systemd", "/var/lib/systemd/linger", "/var/lib/dpkg", "/home/runner/work"), "noise is too broad: " + row["path"])
    for row in doc["services"]:
        need(set(row) == {"machine", "kind", "what", "running", "reason"} and row["kind"] in KINDS and len(row["reason"]) >= 10 and
             re.fullmatch(r"(container|unit):[A-Za-z0-9@_.-]+", row["running"]), "service entry")
        if row["kind"] == "container-file":
            box, _, path = row["what"].partition(":")
            need(re.fullmatch(r"[A-Za-z0-9_.-]+", box) and len([p for p in literal(path).split("/") if p]) >= 1, "service path is too broad: " + row["what"])
        elif row["kind"] == "file":
            need(row["what"].startswith("/") and len([p for p in literal(row["what"]).split("/") if p]) >= 3 and not row["what"].startswith(("/etc/", "/root/", "/opt/", "/run/sv-")), "service path is too broad: " + row["what"])
        else:
            need(row["what"].strip("*?[]./: "), "service entry is too broad")
    for row in doc["standins"]:
        need(set(row) == {"block", "template", "category", "reason"} and row["category"] in CATEGORIES and
             re.fullmatch("[0-9a-f]{64}", row["template"]) and len(row["reason"]) >= 10, "stand-in entry")
    for row in doc["recipes"]:
        # Nothing from outside the text may come in. What is copied in is not explained by the command.
        need(set(row) == {"machine", "base", "lines", "reason"} and row["machine"] in machines and row["lines"] and len(row["reason"]) >= 10 and
             not any(re.match(r"(?:/bin/sh -c #\(nop\) *)?(?:COPY|ADD)\b", line) for line in row["lines"]), "recipe entry")
    for row in doc["reaches"]:
        need(set(row) == {"block", "machine", "places", "reason"} and re.fullmatch(r"[A-Za-z0-9.~-]+", row["block"]) and row["machine"] in machines and len(row["reason"]) >= 10 and row["places"], "reach entry")
        for at in row["places"]:
            # What the block does there, and nothing beside it. A filled blank stands as {its name}.
            need(set(at) == {"kind", "what", "change"} and at["kind"] in KINDS and at["change"] and set(at["change"]) <= REACHED and not re.search(r"[?\[\]]|\*\*|\.\.", at["what"]), "place of " + row["block"])
            plain = re.sub(r"\{[^{}]+\}", "x", at["what"])
            need(len(plain.strip("*./: ")) >= 2 and (at["kind"] != "file" or at["what"].startswith("{") or len([p for p in re.split(r"[*{]", at["what"])[0].split("/") if p]) >= 2), "place of " + row["block"] + " is too broad")
    for row in doc["joined"]:
        need(set(row) == {"blocks", "reason"} and len(row["blocks"]) == 2 and all(re.fullmatch(r"[A-Za-z0-9.~-]+", b) for b in row["blocks"]) and len(row["reason"]) >= 10, "joined entry")
    seen = set()
    for row in doc["allow"]:
        need(set(row) - {"stage", "hosted", "final", "runs"} == {"id", "machine", "kind", "what", "change", "category", "reason"}, "allow entry shape")
        need(row["id"] not in seen, "duplicate id " + row["id"])
        seen.add(row["id"])
        need(row["category"] in CATEGORIES and row["kind"] in KINDS and len(row["reason"]) >= 10, "allow entry " + row["id"])
        need(row["machine"] in machines, "one machine for " + row["id"])
        need(isinstance(row["change"], list) and row["change"] and "*" not in row["change"], "changes of " + row["id"])
        # Depends on what the hosted machine held already. Only before the first block, only there, and it is printed when it was not needed.
        need("hosted" not in row or row["hosted"] is True and row["machine"] == "pc3" and row.get("stage") == "machines" and row["category"] == "virtual-pc" and row["kind"] in ("file", "package", "sysctl"), "hosted entry " + row["id"])
        # Whoever may change an access right says what it must be afterwards.
        rights = set(row["change"]) & {"mode", "owner", "group", "xattr"} if row["kind"] == "file" else set()
        need(set(row.get("final", ())) == rights and all(isinstance(v, str) for v in row.get("final", {}).values()), "final rights of " + row["id"])
        # A container is its image and its command, not its name.
        need((row["kind"] == "container") == ("runs" in row) and ("runs" not in row or row["machine"] == "pc3" and row["change"] == ["made"] and not re.search(r"[*?\[]", row["what"]) and
             set(row["runs"]) == {"image", "command", "network"} and row["runs"]["command"]), "what runs in " + row["id"])
        if row["kind"] == "file":
            narrow(row["what"], 2, row["id"], row["change"])
        elif row["kind"] == "container-file":
            need(re.match(r"[A-Za-z0-9_.-]+:", row["what"]), row["id"] + " needs a container name")
            narrow(row["what"].partition(":")[2], 1, row["id"])
        elif row["kind"] in ("action", "env", "value", "volume", "mount", "setting", "clock", "sysctl", "unit"):
            # One entry opens one thing. An action names the one function which does it.
            need(not re.search(r"[*?]", row["what"]) and (row["kind"] != "action" or re.fullmatch(r"held:\S+|[\w.]+:[\w.<>]+:[\w.]+", row["what"])), row["id"] + " is too broad")
        else:
            need(len(row["what"].strip("*?[]./: ")) >= 2, row["id"] + " is too broad")
    return doc


# ---- reading one machine ---------------------------------------------------------------------

READ_DB = r"""
found=
for p in /proc/[0-9]*; do
 [ "$(cat "$p/comm" 2>/dev/null)" = postgres ] || continue
 found=1; d="$(readlink "$p/cwd" 2>/dev/null)" || continue
 if [ -s "$d/postmaster.pid" ]; then
  # Neither the port nor the socket folder has to be the usual one.
  PGPORT="$(sed -n 4p "$d/postmaster.pid")"; PGHOST="$(sed -n 5p "$d/postmaster.pid")"; [ -n "$PGHOST" ] || PGHOST=127.0.0.1; export PGPORT PGHOST; break
 fi
done
[ -n "$found" ] || exit 7
T="$(printf '\t')"; export PGOPTIONS='-c lock_timeout=20s -c statement_timeout=50s'
q() { printf '%s\n' "$2" | psql -XAtqw -F "$T" -v ON_ERROR_STOP=1 -U "${POSTGRES_USER:-postgres}" -d "$1" -f -; }
OURS="nspname !~ '^(pg_|information_schema)'"
q postgres "select 'role', rolname::text, md5(a::text) from pg_authid a where rolname !~ '^pg_'
 union all select 'role', 'member:'||roleid::regrole||':'||member::regrole, md5(m::text) from pg_auth_members m where member::regrole::text !~ '^pg_'
 union all select 'role', 'setting:'||setdatabase||':'||setrole, md5(s::text) from pg_db_role_setting s
 union all select 'role', 'server:'||name, md5(string_agg(coalesce(setting,''), '|' order by seqno)) from pg_file_settings group by name
 union all select 'grant', 'database:'||datname::text, md5(coalesce(datacl::text,'')||datallowconn||datconnlimit||datdba) from pg_database;" || exit 9
NAMES="$(q postgres "select datname from pg_database where datallowconn and not datistemplate;")" || exit 9
for d in $NAMES; do
 q "$d" "select 'grant', current_database()||':'||n.nspname||'.'||c.relname, md5(coalesce(c.relacl::text,'')||c.relowner||c.relrowsecurity||c.relkind::text||coalesce((select string_agg(attname||attacl::text, ',' order by attnum) from pg_attribute where attrelid=c.oid and attacl is not null),'')) from pg_class c join pg_namespace n on n.oid=c.relnamespace where $OURS and c.relkind in ('r','p','v','m','S')
 union all select 'grant', current_database()||':'||p.oid::regprocedure::text, md5(coalesce(p.proacl::text,'')||p.proowner||p.prosecdef||md5(coalesce(p.prosrc,'')||coalesce(p.proconfig::text,''))) from pg_proc p join pg_namespace n on n.oid=p.pronamespace where $OURS
 union all select 'grant', current_database()||':schema:'||nspname, md5(coalesce(nspacl::text,'')||nspowner) from pg_namespace where $OURS
 union all select 'grant', current_database()||':default:'||oid, md5(d::text) from pg_default_acl d
 union all select 'schema', current_database()||':'||n.nspname||'.'||c.relname, md5(concat_ws('|', c.relkind, c.relrowsecurity, c.relforcerowsecurity, c.reloptions::text, c.relreplident, c.relpersistence,
  (select string_agg(concat_ws(':', a.attname, format_type(a.atttypid,a.atttypmod), a.attnotnull, a.attidentity, a.attgenerated, pg_get_expr(f.adbin,f.adrelid)), ',' order by a.attnum) from pg_attribute a left join pg_attrdef f on f.adrelid=a.attrelid and f.adnum=a.attnum where a.attrelid=c.oid and a.attnum>0 and not a.attisdropped),
  (select string_agg(concat_ws(':', conname, pg_get_constraintdef(k.oid), convalidated), ',' order by conname) from pg_constraint k where conrelid=c.oid),
  (select string_agg(concat_ws(':', tgname, tgenabled, pg_get_triggerdef(g.oid)), ',' order by tgname) from pg_trigger g where tgrelid=c.oid and not tgisinternal),
  (select string_agg(concat_ws(':', polname, polcmd, polpermissive, polroles::text, pg_get_expr(polqual,polrelid), pg_get_expr(polwithcheck,polrelid)), ',' order by polname) from pg_policy where polrelid=c.oid),
  (select string_agg(pg_get_indexdef(indexrelid)||indisvalid, ',' order by indexrelid::regclass::text) from pg_index where indrelid=c.oid),
  (select string_agg(pg_get_ruledef(r.oid)||ev_enabled::text, ',' order by rulename) from pg_rewrite r where ev_class=c.oid))) from pg_class c join pg_namespace n on n.oid=c.relnamespace where $OURS and c.relkind in ('r','p','v','m','S')
 union all select 'schema', current_database()||':(other objects)', md5(concat_ws('|', (select string_agg(extname||extversion, ',' order by extname) from pg_extension), (select string_agg(evtname||evtevent||evtenabled::text, ',' order by evtname) from pg_event_trigger),
  (select string_agg(y.typname||':'||coalesce((select string_agg(enumlabel, ',' order by enumsortorder) from pg_enum where enumtypid=y.oid),''), ',' order by y.typname) from pg_type y join pg_namespace n on n.oid=y.typnamespace where $OURS), (select string_agg(p::text, ',' order by pubname) from pg_publication p)))
 union all select 'rows', current_database()||':'||schemaname||'.'||sequencename, coalesce(last_value::text,'-') from pg_sequences where schemaname !~ '^(pg_|information_schema)';
 select format('select %L, %L, count(*)||'' ''||coalesce(sum((''x''||substr(md5(xmin::text||ctid::text),1,8))::bit(32)::bigint),0) from only %I.%I', 'rows', current_database()||':'||schemaname||'.'||tablename, schemaname, tablename) from pg_tables where schemaname !~ '^(pg_|information_schema)' \\gexec" || exit 9
done
"""

GONE = re.compile(r"find: .*: (?:No such file or directory|No such process|Invalid argument|Not a directory)")


def read_all(errors, what):
    """A walk may miss what ended meanwhile. Any other complaint means that something was not read."""
    bad = [line for line in errors.splitlines() if line.strip() and not GONE.fullmatch(line.strip())]
    need(not bad, what + " could not be read completely")


def absent(errors):
    return bool(errors.strip()) and all(re.search(r"no such (?:object|container)", line, re.I) for line in errors.splitlines() if line.strip())


LOCAL = threading.local()


class Machine:
    def __init__(self, name, prefix, noise, own=()):
        self.name, self.prefix, self.noise, self.own = name, list(prefix), noise, set(own)
        self.error, self.timed, self.pg, self.boxes, self.cut, self.waited = "", None, {}, {}, [], set()

    def run(self, *args, data=None, ok=(0,), limit=120):
        p = subprocess.run([*self.prefix, *args], input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=limit, env=dict(os.environ, LC_ALL="C"))
        self.error = p.stderr.decode("utf8", "replace")
        need(p.returncode in ok, self.name + " could not be read: " + Path(args[0]).name)
        return p.stdout

    def walk(self, job, limit=120):
        args = ["env", "LC_ALL=C", *job] if self.prefix else list(job)
        p = subprocess.run([*self.prefix, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=limit, env=dict(os.environ, LC_ALL="C"))
        need(p.returncode in (0, 1) and (p.returncode == 0 or p.stderr.strip()), self.name + " could not be walked")
        read_all(p.stderr.decode("utf8", "replace"), self.name)
        return p.stdout

    def root(self):
        """The machine's root folder as the host sees it."""
        if not self.prefix:
            return ""
        pid = subprocess.run(["docker", "inspect", "-f", "{{.State.Pid}}", self.prefix[-1]], capture_output=True, text=True, check=True, timeout=60).stdout.strip()
        need(pid.isdigit() and int(pid) > 1, self.name + " does not run")
        return "/proc/" + pid + "/root"

    def files(self, whole=False, only=None):
        host = not self.prefix
        cut = ["/proc", "/sys", "/dev", *self.noise, *self.cut, *([] if whole or not host else SLOW)]
        roots = ["/"] + ([] if whole or not host else [p for p in FAST if os.path.isdir(p)])
        skip = [x for p in cut for x in ("-path", p, "-o")][:-1]
        jobs = [("find", "/", "(", *skip, ")", "-prune", "-o", "-printf", FORMAT)]
        if len(roots) > 1:
            jobs.append(("find", *roots[1:], "-printf", FORMAT))
        if not host or os.path.isdir("/dev/shm"):
            jobs.append(("find", "/dev/shm", "-printf", FORMAT))
        if whole and host:
            # A hosted machine reads its large folders from a cold disk, so they are walked side by side.
            jobs[0] = ("find", "/", "(", *skip, *[x for p in SLOW for x in ("-o", "-path", p + "/*")], ")", "-prune", "-o", "-printf", FORMAT)
            jobs += [("find", os.path.join(p, name), "-printf", FORMAT) for p in SLOW if os.path.isdir(p) for name in sorted(os.listdir(p))]
        if only is not None:
            jobs = [("find", *depth, "-printf", FORMAT) for depth in only]
        # These only read. Without the mark the guard would take its own reading for the trial's work, and wait for itself.
        with ThreadPoolExecutor(8, initializer=lambda: setattr(LOCAL, "quiet", True)) as pool:
            raw = b"".join(pool.map(lambda job: self.walk(job, 900 if whole else 120), jobs))
        late = [p for p in self.noise if p.startswith(tuple(s + "/" for s in SLOW))]   # not cut by the walk of the large folders
        out, root = {}, self.root()
        for row in raw.split(b"\0")[:-1]:
            *info, path = row.decode("utf8", "surrogateescape").split("\t", 10)
            if ENGINE.fullmatch(path) or any(inside(path, p) for p in late):
                continue
            extra = ""
            if info[0] == "d":
                # A folder's own times follow its entries. So its access list is read by itself.
                try:
                    names = sorted(os.listxattr(root + path, follow_symlinks=False))
                    extra = sha(b"\0".join(n.encode() + b"=" + os.getxattr(root + path, n, follow_symlinks=False) for n in names))[:16] if names else ""
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    need(exc.errno in (95, 61), self.name + " folder attributes could not be read")
            out[path.encode("utf8", "surrogateescape").decode("utf8", "backslashreplace")] = (*info, extra)
        need(only is not None or "/etc" in out and "/root" in out, self.name + " file list is incomplete")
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
        # No service manager at all is an answer. One that does not answer is not.
        listing = "if command -v systemctl >/dev/null && test -d /run/systemd/system; then systemctl list-units --no-legend --plain %s; else echo NONE; fi"
        def units(words):
            for attempt in range(30):
                try:
                    return [line.split() for line in self.run("sh", "-c", listing % words).decode().splitlines() if line.strip() and line.strip() != "NONE"]
                except Refused:
                    if attempt == 29:
                        raise
                    time.sleep(1)
        if self.timed is None:
            # What the machine's own timers start comes and goes by itself. Timers that appear later are not among these.
            self.timed = {row[0].rsplit(".", 1)[0] + ".service" for row in units("--all --type=timer")}
        for fields in units("--type=service,socket,timer --state=active,failed"):
            if fields[0] not in self.timed | IDLE:
                out["unit", fields[0]] = fields[2]
        for line in self.run("sh", "-c", 'for f; do [ ! -e "/proc/sys/$f" ] || printf "%s\\t%s\\n" "$f" "$(tr "\\t" " " <"/proc/sys/$f")"; done', "sh", *SYSCTL).decode().splitlines():
            name, value = line.split("\t")
            out["sysctl", name] = value
        rules = self.run("sh", "-c", "if command -v nft >/dev/null; then nft -s list ruleset; else echo NONE; fi")
        out["network", "firewall rules"] = sha(rules)
        state = self.run("sh", "-c", 'command -v docker >/dev/null || { echo none; exit 0; }; if m="$(docker info 2>&1)"; then echo on; else case "$m" in *"Cannot connect"*|*"failed to connect"*|*"daemon running"*) echo off;; *) exit 8;; esac; fi').decode().strip()
        out["unit", "container engine"] = state
        self.pg, self.boxes = {}, {}
        inner = self.engine(out) if state == "on" else {}
        return out, inner

    def lists(self):
        """Every package with its files."""
        out, name = {}, None
        for line in self.run("sh", "-c", 'cd /var/lib/dpkg/info; for p in *.list; do echo "= $p"; cat "$p"; echo; done').decode("utf8", "backslashreplace").splitlines():
            if line.startswith("= "):
                name = line[2:-5]
                out[name] = []
            elif line:
                out[name].append(line)
        return out

    def engine(self, out):
        ids = self.run("docker", "ps", "-aq", "--no-trunc").decode().split()
        running, walks, still = [], {}, []
        rows = []
        if ids:
            raw = self.run("docker", "inspect", *ids, ok=(0, 1))
            # A container that went away while this ran is an answer, not a failure. Nothing else is.
            need(not self.error.strip() or absent(self.error), self.name + " containers could not be read")
            rows = json.loads(raw)
            need(len(rows) + len(self.error.splitlines()) >= len(ids), self.name + " containers are missing")
        self.cut = []
        for c in rows:
            cid, name, mounts = c["Id"], c["Name"].lstrip("/"), c.get("Mounts") or []
            if cid in self.own:
                # A disk of a virtual machine is read inside that machine.
                self.cut += [str(Path(m["Source"]).parent) for m in mounts if m["Type"] == "volume"]
                continue
            up, paused = c["State"]["Running"], c["State"]["Paused"]
            nets = {k: sorted(set(v.get("Aliases") or []) - {cid[:12]}) for k, v in c["NetworkSettings"]["Networks"].items()}
            shape = sha(json.dumps([c["Config"], c["HostConfig"], sorted([m["Type"], m.get("Name") or m.get("Source", ""), m["Destination"], m["RW"]] for m in mounts), nets], sort_keys=True))
            out["container", name] = " ".join((cid, c["Image"], str(up).lower(), str(paused).lower(), c["State"]["StartedAt"], shape))
            test = (c["Config"].get("Healthcheck") or {}).get("Test") or []
            self.boxes[cid] = name, tuple(test[1:])
            if any(e.startswith("PGDATA=") for e in c["Config"].get("Env") or []) or re.search("postgres", c["Config"]["Image"] + name):
                for m in mounts:
                    self.pg[m["Source"]] = self.pg.get(m["Source"], False) or up
                if up and not paused:
                    running.append((name, (cid, c["State"]["StartedAt"])))
            if up:
                walks["/proc/" + str(c["State"]["Pid"]) + "/root/"] = name
            else:
                still.append((cid, name))
        for kind, args in (("volume", ("volume", "ls", "--format", "{{.Name}}\t")), ("network", ("network", "ls", "--no-trunc", "--format", "{{.Name}}\t{{.ID}}")),
                           ("image", ("image", "ls", "-a", "--no-trunc", "--format", "{{.Repository}}:{{.Tag}}@{{.ID}}\t"))):
            for line in self.run("docker", *args).decode().splitlines():
                name, _, value = line.partition("\t")
                out[kind, name] = value
        for name, start in running:
            raw, idle = None, 0
            # One start of a container is waited for once. Later readings ask it again every time, but only once each.
            known = start in self.waited
            for attempt in range(1 if known else 30):
                try:
                    p = subprocess.run([*self.prefix, "docker", "exec", "-i", name, "sh", "-s"], input=READ_DB.encode(), capture_output=True, timeout=90)
                    idle = idle + 1 if p.returncode == 7 else 0
                    if p.returncode == 0 or idle == (1 if known else 5):
                        # A container made from the database image may run something else. Then it holds no server to ask.
                        raw = p.stdout if p.returncode == 0 else b"role\tserver:\tnone\n"
                        break
                except subprocess.TimeoutExpired:
                    pass
                if not known:
                    time.sleep(1)
            if raw is None or idle:
                self.waited.add(start)
            if raw is None:
                out["db-role", name + "/unreadable"] = "unreadable"
                continue
            for line in raw.decode().splitlines():
                kind, what, value = line.split("\t")
                out["db-" + kind, name + "/" + what] = value
        # What a container holds beside its volumes: of a running one every file, of a stopped one what differs from its image.
        held = {name: {} for name in walks.values()}
        if walks:
            for row in self.walk(("find", *walks, "-xdev", "-printf", FORMAT)).split(b"\0")[:-1]:
                *info, path = row.decode("utf8", "backslashreplace").split("\t", 10)
                head = re.match(r"/proc/\d+/root/", path)[0]
                held[walks[head]]["/" + path[len(head):]] = (*info, "")
            for name in [n for n, files in held.items() if not files]:
                del held[name]   # it ended before it was read. If it still runs, it was not read
                left = json.loads(self.run("docker", "inspect", name, ok=(0, 1)) or b"[]")
                need(not any(c["State"]["Running"] and "/proc/" + str(c["State"]["Pid"]) + "/root/" in walks for c in left), self.name + " container " + name + " could not be read")
        for cid, name in still:
            rows = [line.split(" ", 1) for line in self.run("docker", "diff", cid).decode("utf8", "replace").splitlines()]
            paths = sorted(p for k, p in rows if k != "D" and not any(q.startswith(p + "/") for _, q in rows))
            parts = ["".join(sorted(k + p + "\n" for k, p in rows))]
            if paths:
                parts.append(self.run("sh", "-c", 'c=$1; shift; for p; do docker cp "$c:$p" - | sha256sum; done', "sh", cid, *paths[:60]).decode())
            out["container-file", name + ":stopped"] = sha("".join(parts))
        return held

    def read(self, whole=False):
        rest, held = self.rest()
        files = self.files(whole)
        for source, up in self.pg.items():
            own = {p for p in files if p.startswith(source + "/") and PGDATA.fullmatch(p[len(source) + 1:])}
            if not up and own:
                rest["volume", source + ":at-rest"] = sha(json.dumps(sorted((p, files[p]) for p in own)))
            for p in own:
                del files[p]
        return dict(files=files, rest=rest, held=held)


def differ(a, b):
    """(path, changes) between two file lists."""
    for path in sorted(set(a) | set(b)):
        x, y = a.get(path), b.get(path)
        if x == y:
            continue
        if x is None:
            yield path, ("made",)
        elif y is None:
            yield path, ("removed",)
        else:
            diff = [f for f, p, q in zip(FIELDS, x, y) if p != q]
            if x[0] == y[0] == "d":
                # A folder's times and size follow its entries, which are listed themselves.
                diff = [f for f in diff if f in ("mode", "owner", "group", "inode", "xattr")]
            elif diff != ["touched"]:
                diff = [f for f in diff if f not in ("touched", "links")] or diff
            if diff:
                yield path, tuple(diff)


def compare(before, after):
    """(kind, what, changes) for everything that differs."""
    for path, diff in differ(before["files"], after["files"]):
        yield "file", path, diff
    a, b = before["rest"], after["rest"]
    same = lambda name: a.get(("container", name), "-").split(" ")[:1] == b.get(("container", name), "+").split(" ")[:1]
    for name in sorted(set(before.get("held", {})) & set(after.get("held", {}))):
        if same(name):
            again = a["container", name].split(" ")[4] != b["container", name].split(" ")[4]
            for path, diff in differ(before["held"][name], after["held"][name]):
                if again and path in ("/etc/hosts", "/etc/hostname", "/etc/resolv.conf"):
                    continue   # the engine writes these at every start
                yield "container-file", name + ":" + path, diff
    for key in sorted(set(a) | set(b)):
        if key[0] == "process":
            if set(b.get(key, ())) - set(a.get(key, ())):
                yield *key, ("started",)
        elif key[1].endswith((":stopped", ":at-rest")) and key[0] in ("container-file", "volume"):
            # Comparable only while it stayed stopped. Starting and stopping are listed themselves.
            if key in a and key in b and a[key] != b[key] and (key[0] == "volume" or same(key[1].rsplit(":", 1)[0])):
                yield key[0], key[1], ("changed",)
        elif a.get(key) != b.get(key):
            change = "made" if key not in a else "removed" if key not in b else "changed"
            if key[0] == "container" and change == "changed":
                x, y = a[key].split(" "), b[key].split(" ")
                change = ("replaced" if x[:2] != y[:2] else "changed" if x[2:5] == y[2:5] or x[5:] != y[5:] else "stopped" if (x[2], y[2]) == ("true", "false")
                          else "started" if y[2] == "true" else "changed")
            yield key[0], key[1], (change,)


def carry(before, now):
    """While a machine's container engine is off, what it last held is kept, so that a change is seen once it is on again."""
    if now["rest"].get(("unit", "container engine")) == "on" or not any(k[0] in ENGINE_KINDS and k != ("network", "firewall rules") for k in before["rest"]):
        return
    now["rest"].update({k: v for k, v in before["rest"].items() if k[0] in ENGINE_KINDS and k != ("network", "firewall rules")})
    now["held"] = before.get("held", {})


def inside(path, root):
    return path == root or path.startswith(root + "/")


# ---- the guard -------------------------------------------------------------------------------

WRITES = {"os.mkdir", "os.chmod", "os.chown", "os.rename", "os.remove", "os.rmdir", "os.link", "os.symlink", "os.truncate",
          "shutil.copyfile", "shutil.move", "shutil.rmtree", "os.utime", "os.setxattr", "os.removexattr"}
STARTS = {"subprocess.Popen", "os.posix_spawn", "os.system", "os.fork", "os.forkpty", "os.exec"}
TALKS = {"socket.connect", "socket.sendto", "socket.sendmsg", "socket.bind"}
LARGE = {"/usr", "/opt", "/usr/bin", "/usr/sbin", "/usr/lib", "/usr/share", "/usr/libexec", "/usr/local", "/usr/local/lib", "/usr/local/share", "/usr/include", "/usr/src"}


def connections():
    """What this process holds open and could use without opening anything: connections, and files open for writing."""
    out = {}
    for fd in os.listdir("/proc/self/fd"):
        try:
            to = os.readlink("/proc/self/fd/" + fd)
            if to.startswith("socket:"):
                out[fd, to] = "socket"
            elif to.startswith("/") and not to.startswith(("/dev/", "/proc/")):
                with open("/proc/self/fdinfo/" + fd) as f:
                    flags = int(re.search(r"^flags:\s*(\d+)", f.read(), re.M)[1], 8)
                if flags & (os.O_WRONLY | os.O_RDWR):
                    out[fd, to] = to
        except (OSError, TypeError):
            pass   # closed meanwhile
    return out


def shown(value, text):
    """The whole word, not a part of a longer one."""
    return bool(re.search(r"(?<![A-Za-z0-9_/.-])" + re.escape(value) + r"(?![A-Za-z0-9_/-]|\.[A-Za-z0-9])", text))


def plain_hosts(text, name, short, addresses):
    """Nothing in the machine's name list but the lines every machine has and its own name."""
    usual = {("127.0.0.1", "localhost"), ("::1", "localhost"), ("::1", "ip6-localhost"), ("::1", "ip6-loopback"), ("fe00::", "ip6-localnet"), ("fe00::0", "ip6-localnet"), ("ff00::", "ip6-mcastprefix"),
             ("ff00::0", "ip6-mcastprefix"), ("ff02::1", "ip6-allnodes"), ("ff02::2", "ip6-allrouters")}
    for line in text.splitlines():
        address, *names = line.split("#")[0].split() or [""]
        for n in names:
            if (address, n) not in usual and not (address in addresses and n in (name, short)):
                return False
    return True


def engine_wrote(what, entry, text, hostname, servers):
    """Whether one of the files the engine writes at every start holds only what the engine writes. `servers` are the host's own name servers."""
    if what == "/.dockerenv":
        return entry[0] == "f" and entry[4] == "0"
    if what == "/etc/mtab":
        return entry[0] == "l" and entry[9] in ("/proc/mounts", "../proc/self/mounts")
    if what == "/etc/hostname":
        return entry[0] == "f" and text == hostname + "\n"
    lines = {line.strip() for line in text.splitlines() if line.strip() and not line.startswith("#")}
    return entry[0] == "f" and all(line == "nameserver 127.0.0.11" or line in servers or line.startswith("options ") for line in lines)


def settings(c, base):
    """How a virtual machine was started, where it differs from a plain start of a plain system."""
    config, host = c["Config"], c["HostConfig"]
    plain = set(base["Config"].get("Env") or [])
    for e in config.get("Env") or []:
        if e not in plain:
            yield "env:" + e.split("=", 1)[0] + ":" + sha(e)[:12]
    if host.get("Privileged"):
        yield "privileged"
    for field, word in (("CapAdd", "cap"), ("ExtraHosts", "host"), ("Dns", "dns"), ("DnsOptions", "dns"), ("DnsSearch", "dns"), ("Links", "link"), ("VolumesFrom", "volumes"), ("GroupAdd", "group")):
        for x in host.get(field) or []:
            yield word + ":" + str(x)
    for x in host.get("SecurityOpt") or []:
        if not (host.get("Privileged") and x == "label=disable"):
            yield "security:" + x
    for x in host.get("Devices") or []:
        yield "device:" + x["PathOnHost"]
    for x, options in (host.get("Tmpfs") or {}).items():
        yield "tmpfs:" + x + (":" + options if options else "")
    for x, value in (host.get("Sysctls") or {}).items():
        yield "sysctl:" + x + "=" + value
    for field in ("PidMode", "UTSMode", "UsernsMode", "CgroupParent"):
        if host.get(field):
            yield field + ":" + host[field]
    if host.get("IpcMode") not in ("", "private", None):
        yield "IpcMode:" + host["IpcMode"]
    if host.get("CgroupnsMode") not in ("", "private", None):
        yield "CgroupnsMode:" + host["CgroupnsMode"]
    if (host.get("RestartPolicy") or {}).get("Name") not in ("", "no", None):
        yield "restart:" + host["RestartPolicy"]["Name"]
    for port in host.get("PortBindings") or {}:
        yield "port:" + port
    if config.get("User"):
        yield "user:" + config["User"]
    short = c["Id"][:12]
    if config.get("Hostname") not in ("", short):
        yield "hostname:" + config["Hostname"]
    yield "start:" + " ".join([*(config.get("Entrypoint") or []), *(config.get("Cmd") or [])])
    for net, n in c["NetworkSettings"]["Networks"].items():
        yield "network:" + net
        for alias in n.get("Aliases") or []:
            if alias not in (short, c["Name"].lstrip("/")):
                yield "alias:" + net + ":" + alias


def mount_name(m):
    """A disk the engine named itself goes by its place. Any other says where it comes from."""
    if m["Type"] == "volume" and re.fullmatch("[0-9a-f]{64}", m.get("Name", "")):
        return m["Destination"]
    return m["Destination"] + "<-" + (m.get("Name") or m.get("Source") or m["Type"])


class Window:
    def __init__(self, machine, reach, label):
        self.machine, self.reach, self.machines, self.label, self.paused = machine, reach, {machine, *(m for m, _ in reach)}, label, False

    def owns(self, name, kind, what, change):
        """On its own machine a block may do anything. On another only what its entry names."""
        return name == self.machine or any(name == m and fits(at, kind, what, change) for m, at in self.reach)


def places(rows, found):
    """The places of these blocks on other machines, with the blanks as the person filled them."""
    out, filled = [], {}
    for label, blanks in found:
        for (name, blank), value in blanks:
            value = value[1:-1] if value[:1] == "'" else value
            filled[label, name] = filled[label, blank] = value
    for row in rows:
        for at in row["places"]:
            # Without a value it names no place at all.
            parts = [filled.get((row["block"], part[1:-1]), "") if part[:1] == "{" else part for part in re.findall(r"\{[^{}]+\}|[^{}]+", at["what"])]
            if all(parts) and ".." not in "".join(parts).split("/"):
                text = re.findall(r"\{[^{}]+\}|[^{}]+", at["what"])
                out.append((row["machine"], dict(at, what="".join(re.escape(v) if t[:1] == "{" else "[^/]*".join(map(re.escape, t.split("*"))) for t, v in zip(text, parts)))))
    return out


def fits(at, kind, what, change):
    return at["kind"] == kind and re.fullmatch(at["what"], what) is not None and set(change) <= set(at["change"])


class Guard:
    def __init__(self, known, allow, out=None, here=None):
        raw = Path(allow).read_bytes()
        self.doc, self.allow_pin = check_allow(json.loads(raw)), sha(raw)
        self.blocks = Blocks(known, self.doc["standins"], self.doc["joined"])
        self.known_pin = sha("\n".join(sorted(known)))
        self.out, self.here = out or sys.stdout, Path(here or Path(__file__).parent).resolve()
        self.lock, self.local = threading.RLock(), LOCAL
        self.machines, self.state, self.active, self.changes = {}, None, [], 0
        self.found, self.used, self.windows, self.labels = [], set(), 0, set()
        self.strays = {}
        self.stage_name, self.last, self.sites, self.seen = "begin", "-", [], []
        self.sealed, self.chosen, self.took = {}, {}, []
        self.ids, self.reached, self.sources, self.cooked, self.lists0 = {}, set(), {}, set(), None
        self.env0, self.done, self.slow, self.fds, self.named = None, False, None, set(), set()
        self.pid, self.watcher, self.clock = os.getpid(), None, None
        sys.addaudithook(self.hook)

    # -- reporting
    def say(self, *words):
        print(*words, file=self.out, flush=True)

    def violation(self, kind, machine, what, change):
        key = kind, machine, what, "+".join(change)
        with self.lock:
            self.found.append(key)
        self.say("GUARD_VIOLATION", kind, machine, json.dumps(what, ensure_ascii=False), key[3], "stage=" + self.stage_name, "after=" + self.last, "near=" + ",".join(self.sites[-3:]))

    def ran(self, name, runs):
        """Whether the container of this name is the one the entry describes."""
        quiet, self.local.quiet = getattr(self.local, "quiet", False), True
        try:
            done = subprocess.run(["docker", "inspect", "--type", "container", name], capture_output=True, text=True, timeout=60)
            c = json.loads(done.stdout)[0] if done.returncode == 0 else None
        finally:
            self.local.quiet = quiet
        return c is not None and runs == dict(image=c["Config"]["Image"], command=[c["Path"], *c["Args"]], network=c["HostConfig"]["NetworkMode"])

    def judge(self, kind, machine, what, change, rest=None, files=None, note=()):
        for row in self.doc["allow"]:
            if "final" in row and (files is None or what not in files or any(dict(zip(FIELDS, files[what]))[k] != v for k, v in row["final"].items())):   # all of it, also what did not change just now
                continue
            if (row["machine"], row["kind"]) == (machine, kind) and fnmatchcase(what, row["what"]) and set(change) <= set(row["change"]) \
                    and ("stage" not in row or fnmatchcase(self.stage_name, row["stage"])) and not (kind == "file" and any(inside(what, p) for p in PROTECTED)) \
                    and ("runs" not in row or self.ran(what, row["runs"])):
                self.used.add(row["id"])
                return True
        for row in self.doc["services"] if rest else ():
            if (row["machine"], row["kind"]) == (machine, kind) and fnmatchcase(what, row["what"]) and not (kind in ("file", "container-file") and set(change) & {"mode", "owner", "group", "xattr"}):
                how, name = row["running"].split(":", 1)
                value = rest.get((how, name), "")
                if value.split(" ")[2:3] == ["true"] if how == "container" else value == "active":
                    return True
        self.violation(kind, machine, what, (*change, *note))
        return False

    # -- what the trial's own process does while a block is running
    def hook(self, event, args):
        if event not in WRITES and event not in STARTS and event not in TALKS and event != "open":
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
        frame, chain = sys._getframe(1), []
        while frame and len(chain) < 4:
            name = Path(frame.f_code.co_filename)
            if name.name not in ("footprint.py", "job_channels.py") and name.parent == self.here:
                # The functions and who called them, so that one entry never opens everything a file or a common helper does.
                chain.append((name.name, re.sub(r"[^\w.]", "", frame.f_code.co_qualname.replace(".<locals>", ""))))
            frame = frame.f_back
        site = chain[0][0] + ":" + "<".join(f for _, f in chain) if chain else "outside:unknown"
        if site not in self.sites[-3:]:
            self.sites.append(site)
        if event in STARTS and getattr(self.local, "start", 0):
            # The one process that carries the block itself.
            self.local.start -= 1
            return
        self.pause()
        if self.active:
            self.judge("action", "pc3", site + ":" + event, ("made",))

    def pause(self):
        """The trial begins to do something while its block waits for an answer. From here to the answer the block does nothing."""
        token = getattr(self.local, "answering", None)
        if token and not token.paused:
            sys.setprofile(None)
            with self.lock:
                self.settle()
                token.paused = True

    @contextmanager
    def answering(self, token):
        """Around the trial's own work on one answer. Nothing is read when it only thinks."""
        outer, self.local.answering = getattr(self.local, "answering", None), token
        def libraries(frame, event, arg):
            # A library may talk to a server without Python noticing it.
            module = None
            if event == "call":
                module = frame.f_code.co_filename
            elif event == "c_call":
                module = getattr(sys.modules.get(str(getattr(arg, "__module__", ""))), "__file__", None)
            if module and ("/site-packages/" in module or "/dist-packages/" in module):
                self.pause()
        sys.setprofile(libraries)
        try:
            yield
        finally:
            sys.setprofile(None)
            self.local.answering = outer
            if token.paused:
                with self.lock:
                    self.settle()
                    token.paused = False

    def watch(self):
        """Connections which appear while a block runs, also those no Python code opened."""
        self.local.quiet = True
        while self.active:
            self.held()
            time.sleep(0.05)

    def held(self):
        for key, what in connections().items():
            if key not in self.fds and key not in self.named:
                self.named.add(key)
                self.judge("action", "pc3", "held:" + what, ("made",))

    # -- readings
    def snapshot(self):
        began = time.monotonic()
        def one(m):
            self.local.quiet = True
            try:
                return m.name, m.read()
            finally:
                self.local.quiet = False
        with ThreadPoolExecutor(len(self.machines)) as pool:
            out = dict(pool.map(one, list(self.machines.values())))
        for name, found in processes(self.ids, {m.name: m.boxes for m in self.machines.values()}).items():
            if name in out:
                out[name]["rest"].update({("process", what): since for what, since in found.items()})
        self.took.append(time.monotonic() - began)
        return out

    def settle(self):
        """Read everything. A change belongs to a block only on a machine where one was at work since the last reading.

        While a program the trial left there is still alive, nobody can tell whose change it is. Then it belongs to no block and is named `shared`."""
        quiet, self.local.quiet = getattr(self.local, "quiet", False), True
        try:
            now = self.snapshot()
            self.readable(now)
            for name, state in now.items():
                carry(self.state[name], state)
                there = self.state[name]["rest"]
                strays = {(what, one) for what, one in self.strays.get(name, ()) if one in there.get(("process", what), ())}
                for kind, what, change in compare(self.state[name], state):
                    self.changes += 1
                    mine = any(w.owns(name, kind, what, change) for w in self.active if not w.paused)
                    if mine and not strays:
                        continue
                    if not self.judge(kind, name, what, change, state["rest"], state["files"], ("shared",) if mine else ()) and kind == "process" and not mine:
                        strays |= {(what, one) for one in set(state["rest"][kind, what]) - set(there.get((kind, what), ()))}
                self.strays[name] = strays
            self.state = now
            self.environment()
        finally:
            self.local.quiet = quiet

    def readable(self, now):
        """A database that gave no answer is never taken as unchanged, and no entry can allow it."""
        for name, state in now.items():
            for kind, what in state["rest"]:
                if kind == "db-role" and what.endswith("/unreadable"):
                    self.violation(kind, name, what, ("unreadable",))

    def near(self, script):
        """The large system folders a block names. They are too large to read whole around every block."""
        out = set()
        for path in re.findall(r"(?<![\w.$}/-])/(?:usr|opt)/[\w./@+-]+", script):
            path = os.path.normpath(path.rstrip("."))
            while path not in LARGE and not os.path.lexists(path) and os.path.dirname(path) not in LARGE:
                path = os.path.dirname(path)
            if path not in LARGE and not any(inside(path, p) for p in FAST):
                out.add(path)
        return {p for p in out if not any(p != q and inside(p, q) for q in out)}

    def around(self, paths):
        """Their state, and whether the block found them as they were last seen."""
        quiet, self.local.quiet = getattr(self.local, "quiet", False), True
        try:
            there = sorted(p for p in paths if os.path.lexists(p))
            return self.machines["pc3"].files(only=[there]) if there else {}
        finally:
            self.local.quiet = quiet

    def begin(self, origin):
        """Before the trial builds anything. `origin` was written by the job's very first step."""
        hosted()
        noise = [r["path"] for r in self.doc["noise"]]
        host = self.machines["pc3"] = Machine("pc3", [], noise)
        self.env0, self.fds = names_now(), set(connections())
        self.origin, pin = None, "-"
        self.local.quiet = True
        try:
            try:
                raw = Path(origin).read_bytes()
                doc, pin = json.loads(raw), sha(raw)
                rest = {tuple(k.split("\0", 1)): set(v) if k.startswith("process\0") else v for k, v in doc["rest"].items()}
                self.origin = dict(files={k: tuple(v) for k, v in doc["files"].items()}, rest=rest, held={})
                self.lists0, self.env0, self.slow, self.clock = doc["lists"], doc["env"], {k: tuple(v) for k, v in doc["slow"].items()}, doc["clock"]
            except (OSError, ValueError, KeyError):
                self.violation("file", "pc3", "origin", ("removed",))
                self.slow, self.clock = slow_only(host.files(True)), clock()
        finally:
            self.local.quiet = False
        self.say("GUARD_BEGIN allow=" + self.allow_pin, "official=" + self.known_pin, "origin=" + pin)

    def origin_lists(self):
        return self.lists0 or {}

    def seal(self, ids, bases):
        """The machines are built. What they hold beyond a plain system must be on the list."""
        noise = [r["path"] for r in self.doc["noise"]]
        need(self.env0 is not None and ids and set(ids) == set(bases), "machines")
        self.stage_name = "machines"
        host = self.machines["pc3"]
        host.own, self.ids = set(ids.values()), dict(ids)
        for name, cid in ids.items():
            self.machines[name] = Machine(name, ["docker", "exec", "-i", cid], noise)
        self.local.quiet = True
        plain, pulled = {}, []
        try:
            def look(*args):
                return json.loads(subprocess.run(["docker", *args], capture_output=True, check=True, timeout=120).stdout)
            began = time.monotonic()
            self.state = self.snapshot()
            took = time.monotonic() - began
            made = {name: look("inspect", cid)[0] for name, cid in ids.items()}
            images = {name: look("image", "inspect", c["Image"])[0] for name, c in made.items()}
            for base in sorted(set(bases.values())):
                # A builder keeps the plain image to itself. This one is only read, and a tag which has moved meanwhile does not fit the recipe.
                if subprocess.run(["docker", "image", "inspect", base], capture_output=True, timeout=120).returncode:
                    subprocess.run(["docker", "pull", "-q", "--platform", "linux/amd64", base], capture_output=True, check=True, timeout=600)
                    pulled.append(base)
            floor = {base: look("image", "inspect", base)[0] for base in set(bases.values())}
            # A virtual PC's disk is explained by the exact commands that made it, or file by file.
            starts = {name: (base,) for name, base in bases.items()}
            for name, c in made.items():
                lines = recipe(c["Image"], bases[name])
                if lines == []:
                    continue
                for row in self.doc["recipes"]:
                    if row["machine"] == name and row["base"] == bases[name] and row["lines"] == lines:
                        # The same disk started the same way, and left alone. What a start makes by itself is not the trial's work.
                        how = c["HostConfig"]
                        starts[name] = (c["Image"], "--hostname", c["Config"]["Hostname"], "--cgroupns", how["CgroupnsMode"] or "private", *(["--privileged"] if how["Privileged"] else []),
                                        *(x for t in sorted(how.get("Tmpfs") or {}) for x in ("--tmpfs", t)), *(x for m in sorted(c["Mounts"], key=mount_name) if m["Type"] == "volume" for x in ("-v", m["Destination"])),
                                        "--entrypoint", c["Path"], c["Image"], *c["Args"])
                        self.cooked.add(name)
                        break
                else:
                    self.say("GUARD_RECIPE", name, bases[name], json.dumps(lines, ensure_ascii=False))
                    self.violation("setting", name, "recipe", ("changed",))
            for base in sorted(set(starts.values())):
                # Started only to be read.
                cid = subprocess.run(["docker", "run", "-d", "--rm", "--network", "none", *(base[1:] or ("--entrypoint", "sleep", base[0], "1800"))], capture_output=True, text=True, check=True, timeout=300).stdout.strip()
                plain[base] = m = Machine("base", ["docker", "exec", "-i", cid], noise)
                if base[1:]:
                    # Until everything it starts by itself is there.
                    ready = ("if test -d /run/systemd/system; then systemctl is-system-running --wait >/dev/null 2>&1; fi; if command -v dockerd >/dev/null; then n=0; "
                             "until docker info >/dev/null 2>&1 || [ $n = 60 ]; do n=$((n+1)); sleep 1; done; fi")
                    m.run("sh", "-c", "sleep 2; " + ready, limit=300)
                m.first = m.read()
            self.readable(self.state)
            disks = {m["Name"] for c in made.values() for m in c["Mounts"] if m["Type"] == "volume" and re.fullmatch("[0-9a-f]{64}", m.get("Name", ""))}
            origins = {i["Id"]: "@machine" for i in images.values()}
            for base, i in floor.items():
                layers = i["RootFS"]["Layers"]
                if any(bases[name] == base and images[name]["RootFS"]["Layers"][:len(layers)] == layers for name in ids):
                    origins.setdefault(i["Id"], "@base")
            servers = {line.strip() for p in ("/etc/resolv.conf", "/run/systemd/resolve/resolv.conf") if os.path.exists(p) for line in Path(p).read_text("utf8").splitlines()}
            for name, state in self.state.items():
                start = self.origin if name == "pc3" else plain[starts[name]].first
                if start is None:
                    continue
                owned, mounts = self.packaged(name, start, state, self.origin_lists if name == "pc3" else plain[starts[name]].lists), set()
                if name != "pc3":
                    c = made[name]
                    mounts = {m["Destination"] for m in c["Mounts"]}
                    for m in sorted(c["Mounts"], key=mount_name):
                        self.judge("mount", name, mount_name(m), ("made",))
                    for what in sorted(set(settings(c, images[name] if name in self.cooked else floor[bases[name]]))):
                        self.judge("setting", name, what, ("made",))
                copies = []
                for kind, what, change in compare(start, state):
                    if (kind, what) in (("unit", "container engine"), ("network", "firewall rules")) and name != "pc3" or kind == "sysctl" and name != "pc3":
                        continue   # a plain image is not a running machine
                    if kind == "network" and name != "pc3" and what in ("host", "none") and change == ("changed",):
                        continue   # every engine makes these two itself, with its own number
                    if kind == "image" and "@" in what:
                        tag, _, number = what.rpartition("@")
                        what = tag + origins.get(number, "@" + number)
                    if kind == "volume" and what in disks:
                        continue   # the engine named it for a disk which is judged at its machine
                    if kind == "file" and (what in mounts and state["files"].get(what, "?")[0] == "d" or any(inside(what, p) for p in PROTECTED) and what not in PROTECTED):
                        continue   # the mount is judged above, a field path below
                    if kind == "file" and owned(what, change):
                        continue   # the package itself needs an entry
                    if kind == "file" and name != "pc3" and what in ("/.dockerenv", "/etc/mtab", "/etc/hostname", "/etc/resolv.conf") and set(change) <= {"written", "touched", "inode", "links", "size"}:
                        entry = state["files"][what]
                        text = self.machines[name].run("cat", what).decode("utf8", "replace") if entry[0] == "f" else ""
                        if engine_wrote(what, entry, text, made[name]["Config"]["Hostname"], servers):
                            continue
                    if kind == "file" and name != "pc3" and what == "/etc/hosts":
                        nets = made[name]["NetworkSettings"]["Networks"].values()
                        text = self.machines[name].run("cat", "/etc/hosts").decode("utf8", "replace")
                        if plain_hosts(text, made[name]["Config"]["Hostname"], ids[name][:12], {n.get("IPAddress") for n in nets} | {n.get("GlobalIPv6Address") for n in nets} - {""}):
                            continue
                    # What both starts wrote anew has its own time. Then only its content can tell.
                    if kind == "file" and name != "pc3" and change != ("made",) and set(change) <= {"touched", "inode", "links", *(["written"] if name in self.cooked else [])}:
                        if state["files"][what][0] == "f":
                            copies.append((what, change))
                        continue   # a file is judged by its content below. a folder's or a link's own fields are all equal
                    if not self.judge(kind, name, what, change, state["rest"], state["files"]) and kind == "process":
                        self.strays.setdefault(name, set()).update((what, one) for one in state["rest"][kind, what])
                # The engine copies a file of a lower layer when it is touched. Only the same content is a copy.
                a, b = self.contents(plain[starts[name]] if copies else None, copies), self.contents(self.machines[name], copies)
                for what, change in copies:
                    if a.get(what) is None or a[what] != b.get(what):
                        self.judge("file", name, what, ("content",), state["rest"])
                for path in PROTECTED:
                    for p in state["files"]:
                        if inside(p, path) and (p != path or state["files"][p][0] != "d"):
                            self.violation("file", name, p, ("made",))
            # The large folders too, so that what the trial did there is judged here and not taken for later work.
            large, packages = slow_only(host.files(True)), host.lists()
            owned = self.packaged("pc3", dict(files=self.slow, rest=(self.origin or self.state["pc3"])["rest"]), dict(files=large, rest=self.state["pc3"]["rest"]), self.origin_lists)
            for what, change in differ(self.slow, large):
                if not owned(what, change):
                    self.judge("file", "pc3", what, change, self.state["pc3"]["rest"], large)
            self.slow, self.lists0, self.sealed = large, packages, self.state["pc3"]["rest"]
            self.chosen = choices(self.state["pc3"]["files"])
            # The guard's own readers and images go before the last reading. Anything else that changed meanwhile is judged.
            for m in plain.values():
                subprocess.run(["docker", "rm", "-f", "-v", m.prefix[-1]], capture_output=True, check=True, timeout=60)
            plain.clear()
            for base in pulled:
                subprocess.run(["docker", "image", "rm", base], capture_output=True, check=True, timeout=120)
            self.settle()
            self.stage_name = "sealed"     # what is allowed for building the machines ends here
        finally:
            for m in plain.values():
                subprocess.run(["docker", "rm", "-f", "-v", m.prefix[-1]], capture_output=True, timeout=60)
            self.local.quiet = False
        self.say("GUARD_SEALED machines=" + str(len(self.machines)), "disks=" + str(len(disks)), "reading=" + str(round(took, 1)), "violations=" + str(len(self.found)))

    @staticmethod
    def contents(machine, rows):
        if not rows:
            return {}
        raw = machine.run("xargs", "-0", "-r", "sha256sum", "-z", "--", data="\0".join(p for p, _ in rows).encode(), ok=(0, 123))
        return {row[66:]: row[:64] for row in raw.decode("utf8", "backslashreplace").split("\0")[:-1]}

    def packaged(self, name, before, after, lists):
        """Files of the packages that came, changed or went between two readings. A file of any other package has no excuse.

        Returns a test for one change. The package itself always needs an entry."""
        mine, theirs = before["rest"], after["rest"]
        changed = sorted(k[1] for k, v in theirs.items() if k[0] == "package" and mine.get(k) != v)
        left = sorted(k[1] for k, v in mine.items() if k[0] == "package" and theirs.get(k) != v)
        owned, gone = set(), set()
        quiet, self.local.quiet = getattr(self.local, "quiet", False), True
        try:
            m = self.machines[name]
            if changed:
                raw = m.run("sh", "-c", 'cd /var/lib/dpkg/info; for p; do cat "$p.list" 2>/dev/null || cat "${p%:*}.list"; done', "sh", *changed).decode("utf8", "backslashreplace")
                other = m.run("dpkg", "--verify", *changed, ok=(0, 1), limit=600).decode("utf8", "backslashreplace")
                # Changed after it was installed: no longer the package's work.
                owned = set(raw.splitlines()) - {re.sub(r"^\S+\s+(?:c\s+)?", "", line) for line in other.splitlines() if line[2:3] == "5"}
            if left:
                table = lists()
                for p in left:
                    gone |= set(table.get(p) or table.get(p.rsplit(":", 1)[0]) or [])
        finally:
            self.local.quiet = quiet
        for rows in (owned, gone):
            rows |= {"/usr" + p for p in rows if p.startswith(("/lib", "/bin/", "/sbin/"))}
        return excuses(before["files"], after["files"], owned, gone)

    # -- blocks
    def environment(self):
        """Blocks run in other processes, so this process's own settings are always the trial's work. So is the clock."""
        now = names_now()
        for name in sorted(set(now) | set(self.env0)):
            if now.get(name) != self.env0.get(name):
                self.judge("env", "pc3", name, ("made" if name not in self.env0 else "removed" if name not in now else "changed",))
        self.env0 = now
        moved = clock()
        if abs(moved - self.clock) > 5:
            self.judge("clock", "pc3", "clock", ("moved",))
        self.clock = moved

    def known_value(self, pc, label, value, blank="", more=()):
        """Where a value came from: the block's own choices, an earlier screen, or a path on the machine. Never a guess."""
        if not value or value.startswith("<") or blank and re.search(r"(?<![\w-])" + re.escape(value) + r"(?![\w-])", blank):
            return True
        if value in self.state[pc]["files"]:
            self.sources[label] = pc + " file list"
            return True
        # One or two characters stand on every screen and prove nothing.
        for where, text in [*more, *reversed(self.seen)] if len(value) > 2 or more else ():
            if shown(value, text):
                self.sources[label] = where
                return True
        if self.judge("value", pc, label, ("made",)):
            self.sources[label] = "allowed"
        return False

    def values(self, pc, found):
        for label, filled in found:
            for (name, blank), value in filled:
                value = value[1:-1] if value[:1] == "'" else value
                self.known_value(pc, label + ":" + name, value, blank)
                if value:
                    self.seen.append(("blank " + label + ":" + name, value))

    def steps(self, token, steps):
        """The same answers, each looked up in what the screen or an earlier one showed."""
        out = []
        for number, (marker, value) in enumerate(steps, 1):
            need(marker, "empty prompt")
            def answer(match, marker=marker, value=value, number=number):
                if callable(value):
                    with self.answering(token):
                        value = value(match if isinstance(marker, re.Pattern) else marker)
                if isinstance(value, str) and value:
                    with self.lock:
                        self.known_value(token.machine, token.label + ":answer" + str(number), value, more=[("its own screen", match.string)])
                return value
            out.append((marker if isinstance(marker, re.Pattern) else re.compile(re.escape(marker)), answer))
        return out

    @contextmanager
    def window(self, pc, script, stdin=None):
        """Yields the window, with a list for what the block showed. Unknown text is not a block and gets no window."""
        machine = pc.split("-")[0]
        found = self.blocks.read(script) if self.state else None
        if self.state:
            self.pause()
        if not found:
            # While a block works on the same machine, what this text does would be taken for the block's work. So it is read on its own.
            busy = any(machine in w.machines and not w.paused for w in self.active)
            before = self.alone(machine) if busy else None
            yield None, []
            if before:
                for kind, what, change in compare(before, self.alone(machine)):
                    self.judge(kind, machine, what, change, before["rest"])
            return
        labels = [label for label, _ in found]
        rows = [r for r in self.doc["reaches"] if r["block"] in labels]
        token = Window(machine, places(rows, found), labels[-1])
        with self.lock:
            self.settle()
            self.held()
            self.active.append(token)
            self.reached |= {r["block"] for r in rows}
            self.windows += 1
            self.labels |= set(labels)
            self.last = labels[-1]
            self.values(machine, found)
            if stdin:
                for n, line in enumerate(stdin.splitlines(), 1):
                    self.known_value(machine, token.label + ":input" + str(n), line)
            paths = self.near(script) if machine == "pc3" else set()
            first = self.around(paths)
            for what, change in differ({k: v for k, v in self.slow.items() if any(inside(k, p) for p in paths)}, first):
                self.judge("file", "pc3", what, change, self.state["pc3"]["rest"])
            if not (self.watcher and self.watcher.is_alive()):
                self.watcher = threading.Thread(target=self.watch, daemon=True)
                self.watcher.start()
        screen = []
        self.local.start = 1
        try:
            yield token, screen
        finally:
            self.local.start = 0
            with self.lock:
                self.seen += [("screen " + token.label + " #" + str(self.windows), s) for s in screen if isinstance(s, str)]
                self.settle()
                # Only these exact states are the block's work. Whatever comes later in the same folder is not.
                self.slow = {k: v for k, v in self.slow.items() if not any(inside(k, p) for p in paths)} | self.around(paths)
                self.active.remove(token)
                watcher = None if self.active else self.watcher
            if watcher and watcher is not threading.current_thread():
                watcher.join(60)     # what comes after the block is not seen as something held during it

    def alone(self, name):
        quiet, self.local.quiet = getattr(self.local, "quiet", False), True
        try:
            return self.machines[name].read()
        finally:
            self.local.quiet = quiet

    def attach(self, ctx):
        """Right after job_channels.attach and before anything wraps these again."""
        source = Path(ctx["spawn"].__wrapped__.__code__.co_filename if hasattr(ctx["spawn"], "__wrapped__") else ctx["spawn"].__code__.co_filename)
        if sha(source.read_bytes().replace(b"\r\n", b"\n")) != self.doc["channels"]:
            self.violation("action", "pc3", "channels are not the reviewed ones", ("changed",))
        def wrap_channel(pc, call):
            def run(script, stdin):
                with self.window(pc, script, stdin) as (_, screen):
                    rc, text = call(script, stdin)
                    screen.append(text)
                    return rc, text
            return run
        ctx["channels"] = {pc: wrap_channel(pc, f) for pc, f in ctx["channels"].items()}
        ctx["run"] = ctx["channels"]["pc3"]
        inner, spawn = ctx["prompt"], ctx["spawn"]
        def prompt(pc, script, steps=()):
            with self.window(pc, script) as (token, screen):
                rc, text = inner(pc, script, self.steps(token, steps) if token else steps)
                screen.append(text)
                return rc, text
        @contextmanager
        def terminal(pc, script):
            with self.window(pc, script) as (token, screen), spawn(pc, script) as child:
                if token:
                    send, sent = child.sendline, []
                    def sendline(text=""):
                        sent.append(text)
                        if text:
                            with self.lock:
                                self.known_value(token.machine, token.label + ":answer" + str(len(sent)), text, more=[("its own screen", str(child.before or "") + str(child.after or ""))])
                        return send(text)
                    child.sendline = sendline
                yield child
        ctx.update(prompt=prompt, paste=prompt, spawn=terminal,
                   user_prompt=lambda pc, script, steps=(): prompt(pc + "-user", script, steps), guard=self)
        return ctx

    def stage(self, name):
        with self.lock:
            if self.state and not self.active:
                self.settle()
            self.stage_name = name

    def finish(self, complete=True):
        """The only place that can say PASS. A run that stopped early never reaches it with complete=True."""
        need(not self.active, "a block is still running")
        if self.state:
            self.stage("finish")
            self.held()
            self.local.quiet = True
            try:
                last = slow_only(self.machines["pc3"].files(True))
            finally:
                self.local.quiet = False
            # Packages that came with the trial itself were judged at the seal.
            owned = self.packaged("pc3", dict(files=self.chosen | self.slow, rest=self.sealed),
                                  dict(files=choices(self.state["pc3"]["files"]) | last, rest=self.state["pc3"]["rest"]), self.origin_lists)
            # Large system folders are read at the two ends and around the blocks that name them.
            for what, change in differ(self.slow, last):
                if not owned(what, change):
                    self.judge("file", "pc3", what, change, self.state["pc3"]["rest"])
        else:
            self.violation("file", "pc3", "seal", ("removed",))
        if complete:
            for row in self.doc["allow"]:
                if row["id"] not in self.used and row.get("hosted"):
                    self.say("GUARD_NOT_NEEDED", row["id"])
                elif row["id"] not in self.used:
                    self.violation(row["kind"], row["machine"], "unused entry " + row["id"], ("removed",))
            for row in self.doc["recipes"]:
                if row["machine"] not in self.cooked:
                    self.violation("setting", row["machine"], "unused recipe", ("removed",))
            for row in self.doc["reaches"]:
                if row["block"] not in self.reached:
                    self.violation("action", "pc3", "unused reach " + row["block"], ("removed",))
            for row in self.doc["joined"]:
                if tuple(row["blocks"]) not in self.blocks.pairs:
                    self.violation("action", "pc3", "unused pair " + "+".join(row["blocks"]), ("removed",))
            if not self.windows:
                self.violation("action", "pc3", "no official block ran", ("removed",))
        self.done = True
        for label, where in sorted(self.sources.items()):
            self.say("GUARD_SOURCE", label, "from", where)
        self.say("GUARD_TIME readings=" + str(len(self.took)), "total=" + str(round(sum(self.took), 1)), "longest=" + str(round(max(self.took, default=0), 1)))
        good = complete and not self.found
        self.say("GUARD_" + ("PASS" if good else "FAIL"), "blocks=" + str(len(self.labels)), "windows=" + str(self.windows), "changes=" + str(self.changes),
                 "allowed=" + str(len(self.used)), "violations=" + str(len(self.found)), "allow=" + self.allow_pin, "official=" + self.known_pin, "complete=" + str(int(complete)))
        return good


def excuses(before, after, owned, gone):
    """Whether one change is a package's own: its files, the compiled copies of them, and the chosen-program links to them."""
    links = [(p, files[p][9]) for files, other in ((after, before), (before, after)) for p in files if files[p][0] == "l" and other.get(p) != files[p]]
    for rows, side, other in ((owned, after, before), (gone, before, after)):
        for _ in range(3):
            for path, target in links:
                target = posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
                if path in side and target in rows and (path.startswith("/etc/alternatives/") or target.startswith("/etc/alternatives/")):
                    rows.add(path)
    compiled = re.compile(r"(.*)/__pycache__(?:/([^/]+)\.cpython-\d+(?:\.opt-\d)?\.pyc)?")
    def test(path, change):
        rows = gone if change == ("removed",) else owned
        m = compiled.fullmatch(path)
        return path in rows or bool(m) and (m[1] + "/" + m[2] + ".py" in rows if m[2] else m[1] in rows)
    return test


def recipe(image, base):
    """The commands which made `image` from `base`, oldest first. None when it was not made from it."""
    def steps(name):
        raw = subprocess.run(["docker", "history", "--no-trunc", "--format", "{{json .CreatedBy}}", name], capture_output=True, text=True, check=True, timeout=60).stdout
        return [json.loads(line) for line in raw.splitlines()][::-1]
    a, b = steps(image), steps(base)
    return a[len(b):] if a[:len(b)] == b else None


def choices(files):
    """The chosen-program links. A link in a large folder reaches its package through one of them."""
    return {k: v for k, v in files.items() if k.startswith("/etc/alternatives/")}


def slow_only(files):
    return {k: v for k, v in files.items() if any(inside(k, p) for p in SLOW) and not any(inside(k, p) for p in FAST)}


def hosted():
    need(os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted", "only on a hosted throwaway machine, never on a real PC")


def origin(path, allow):
    hosted()
    doc = check_allow(json.loads(Path(allow).read_bytes()))
    # The hosted image's own timers (package updates, disk checks) would change files hours later.
    # So would the log collection of the cloud's own agent, which starts a program at a time of its choosing.
    units = lambda *what: [line.split()[0] for line in subprocess.run(["systemctl", "list-units", "--no-legend", "--plain", *what], capture_output=True, text=True, check=True, timeout=60).stdout.splitlines()]
    timers = units("--type=timer") + units("walinuxagent.service", "collect-logs.scope")
    subprocess.run(["systemctl", "stop", *timers], check=True, timeout=120)
    host = Machine("pc3", [], [r["path"] for r in doc["noise"]])
    with ThreadPoolExecutor(1) as pool:
        large = pool.submit(host.files, True)   # from the very start, not only when the trial begins
        state = host.read()
        slow = slow_only(large.result())
    rest = {"\0".join(k): v for k, v in state["rest"].items()} | {"process\0" + k: sorted(v) for k, v in processes({}, {"pc3": host.boxes})["pc3"].items()}
    raw = json.dumps(dict(files=state["files"], rest=rest, slow=slow, env=names_now(), clock=clock(), lists=host.lists())).encode()
    Path(path).write_bytes(raw)
    print("GUARD_ORIGIN", len(state["files"]), len(slow), "sha256=" + sha(raw), "stopped", *timers)


if __name__ == "__main__":
    if sys.argv[1:2] == ["origin"]:
        origin(*sys.argv[2:])
    elif sys.argv[1:2] == ["official"]:
        Path(sys.argv[2]).write_text(json.dumps(official(sys.argv[3:]), indent=0, sort_keys=True) + "\n", "utf8", newline="\n")
    else:
        raise SystemExit("origin FILE ALLOW | official OUT DOCUMENT...")
