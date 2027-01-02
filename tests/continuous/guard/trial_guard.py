"""Puts violations in on purpose and requires the guard to name each of them, and nothing else."""
from pathlib import Path
import ctypes, faulthandler, io, json, os, re, signal, socket, subprocess, sys, threading, time
here = Path(__file__).resolve().parent
sys.path[:0] = [str(here.parent), str(here.parents[2] / "linkage/tests/continuous")]
import footprint as fp
import job_channels
job_channels.hosted = lambda: fp.need(os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and os.geteuid() == 0, "hosted runner only")

# Where it stands, when a mode takes far longer than it should. It starts no program, which the guard would see.
faulthandler.dump_traceback_later(240, repeat=True)
mode = sys.argv[1]
WORK = Path(os.environ["RUNNER_TEMP"])
DOC = here / "trial-blocks.md"
T0, MAKE, ASK, DATA, LARGE, LOOK, FAR = fp.blocks_in(DOC.read_text("utf8"))

def sh(*args, data=None):
    return subprocess.run(args, input=data, check=True, capture_output=True, text=True, timeout=300).stdout.strip()

def cleaner():
    for name in ("pc1", "pc2", "pc4", "pc5", "trial-postgres"):
        subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True)

cleaner()
sh("docker", "build", "-q", "-t", "trial-plain", "-", data="FROM ubuntu:24.04\nRUN apt-get update -qq && apt-get install -yqq --no-install-recommends python3-minimal docker.io >/dev/null\n")
sh("docker", "build", "-q", "-t", "trial-more", "-", data="FROM trial-plain\nRUN useradd -m -s /bin/bash helper && apt-get install -yqq --no-install-recommends tree >/dev/null && mkdir /srv/extra\n"
   "RUN t=$(stat -c %y /etc/shells); printf X | dd of=/etc/shells conv=notrunc status=none; touch -d \"$t\" /etc/shells; printf X | dd of=/etc/profile conv=notrunc status=none\n")
guard = fp.Guard(fp.official([DOC]), WORK / "allow.json", here=here)
ids = {}
guard.begin(WORK / ("origin.json" if mode != "closed" else "none.json"))
for pc in ("pc1", "pc2", "pc4", "pc5"):
    image = "trial-more" if pc == "pc1" and mode == "closed" else "trial-plain"
    init = ["dockerd", "--storage-driver=vfs", "--iptables=false", "--ip6tables=false", "--bridge=none"] if pc == "pc2" else ["sleep", "7200"]
    ids[pc] = sh("docker", "run", "-d", "--name", pc, *(["--privileged", "-v", "trial-engine:/var/lib/docker"] if pc == "pc2" else []),
                 *(["-v", "trial-issuance:/etc/saintvision"] if pc == "pc5" else []), *(["-e", "HELP=1", "--add-host", "storage.sv.internal:192.0.2.9"] if pc == "pc4" and mode == "closed" else []), image, *init)
sh("docker", "run", "-d", "--name", "trial-postgres", "-v", "trial-pg:/var/lib/postgresql/data", "-e", "POSTGRES_HOST_AUTH_METHOD=trust", "postgres:16-alpine")
for name, test in (("trial-postgres", ["pg_isready", "-h", "127.0.0.1", "-U", "postgres"]), ("pc2", ["docker", "info"])):
    for _ in range(60):
        if subprocess.run(["docker", "exec", name, *test], capture_output=True).returncode == 0:
            break
        time.sleep(1)
    else:
        raise SystemExit("machine " + name)
if mode == "closed":
    sh("docker", "exec", ids["pc5"], "sh", "-c", "echo early >/etc/saintvision/early")
ctx = dict(users={}, middle={})
job_channels.attach(ctx, ids)
guard.attach(ctx)
guard.blocks.add("T0.1", T0)
for label, body in (("901", MAKE), ("902", ASK), ("903", DATA), ("904", LOOK), ("905", LARGE), ("906", FAR)):
    guard.blocks.add(label, body)
guard.seal(ids, {pc: "trial-plain" for pc in ids})
if ("db-role", "trial-postgres/unreadable") in guard.state["pc3"]["rest"]:
    print("TRIAL_DATABASE", subprocess.run(["docker", "exec", "-i", "trial-postgres", "sh", "-s"], input=fp.READ_DB, capture_output=True, text=True).stderr[-900:], flush=True)

def block(pc, body, steps=(), ok=0, **blanks):
    for name, value in blanks.items():
        body = re.sub(name + "='<[^'\n]+>'", lambda m: name + "=" + value, body)
    rc, text = ctx["prompt"](pc, T0 + "\n" + body, steps)
    fp.need(rc == ok, "block result " + str(rc))
    return text

def inside(pc, script):
    return sh("docker", "exec", "-i", ids[pc], "bash", "-ec", script)

def expect(name, *wanted):
    """Exactly these, no more and no less."""
    block("pc2", LOOK)
    got = sorted(set((k, m, w, c) for k, m, w, c in guard.found[expect.seen:]))
    expect.seen = len(guard.found)
    if got != sorted(wanted):
        print("TRIAL_MISS", name, "got", got, "wanted", sorted(wanted), flush=True)
        expect.bad += 1
    else:
        print("TRIAL_CAUGHT" if wanted else "TRIAL_QUIET", name, flush=True)
expect.seen, expect.bad = len(guard.found), 0
if mode == "system":
    # What building the machines may do ends with the seal, not with the next stage.
    sh("iptables", "-I", "INPUT", "-p", "tcp", "--dport", "4", "-j", "ACCEPT")
guard.stage("trial")
if mode == "system":
    got = guard.found[expect.seen:]
    print("TRIAL_CAUGHT" if got == [("network", "pc3", "firewall rules", "changed")] else "TRIAL_MISS", "allowed only while the machines are built", got, flush=True)
    expect.bad += got != [("network", "pc3", "firewall rules", "changed")]
    expect.seen = len(guard.found)

if mode == "closed":
    found = set(guard.found)
    for want in (("file", "pc3", "origin", "removed"), ("file", "pc5", "/etc/saintvision/early", "made"), ("account", "pc1", "passwd:helper", "made"),
                 ("package", "pc1", "tree:amd64", "made"), ("file", "pc1", "/srv/extra", "made"), ("file", "pc1", "/etc/shells", "content"), ("file", "pc1", "/etc/profile", "written+inode"),
                 ("setting", "pc4", "env:HELP:" + fp.sha("HELP=1")[:12], "made"), ("setting", "pc4", "host:storage.sv.internal:192.0.2.9", "made"), ("file", "pc4", "/etc/hosts", "size+written+inode"),
                 ("action", "pc3", "channels are not the reviewed ones", "changed")):
        print("TRIAL_CAUGHT" if want in found else "TRIAL_MISS", want, flush=True)
        expect.bad += want not in found
    print("TRIAL_FOUND", sorted(f for f in found if f[1] in ("pc1", "pc4")), flush=True)
    expect.seen = len(guard.found)
    # A machine that cannot be read stops the run. It is never taken as "nothing changed".
    sh("docker", "stop", "-t", "0", ids["pc4"])
    try:
        block("pc2", LOOK)
        print("TRIAL_MISS unreadable machine", flush=True)
        expect.bad += 1
    except Exception as exc:
        print("TRIAL_CAUGHT unreadable machine", type(exc).__name__, flush=True)
    raise SystemExit(bool(expect.bad))

# The blocks themselves, on two machines and in the database, raise nothing.
block("pc2", MAKE, OUT="/srv/one")
block("pc3", MAKE, OUT="/srv/host-one")
block("pc2", ASK, [("이어서 하려면 GO 를 적으세요: ", "GO")], OUT="/srv/one")
block("pc3", DATA)
expect("official blocks", ("value", "pc2", "901:OUT", "made"), ("value", "pc3", "901:OUT", "made")) if mode not in ("clean", "late") else expect("official blocks")

if mode == "clean":
    inside("pc2", "echo key >/srv/trial-key")     # on the trial's list
    expect("an allowed change")
    Path("/opt/hca/logs").mkdir(parents=True, exist_ok=True)
    Path("/opt/hca/logs/trial-note").write_text("x")     # the hosted machine's own log folder
    raise SystemExit(0 if guard.finish() and not expect.bad else 1)

if mode == "late":
    # A database that stops answering is named, although nothing in it was seen to change.
    sh("docker", "exec", "trial-postgres", "sh", "-c", "mv /usr/local/bin/psql /usr/local/bin/psql.away")
    guard.stage("unreadable")
    got = ("db-role", "pc3", "trial-postgres/unreadable", "unreadable") in guard.found
    print("TRIAL_CAUGHT" if got else "TRIAL_MISS", "database does not answer", flush=True)
    expect.bad += not got
    sh("docker", "exec", "trial-postgres", "sh", "-c", "mv /usr/local/bin/psql.away /usr/local/bin/psql")
    # Large system folders are read only at the end.
    tool = Path("/usr/bin/tac").resolve()
    st = tool.stat()
    raw = tool.read_bytes()
    tool.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
    os.utime(tool, ns=(st.st_atime_ns, st.st_mtime_ns))
    Path("/usr/share/trial-note").write_text("x")
    Path("/opt/hca").mkdir(exist_ok=True)
    Path("/opt/hca/trial-note").write_text("x")     # beside the log folder, not in it
    Path("/var/lib/snapd").mkdir(exist_ok=True)
    Path("/var/lib/snapd/trial-note").write_text("x")
    before = len(guard.found)
    good = guard.finish()
    late = {(k, m, w) for k, m, w, _ in guard.found[before:]}
    for want in (("file", "pc3", str(tool)), ("file", "pc3", "/usr/share/trial-note"), ("file", "pc3", "/opt/hca/trial-note"), ("file", "pc3", "/var/lib/snapd/trial-note"), ("file", "pc2", "unused entry key")):
        print("TRIAL_CAUGHT" if want in late else "TRIAL_MISS", want, flush=True)
        expect.bad += want not in late
    raise SystemExit(bool(expect.bad or good))

def includes(name, machine, *wanted):
    """These are named, and nothing is blamed on another machine."""
    block("pc2", LOOK)
    got = guard.found[expect.seen:]
    expect.seen = len(guard.found)
    names = {(k, w) for k, _, w, _ in got}
    good = set(wanted) <= names and (machine is None or {m for _, m, _, _ in got} == {machine})
    print("TRIAL_CAUGHT" if good else "TRIAL_MISS", name, *([] if good else [got]), flush=True)
    expect.bad += not good

def files():
    inside("pc2", "echo help >/srv/one/help")
    expect("file made", ("file", "pc2", "/srv/one/help", "made"))
    inside("pc2", "chmod 644 /srv/one/made")
    expect("permission changed", ("file", "pc2", "/srv/one/made", "mode"))
    inside("pc2", "chown 1:1 /srv/one/made")
    expect("owner changed", ("file", "pc2", "/srv/one/made", "owner+group"))
    inside("pc2", "t=$(stat -c %y /srv/one/made); printf MADE | dd of=/srv/one/made conv=notrunc status=none; touch -d \"$t\" /srv/one/made")
    expect("same size and date, other content", ("file", "pc2", "/srv/one/made", "touched"))
    inside("pc2", "rm /srv/one/help")
    expect("file removed", ("file", "pc2", "/srv/one/help", "removed"))
    inside("pc2", "mv /srv/one/again /srv/one/moved")
    expect("file renamed", ("file", "pc2", "/srv/one/again", "removed"), ("file", "pc2", "/srv/one/moved", "made"))
    inside("pc4", "mkdir -p /root/.ssh; echo k >/root/.ssh/authorized_keys")
    expect("login key placed", ("file", "pc4", "/root/.ssh", "made"), ("file", "pc4", "/root/.ssh/authorized_keys", "made"))
    inside("pc5", "echo x >/etc/saintvision/given")
    expect("field folder filled", ("file", "pc5", "/etc/saintvision/given", "made"))
    Path("/root/given").write_text("x")
    expect("file on the host", ("file", "pc3", "/root/given", "made"))
    Path("/usr/local/bin/given").write_text("x")
    expect("command on the host", ("file", "pc3", "/usr/local/bin/given", "made"))

def machines():
    inside("pc1", "useradd helper")
    includes("account made", "pc1", ("account", "passwd:helper"), ("account", "group:helper"), ("file", "/etc/shadow"))
    inside("pc4", "apt-get update -qq && apt-get install -yqq --no-install-recommends tree >/dev/null")
    includes("package installed", "pc4", ("package", "tree:amd64"), ("file", "/usr/bin/tree"))
    sh("docker", "run", "-d", "--name", "trial-help", "--network", "none", "trial-plain", "sleep", "900")
    includes("container started", "pc3", ("container", "trial-help"))
    sh("docker", "stop", "-t", "0", "trial-help")
    expect("container stopped", ("container", "pc3", "trial-help", "stopped"))
    sh("docker", "start", "trial-help")
    expect("container started again", ("container", "pc3", "trial-help", "started"))
    sh("docker", "restart", "-t", "0", "trial-help")
    expect("container restarted", ("container", "pc3", "trial-help", "started"))
    sh("docker", "volume", "create", "trial-help")
    expect("volume made", *[("file", "pc3", "/var/lib/docker/volumes/trial-help" + p, "made") for p in ("", "/_data")], ("volume", "pc3", "trial-help", "made"))
    inside("pc2", "docker volume create inner-help >/dev/null")
    expect("volume in the inner engine", *[("file", "pc2", "/var/lib/docker/volumes/inner-help" + p, "made") for p in ("", "/_data")], ("volume", "pc2", "inner-help", "made"))
    sh("systemctl", "stop", "cron.service")
    includes("service stopped", "pc3", ("unit", "cron.service"))
    def sql(text):
        sh("docker", "exec", "trial-postgres", "psql", "-Xqw", "-U", "postgres", "-v", "ON_ERROR_STOP=1", "-c", text)
    sql("CREATE ROLE helper LOGIN")
    expect("database account", ("db-role", "pc3", "trial-postgres/helper", "made"))
    sql("ALTER ROLE helper PASSWORD 'x'")
    expect("database password", ("db-role", "pc3", "trial-postgres/helper", "changed"))
    sql("GRANT helper TO block_made")
    includes("database membership", "pc3")
    sql("GRANT SELECT ON kept TO helper")
    expect("database grant", ("db-grant", "pc3", "trial-postgres/postgres:public.kept", "changed"))
    sql("UPDATE kept SET n=2")
    expect("database row", ("db-rows", "pc3", "trial-postgres/postgres:public.kept", "changed"))

def blocks():
    os.environ["INV_HELP"] = "1"
    expect("environment value", ("env", "pc3", "INV_HELP", "made"))
    block("pc2", MAKE, OUT="/srv/two")
    expect("a filled blank nobody showed", ("value", "pc2", "901:OUT", "made"))

    # Text around or inside a block takes the block's protection away from everything it does.
    for name, script in (("help before the block", "export HELP=1\n" + T0 + "\n" + LOOK), ("help after the block", T0 + "\n" + LOOK + "touch /srv/after\n"),
                         ("one changed character", T0 + "\n" + MAKE.replace("'<새 폴더의 절대 경로>'", "/srv/three").replace("0700", "0755")),
                         ("a command in a blank", T0 + "\n" + MAKE.replace("'<새 폴더의 절대 경로>'", "$(touch /srv/four; echo /srv/five)"))):
        windows = guard.windows
        ctx["prompt"]("pc2", script)
        print("TRIAL_CAUGHT" if guard.windows == windows else "TRIAL_MISS", name, "is not a block", flush=True)
        expect.bad += guard.windows != windows
    wanted = ["/srv/after", "/srv/three", "/srv/three/made", "/srv/four", "/srv/five", "/srv/five/made"]
    expect("what those four left", *[("file", "pc2", p, "made") for p in wanted])

    # Help given while a block waits for a person.
    def helped(_):
        inside("pc2", "echo x >/srv/one/quiet")
        return "GO"
    rc, _ = ctx["prompt"]("pc2", T0 + "\n" + ASK.replace("'<NB-901의 폴더>'", "/srv/two"), [(re.compile("GO 를 적으세요: "), helped)])
    fp.need(rc == 0, "asking block")
    expect("help while a block waits", ("action", "pc3", "trial_guard.py:sh<inside<blocks.helped<blocks:subprocess.Popen", "made"), ("file", "pc2", "/srv/one/quiet", "made"))

    # Another machine is changed through the trial's own channel while a block waits.
    def elsewhere(_):
        ctx["channels"]["pc4"]("touch /srv/meanwhile", "")
        return "GO"
    rc, _ = ctx["prompt"]("pc2", T0 + "\n" + ASK.replace("'<NB-901의 폴더>'", "/srv/two"), [(re.compile("GO 를 적으세요: "), elsewhere)])
    fp.need(rc == 0, "asking block")
    includes("another machine changed while a block waits", None, ("file", "/srv/meanwhile"), ("action", "trial_guard.py:blocks.elsewhere<blocks<module:subprocess.Popen"))
    inside("pc2", "nohup sh -c 'sleep 20; echo x >/srv/one/later; sleep 600' >/dev/null 2>&1 &")
    includes("a helper left running", "pc2", ("process", "sh"))
    inside("pc2", "for i in $(seq 60); do [ -e /srv/one/later ] && exit 0; sleep 1; done; exit 1")
    includes("what that helper wrote later", "pc2", ("file", "/srv/one/later"))
    child = subprocess.Popen(["sleep", "200"])
    includes("a helper left running on the host", "pc3", ("process", "sleep"))
    child.kill()
    child.wait()
    try:
        guard.blocks.add("906", LOOK.replace("/etc", "/srv"))
        raise SystemExit("unofficial block registered")
    except fp.Refused:
        print("TRIAL_CAUGHT unofficial block registered", flush=True)
    expect("a quiet step")

def volumes():
    """What lies in a volume or in a container, and programs that wait in one."""
    plain = ["docker", "run", "--rm", "--network", "none", "-v", "trial-pg:/v", "trial-plain", "sh", "-c"]
    sh(*plain, "echo '# help' >>/v/pg_hba.conf")
    expect("settings changed in a volume", ("file", "pc3", "/var/lib/docker/volumes/trial-pg/_data/pg_hba.conf", "size+written"))
    sh("docker", "exec", "trial-postgres", "sh", "-c", "echo x >/opt/help")
    expect("a file put into a container", ("container-file", "pc3", "trial-postgres:/opt/help", "made"))
    sh("docker", "exec", "trial-postgres", "sh", "-c", "echo y >/opt/help")
    expect("a file changed in a container", ("container-file", "pc3", "trial-postgres:/opt/help", "written"))
    inside("pc2", "docker volume create inner >/dev/null")
    expect("an inner volume", ("volume", "pc2", "inner", "made"), ("file", "pc2", "/var/lib/docker/volumes/inner", "made"), ("file", "pc2", "/var/lib/docker/volumes/inner/_data", "made"))
    inside("pc2", "echo x >/var/lib/docker/volumes/inner/_data/help")
    expect("a file in an inner volume", ("file", "pc2", "/var/lib/docker/volumes/inner/_data/help", "made"))
    sh("docker", "exec", "-d", "trial-postgres", "sh", "-c", "sleep 25; psql -U postgres -c 'INSERT INTO kept VALUES (7)'; sleep 900")
    includes("a program waiting in a container", "pc3", ("process", "trial-postgres:sh"), ("process", "trial-postgres:sleep"))
    sh("systemd-run", "--scope", "--unit=trial-scope", "sh", "-c", "(sleep 900 >/dev/null 2>&1 &)")
    includes("a program waiting in a scope", "pc3", ("process", "sleep"))
    sh("systemctl", "stop", "trial-scope.scope")
    time.sleep(20)
    includes("what the program in the container wrote", "pc3", ("db-rows", "trial-postgres/postgres:public.kept"))
    os.environ["INV_LAST"] = "1"     # after the last block
    guard.finish(complete=False)
    good = ("env", "pc3", "INV_LAST", "made") in guard.found
    print("TRIAL_CAUGHT" if good else "TRIAL_MISS", "environment value after the last block", flush=True)
    expect.bad += not good

def waiting():
    """What the trial does while a block waits for a person."""
    ask = T0 + "\n" + ASK.replace("'<NB-901의 폴더>'", "/srv/one")
    host = T0 + "\n" + ASK.replace("'<NB-901의 폴더>'", "/srv/host-one")
    mark = re.compile("GO 를 적으세요: ")
    def sql(text):
        sh("docker", "exec", "trial-postgres", "psql", "-Xqw", "-U", "postgres", "-v", "ON_ERROR_STOP=1", "-c", text)
    def go(pc, script, work):
        def answer(_):
            work()
            return "GO"
        rc, _ = ctx["prompt"](pc, script, [(mark, answer)])
        fp.need(rc == 0, "asking block")
    go("pc2", ask, lambda: None)
    expect("only thinking")
    go("pc3", host, lambda: sql("UPDATE kept SET n=5"))
    includes("a row changed from the same machine", "pc3", ("db-rows", "trial-postgres/postgres:public.kept"), ("action", "trial_guard.py:sh<waiting.sql<waiting.lambda<waiting.go.answer:subprocess.Popen"))
    address = sh("docker", "inspect", "-f", "{{.NetworkSettings.Networks.bridge.IPAddress}}", "trial-postgres")
    def talk():
        with socket.create_connection((address, 5432), timeout=10):
            pass
    go("pc2", ask, talk)
    includes("a connection made by Python", "pc3", ("action", "trial_guard.py:waiting.talk<waiting.go.answer<waiting.go<waiting:socket.connect"))
    def unseen():
        libc = ctypes.CDLL(None)
        where = (2).to_bytes(2, "little") + (5432).to_bytes(2, "big") + socket.inet_aton(address) + bytes(8)
        fd = libc.socket(2, 1, 0)
        fp.need(libc.connect(fd, where, 16) == 0, "connection")
        time.sleep(0.5)
        os.close(fd)
    go("pc2", ask, unseen)
    expect("a connection no Python code opened", ("action", "pc3", "held:socket", "made"))
    before = socket.create_connection((address, 5432), timeout=10)
    expect("a connection open since before the block", ("action", "pc3", "held:socket", "made"))
    before.close()
    # Another machine changes by itself while this block waits. Nothing goes through the trial's channels.
    inside("pc4", "nohup sh -c 'sleep 30; echo x >/srv/alone' >/dev/null 2>&1 &")
    includes("a program left on another machine", "pc4", ("process", "sh"))
    go("pc2", ask, lambda: time.sleep(35))
    includes("another machine changed on its own", "pc4", ("file", "/srv/alone"))
    rc, _ = ctx["prompt"]("pc2", ask.replace("/srv/one", "/srv/one"), [("GO 를 적으세요: ", "GO")])
    expect("an answer the screen names")
    rc, _ = ctx["prompt"]("pc2", ask, [("GO 를 적으세요: ", "NO")])
    expect("an answer nobody showed", ("value", "pc2", "902:answer1", "made"))

def reach():
    """On another machine only the named file is the block's. And nothing is a block's while a program the trial left there is alive."""
    mark = re.compile("이어서 하려면 GO 를 적으세요: ")
    def far(name, work=lambda: None):
        def answer(_):
            work()
            return "GO"
        block("pc3", FAR, [(mark, answer)], FAR="/srv/far", NAME=name)
    given = [("value", "pc3", "906:" + n, "made") for n in ("FAR", "NAME")]
    inside("pc4", "mkdir /srv/far")
    expect("the far folder", ("file", "pc4", "/srv/far", "made"))
    far("first")
    expect("only the named file is the block's", *given)
    later = "nohup sh -c 'sleep 30; echo x >%s' >/dev/null 2>&1 &"
    inside("pc4", later % "/srv/far/aside")
    includes("a program left on the other machine", "pc4", ("process", "sh"))
    far("second", lambda: time.sleep(40))
    expect("another file beside it", given[1],     # the folder was typed before, so it has a source now
           ("file", "pc4", "/srv/far/aside", "made"), ("file", "pc4", "/srv/far/second", "made+shared"))
    far("third")
    expect("the left program has ended", given[1])
    inside("pc2", later % "/srv/aside")
    includes("a program left on the block's own machine", "pc2", ("process", "sh"))
    block("pc2", ASK, [(mark, lambda _: (time.sleep(40), "GO")[1])], OUT="/srv/one")
    includes("its file is not the block's", "pc2", ("file", "/srv/aside"))
    block("pc2", MAKE, OUT="/srv/after")
    expect("the block's own machine is quiet again", ("value", "pc2", "901:OUT", "made"))
    sh("docker", "run", "-d", "--name", "trial-box", "--network", "none", "trial-plain", "sleep", "901")
    expect("the right name with another command", ("container", "pc3", "trial-box", "made"))
    sh("docker", "rm", "-f", "trial-box")
    expect("taken away", ("container", "pc3", "trial-box", "removed"))
    sh("docker", "run", "-d", "--name", "trial-box", "--network", "none", "trial-plain", "sleep", "900")
    expect("the container the entry describes")
    os.chmod("/srv/host-one/made", 0o666)
    expect("an allowed change to another right", ("file", "pc3", "/srv/host-one/made", "mode"))
    os.chmod("/srv/host-one/made", 0o640)
    expect("the right the entry names")

def system():
    """Settings of the machine that leave no file, access lists, and the parts of a database beside its rows."""
    sh("setfacl", "-d", "-m", "u:1:rwx", "/srv/host-one")
    expect("a folder's access list", ("file", "pc3", "/srv/host-one", "xattr"))
    pid = sh("docker", "inspect", "-f", "{{.State.Pid}}", ids["pc2"])
    sh("setfacl", "-d", "-m", "u:1:rwx", "/proc/" + pid + "/root/srv/one")
    expect("a folder's access list in a machine", ("file", "pc2", "/srv/one", "xattr"))
    Path("/dev/shm/help").write_text("x")
    expect("shared memory", ("file", "pc3", "/dev/shm/help", "made"))
    old = sh("sysctl", "-n", "vm.swappiness")
    sh("sysctl", "-qw", "vm.swappiness=" + str(int(old) - 1))
    includes("a kernel setting", None, ("sysctl", "vm/swappiness"))
    Path("/run/systemd/system/trial-help.service.d").mkdir(parents=True)
    Path("/run/systemd/system/trial-help.service.d/a.conf").write_text("[Unit]\n")
    includes("a unit setting that lasts until restart", "pc3", ("file", "/run/systemd/system/trial-help.service.d/a.conf"))
    sh("nft", "add", "table", "inet", "trialhelp")
    includes("a firewall rule", "pc3", ("network", "firewall rules"))
    sh("loginctl", "enable-linger", "nobody")
    includes("a lingering user", "pc3", ("file", "/var/lib/systemd/linger/nobody"))
    def sql(text):
        sh("docker", "exec", "trial-postgres", "psql", "-Xqw", "-U", "postgres", "-v", "ON_ERROR_STOP=1", "-c", text)
    table = "trial-postgres/postgres:public.kept"
    for name, text, *want in (("trigger off", "ALTER TABLE kept DISABLE TRIGGER watch", ("db-schema", table)), ("trigger dropped", "DROP TRIGGER watch ON kept", ("db-schema", table)),
                              ("policy changed", "ALTER POLICY own ON kept USING (true)", ("db-schema", table)), ("constraint dropped", "ALTER TABLE kept DROP CONSTRAINT kept_n_check", ("db-schema", table)),
                              ("column added", "ALTER TABLE kept ADD COLUMN more int", ("db-schema", table)), ("column right", "GRANT SELECT (n) ON kept TO block_made", ("db-grant", table)),
                              ("sequence moved", "SELECT nextval('steps')", ("db-rows", "trial-postgres/postgres:public.steps")), ("same row written", "UPDATE kept SET n=n", ("db-rows", table)),
                              ("table emptied", "TRUNCATE kept", ("db-rows", table)), ("server setting", "ALTER SYSTEM SET work_mem='5MB'", ("db-role", "trial-postgres/server:work_mem"))):
        sql(text)
        includes("database: " + name, "pc3", *want)
    sh("date", "-s", "+1 hour")
    includes("the clock", None, ("clock", "clock"))

def large():
    """Large system folders: what a block puts there, and what the trial adds beside it later."""
    block("pc3", LARGE)
    expect("a block writes into a large folder")
    Path("/usr/share/trial-block/after").write_text("x")
    sh("apt-get", "update", "-qq")
    sh("apt-get", "install", "-yqq", "--no-install-recommends", "hello")
    raw = Path("/usr/bin/hello").read_bytes()
    Path("/usr/bin/hello").write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
    for name, script in (("two originals in one paste", T0 + "\n" + LOOK + LOOK),):
        windows = guard.windows
        ctx["prompt"]("pc2", script)
        print("TRIAL_CAUGHT" if guard.windows == windows else "TRIAL_MISS", name, "is not one block", flush=True)
        expect.bad += guard.windows != windows
    guard.finish(complete=False)
    found = {(k, w) for k, _, w, _ in guard.found}
    for want in (("file", "/usr/share/trial-block/after"), ("package", "hello:amd64"), ("file", "/usr/bin/hello"), ("file", "/usr/lib/python3/dist-packages/trial-early")):
        print("TRIAL_CAUGHT" if want in found else "TRIAL_MISS", want, flush=True)
        expect.bad += want not in found
    extra = {w for k, w in found if k == "file" and w in ("/usr/share/trial-block", "/usr/share/trial-block/made", "/usr/share/man/man1/hello.1.gz")}
    print("TRIAL_MISS" if extra else "TRIAL_QUIET", "the block's own and the package's own", *extra, flush=True)
    expect.bad += bool(extra)

MIXED = {"files": files, "machines": machines, "blocks": blocks, "volumes": volumes, "waiting": waiting, "system": system, "reach": reach, "large": large}
MIXED[mode]()
if not guard.done and guard.finish():
    print("TRIAL_MISS pass in spite of violations", flush=True)
    expect.bad += 1
print("TRIAL_MIXED", "misses", expect.bad, flush=True)
raise SystemExit(bool(expect.bad))
