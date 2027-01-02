( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 창에서 NB-T0부터 붙입니다' >&2; exit 2; }
ADDR='<예전 저장소가 있는 PC의 사내망 주소>'
PORT='<NB-253a가 보여 준 사내망 포트>'
DB='<옛 DB의 전체 번호 64자>'
DB_NAME='<옛 DB 이름>'
DB_USER='<옛 DB 관리자 이름>'
[[ $ADDR =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ && $PORT =~ ^[1-9][0-9]{1,4}$ && $DB =~ ^[0-9a-f]{64}$ && $DB_NAME =~ ^[A-Za-z_][A-Za-z0-9_]*$ && $DB_USER =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || { echo '중단: 값의 형식을 고치세요' >&2; exit 2; }
/opt/saintvision/venv/bin/python -IB - "$ADDR" "$PORT" "$DB" "$DB_NAME" "$DB_USER" <<'PY'
import glob, ipaddress, json, os, re, socket, stat, subprocess, sys, time
addr, port, db, db_name, db_user = sys.argv[1:]
plain = re.compile(rb"([A-Za-z0-9_.-]+):" + port.encode() + rb"(?:[^0-9]|$)")
named = re.compile(rb"(?is)object[_-]?store.{0,300}?endpoint(?:\\*[\"']?\s*[:=]\s*\\*[\"']?(?:https?://)?|[\0 \t]+https?://)([a-z0-9_.-]+)")
local, seen, found = {"localhost", "0.0.0.0", "null", "none"}, {}, {}
SETTINGS = ["archive_command", "archive_library", "primary_conninfo", "restore_command"]


def out(*args):
    return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=60).stdout


def scope(box, boxes):
    """The names as this one container sees them: its own, those on its own networks, its own ExtraHosts."""
    near, extra, config = {box["Config"]["Hostname"].lower()}, {}, box["HostConfig"]
    for net in set(box["NetworkSettings"]["Networks"]) - {"bridge", "host", "none"}:
        for other in boxes:
            peer = other["NetworkSettings"]["Networks"].get(net)
            if peer is not None:
                near |= {n.lower() for n in [other["Name"].lstrip("/"), *(peer.get("Aliases") or []), *(peer.get("DNSNames") or [])]}
    for line in config.get("ExtraHosts") or []:
        host, _, ip = line.partition(":")
        extra.setdefault(host.lower(), set()).add(ip)
    own = config.get("Dns") or config.get("DnsSearch") or config["NetworkMode"].startswith("container:")
    return near, extra, bool(own) or any(m["Destination"] in ("/etc/hosts", "/etc/resolv.conf") for m in box["Mounts"])


def where(host, box=None):
    host = host.lower().strip(".")
    if (box, host) in seen:
        return seen[box, host]
    near, extra, own = scopes[box] if box else (set(), {}, False)
    if re.fullmatch(r"[0-9]+(\.[0-9]+){3}", host) or host in local:
        got = "yes" if host == addr else "no"
    elif host in extra:
        got = "yes" if addr in extra[host] else "no" if all(re.fullmatch(r"[0-9]+(\.[0-9]+){3}", ip) for ip in extra[host]) else "unknown"
    elif host in near and not own:
        got = "no"
    else:
        try:
            got = "yes" if addr in {a[4][0] for a in socket.getaddrinfo(host, None, socket.AF_INET)} else "no"
        except (OSError, UnicodeError):
            got = "unknown"
        if box and got == "no" and (own or host in pc_only):  # the container may see another address than this PC
            got = "unknown"
    return seen.setdefault((box, host), got)


def unsure(label):
    found.setdefault("unknown", set()).add(label)


def look(label, data, box=None):
    for host in {m.decode() for rule in (plain, named) for m in rule.findall(data)}:
        if where(host, box) != "no":
            found.setdefault(where(host, box), set()).add(label)


def folder(label, top, box=None):
    for _ in range(3):
        try:
            return walk(label, top, box)
        except FileNotFoundError:  # a file that went away while reading: read all of it again
            continue
    unsure(label + " (없어진 폴더나 파일이 있음)")


def walk(label, top, box, trail=()):
    count, top = 0, os.path.realpath(top, strict=True)
    if box == db and top == cluster:
        return
    for base, folders, names in os.walk(top, onerror=fail) if stat.S_ISDIR(os.stat(top).st_mode) else [(os.path.dirname(top), [], [os.path.basename(top)])]:
        if box == db:  # the files of the database itself, wherever they are kept
            folders[:] = [f for f in folders if os.path.join(base, f) != cluster]
        for name in names + [f for f in folders if os.path.islink(os.path.join(base, f))]:
            path = os.path.join(base, name)
            info = os.lstat(path)
            if stat.S_ISLNK(info.st_mode):
                try:
                    path = os.path.realpath(path, strict=True)
                    info = os.stat(path)
                except FileNotFoundError:
                    if box:
                        unsure(label + " (읽지 못한 링크가 있음)")
                    continue  # on the PC itself: nothing there that it could start
                except OSError:  # a loop, a refusal, a failing disk: not the same as nothing there
                    unsure(label + " (읽지 못한 링크가 있음)")
                    continue
                inside = path.startswith(top + "/")
                if box and not inside:  # the container sees another file there
                    unsure(label + " (읽지 못한 링크가 있음)")
                    continue
                if stat.S_ISDIR(info.st_mode) and not inside and path not in (top, *trail):
                    walk(label, path, box, (top, *trail))
            if not stat.S_ISREG(info.st_mode) or info.st_size > 1 << 20:
                continue
            with open(path, "rb") as f:
                look(label, f.read(), box)
            count += 1
            if count > 20000:
                return unsure(label + " (파일이 너무 많음)")


def fail(error):
    raise error


def over(pid):
    """Ended, or the kernel's own: only these have no environment to read."""
    for _ in range(10):
        try:
            with open(f"/proc/{pid}/stat") as f:
                now = f.read().rpartition(")")[2].split()
        except (FileNotFoundError, ProcessLookupError):
            return True
        if now[0] in "ZX" or int(now[6]) & 0x200000:  # PF_KTHREAD
            return True
        time.sleep(0.1)  # it may be ending just now
    return False


try:
    ipaddress.IPv4Address(addr), range(1, 65536).index(int(port))
except ValueError:
    print("중단: 주소나 포트를 고치세요", file=sys.stderr)
    sys.exit(2)
try:
    ids = out("docker", "ps", "-q", "--no-trunc").decode().split()
    assert db in ids
    boxes = json.loads(out("docker", "inspect", "--type", "container", *ids))
    assert sorted(b["Id"] for b in boxes) == sorted(ids)
    title = {b["Id"]: b["Name"].lstrip("/") for b in boxes}
    scopes = {b["Id"]: scope(b, boxes) for b in boxes}
    pc_only = {n.lower() for line in open("/etc/hosts") for n in line.split("#")[0].split()[1:]}
    # The old database may use another folder, port and socket. Its first process wrote down which.
    mark = out("docker", "exec", "-u", "postgres", db, "cat", "/proc/1/cwd/postmaster.pid").decode().strip()
    row = mark.split("\n")
    assert len(row) == 8 and row[0] == "1" and re.fullmatch("[1-9][0-9]{1,4}", row[3]) and re.fullmatch("/[A-Za-z0-9._/-]+", row[4]) and row[7] == "ready"
    near = max((m for b in boxes if b["Id"] == db for m in b["Mounts"] if (row[1] + "/").startswith(m["Destination"].rstrip("/") + "/")), key=lambda m: len(m["Destination"]))
    cluster = os.path.realpath(near["Source"] + row[1][len(near["Destination"].rstrip("/")):], strict=True)
    with open(cluster + "/postmaster.pid") as f:
        assert f.read().strip() == mark
    for b in boxes:
        c, name = b["Config"], title[b["Id"]]
        look(name, "\0".join([b["Path"], *b["Args"], *(c["Env"] or [])]).encode(), b["Id"])
        for m in b["Mounts"]:
            top = m.get("Source") or ""
            if not top and m["Type"] != "tmpfs":
                unsure(name + " (원본을 모르는 연결)")
            elif top and not m["Destination"].startswith("/var/lib/postgresql") and not re.match(r"/(proc|sys|dev|run|var/run)(/|$)", top):
                folder(name, top, b["Id"])
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            group = open(f"/proc/{pid}/cgroup").read()
            data = b"\0".join(open(f"/proc/{pid}/{n}", "rb").read() for n in ("environ", "cmdline"))
            comm = open(f"/proc/{pid}/comm").read().strip()
        except (FileNotFoundError, ProcessLookupError):
            if not over(pid):
                raise
            continue
        box = re.search(r"[0-9a-f]{64}", group)
        if box and box[0] not in title:
            unsure("목록에 없는 컨테이너")
        else:
            look(title[box[0]] if box else "컨테이너 밖의 프로그램 " + comm, data, box and box[0])
    for path in ["/etc/crontab", *glob.glob("/etc/cron.*"), "/var/spool/cron", "/etc/systemd/system"]:
        try:
            os.lstat(path)
        except FileNotFoundError:
            continue
        folder("예약 작업이나 서비스 " + path, path)
    ask = "SELECT json_agg(json_build_array(name, setting) ORDER BY name) FROM pg_settings WHERE name IN ('%s')" % "','".join(SETTINGS)
    sql = ["docker", "exec", "-e", "PGOPTIONS=-c default_transaction_read_only=on", db, "psql", "-h", row[4], "-p", row[3], "-U", db_user, "-d", db_name, "-X", "-v", "ON_ERROR_STOP=1", "-Atc"]
    assert out(*sql, "SELECT pg_read_file('postmaster.pid')").decode().strip() == mark
    rows = json.loads(out(*sql, ask))
    assert [r[0] for r in rows] == SETTINGS and all(isinstance(r[1], str) for r in rows)
    look(title[db], "\n".join("=".join(r) for r in rows).encode(), db)
except Exception as error:
    print("중단: 설정을 모두 읽지 못했습니다:", type(error).__name__, file=sys.stderr)
    sys.exit(2)
for word, key in (("예", "yes"), ("모름", "unknown")):
    for label in sorted(found.get(key, ())):
        print(f"  {word}: {label}")
use = "unknown" if "unknown" in found else "yes" if found else "no"
print("STORE_USE", use)
sys.exit(3 if use == "unknown" else 0)
PY
)
