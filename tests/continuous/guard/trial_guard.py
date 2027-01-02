"""Puts violations in on purpose and requires the guard to name each of them, and nothing else."""
from pathlib import Path
import io, json, os, re, subprocess, sys, time
here = Path(__file__).resolve().parent
sys.path[:0] = [str(here.parent), str(here.parents[2] / "linkage/tests/continuous")]
import footprint as fp
import job_channels
job_channels.hosted = lambda: fp.need(os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and os.geteuid() == 0, "hosted runner only")

mode = sys.argv[1]
WORK = Path(os.environ["RUNNER_TEMP"])
DOC = here / "trial-blocks.md"
T0, MAKE, ASK, DATA, LOOK = fp.blocks_in(DOC.read_text("utf8"))

def sh(*args, data=None):
    return subprocess.run(args, input=data, check=True, capture_output=True, text=True, timeout=300).stdout.strip()

def cleaner():
    for name in ("pc1", "pc2", "pc4", "pc5", "trial-postgres"):
        subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True)

cleaner()
sh("docker", "build", "-q", "-t", "trial-plain", "-", data="FROM ubuntu:24.04\nRUN apt-get update -qq && apt-get install -yqq --no-install-recommends python3-minimal docker.io >/dev/null\n")
sh("docker", "build", "-q", "-t", "trial-more", "-", data="FROM trial-plain\nRUN useradd -m -s /bin/bash helper && apt-get install -yqq --no-install-recommends tree >/dev/null && mkdir /srv/extra\n")
guard = fp.Guard(fp.official([DOC]), WORK / "allow.json", here=here)
ids = {}
guard.begin(WORK / ("origin.json" if mode != "closed" else "none.json"))
for pc in ("pc1", "pc2", "pc4", "pc5"):
    image = "trial-more" if pc == "pc1" and mode == "closed" else "trial-plain"
    init = ["dockerd", "--storage-driver=vfs", "--iptables=false", "--ip6tables=false", "--bridge=none"] if pc == "pc2" else ["sleep", "7200"]
    ids[pc] = sh("docker", "run", "-d", "--name", pc, *(["--privileged", "-v", "trial-engine:/var/lib/docker"] if pc == "pc2" else []),
                 *(["-v", "trial-issuance:/etc/saintvision"] if pc == "pc5" else []), image, *init)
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
for label, body in (("901", MAKE), ("902", ASK), ("903", DATA), ("904", LOOK)):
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
guard.stage("trial")

if mode == "closed":
    found = set(guard.found)
    for want in (("file", "pc3", "origin", "removed"), ("file", "pc5", "/etc/saintvision/early", "made"), ("account", "pc1", "passwd:helper", "made"),
                 ("package", "pc1", "tree:amd64", "made"), ("file", "pc1", "/srv/extra", "made")):
        print("TRIAL_CAUGHT" if want in found else "TRIAL_MISS", want, flush=True)
        expect.bad += want not in found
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
expect("official blocks", ("value", "pc2", "901:OUT", "made"), ("value", "pc3", "901:OUT", "made")) if mode in ("files", "machines", "blocks") else expect("official blocks")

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
    expect("volume made", ("volume", "pc3", "trial-help", "made"))
    inside("pc2", "docker volume create inner-help >/dev/null")
    expect("volume in the inner engine", ("volume", "pc2", "inner-help", "made"))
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
    expect("help while a block waits", ("action", "pc3", "trial_guard.py:subprocess.Popen", "made"))

    # Another machine is changed through the trial's own channel while a block waits.
    def elsewhere(_):
        ctx["channels"]["pc4"]("touch /srv/meanwhile", "")
        return "GO"
    rc, _ = ctx["prompt"]("pc2", T0 + "\n" + ASK.replace("'<NB-901의 폴더>'", "/srv/two"), [(re.compile("GO 를 적으세요: "), elsewhere)])
    fp.need(rc == 0, "asking block")
    includes("another machine changed while a block waits", None, ("file", "/srv/meanwhile"), ("action", "trial_guard.py:subprocess.Popen"))
    inside("pc2", "nohup sh -c 'sleep 20; echo x >/srv/one/later; sleep 600' >/dev/null 2>&1 &")
    includes("a helper left running", "pc2", ("process", "sh"))
    inside("pc2", "for i in $(seq 60); do [ -e /srv/one/later ] && exit 0; sleep 1; done; exit 1")
    includes("what that helper wrote later", "pc2", ("file", "/srv/one/later"))
    child = subprocess.Popen(["sleep", "200"])
    includes("a helper left running on the host", "pc3", ("process", "sleep"))
    child.kill()
    child.wait()
    try:
        guard.blocks.add("905", LOOK.replace("/etc", "/srv"))
        raise SystemExit("unofficial block registered")
    except fp.Refused:
        print("TRIAL_CAUGHT unofficial block registered", flush=True)
    expect("a quiet step")

{"files": files, "machines": machines, "blocks": blocks}[mode]()
if guard.finish():
    print("TRIAL_MISS pass in spite of violations", flush=True)
    expect.bad += 1
print("TRIAL_MIXED", "misses", expect.bad, flush=True)
raise SystemExit(bool(expect.bad))
