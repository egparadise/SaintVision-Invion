"""NB-174 and NB-175a-f with a real SSH server on the runner. The measuring program is a stand-in; every key is thrown away."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import select
import shutil
import subprocess
import threading
import time

from common import PRIVATE, PY, REPO, Site, note, run
from terminal import where

TRUST, TREE = Path("/etc/saintvision/node-transition-approval"), REPO
S14, RELAY = Path("/etc/saintvision/s14"), Path("/etc/saintvision/renewal-relay")
CLI = Path("/opt/saintvision/normal/deploy/lan/node_first_release_cli.py")
USER, SERVER, PC4, OTHER = "sv-relay", "127.0.0.2", "127.0.0.3", "127.0.0.4"
LIST = Path(f"/home/{USER}/.ssh/authorized_keys")
MEASURE, RULE, RECORD = Path("/opt/saintvision/s14-measure"), Path("/etc/sudoers.d/saintvision-s14-measure"), Path("/etc/saintvision/s14-access")
BATCH = "따로 적어 둔 batch.json의 SHA-256 64자"
STATE = "check면 창설 상태 폴더, install이면 none"
STAND_IN = '''import os, sys
print("MEASURE", os.getuid(), sys.stdin.isatty(), " ".join(sys.argv[1:]), sorted(k for k in os.environ if k.startswith("SSH")), flush=True)
for line in sys.stdin: print("ECHO", line.strip(), flush=True)
'''


def put(path, data, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    path.chmod(mode)
    return path


def sha(path):
    return run("sha256sum", str(path)).split()[0].lstrip("\\")


def canon(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def fixture():
    for d in (PRIVATE, Path("/etc/saintvision"), TRUST):
        d.mkdir(parents=True, exist_ok=True)
        d.chmod(0o755 if d.name == "saintvision" else 0o700)
    state, bundle, commits = PRIVATE / "state", PRIVATE / "bundle", PRIVATE / "commits"
    put(state / "admin.dsn", "synthetic")
    ids = {f"node{i}": "nod_" + str(i) * 26 for i in range(1, 6)}
    rows = []
    for node in ids.values():
        rotation = put(bundle / "nodes" / node / "rotation.json", canon(dict(node=node)))
        rows.append(dict(nodeId=node, proposalDigest=sha(rotation)))
        put(commits / (node + ".json"), "{}")
    put(bundle / "batch.json", canon(dict(nodes=rows)))
    founding = put(PRIVATE / "founding.json", canon(dict(members={s: dict(id=n) for s, n in ids.items()})))
    checked = put(PRIVATE / "checked.json", canon(dict(made=1)))
    for name in ("request", "response", "confirmation"):
        put(PRIVATE / "approval" / (name + ".json"), canon(dict(name=name)))
    (PRIVATE / "worker").mkdir()
    for p in (state, bundle, commits, PRIVATE / "approval", PRIVATE / "worker", bundle / "nodes"):
        p.chmod(0o700)
    put(CLI, STAND_IN, 0o644)
    put(CLI.with_name("worker_leaf_rotation.py"), "", 0o644)
    (CLI.parents[2] / "tools").mkdir(mode=0o755)
    for name in ("s14.py", "renewal_step.py", "cut_stop.py", "departure_note.py"):
        put(REPO / "fieldtrial" / name, (REPO / "tests/field_c19" / name).read_bytes(), 0o644)
    for p in (REPO / "fieldtrial", *list(CLI.parents)[:3]):
        p.chmod(0o755)
    return ids, state, bundle, commits, founding, checked


def plans(ids, state, bundle, founding, checked):
    batch = sha(bundle / "batch.json")
    with Site() as t:
        put(CLI.parents[2] / "tools/lan_pilot.py", "", 0o644)
        put(TRUST / "layout-state", str(state) + "\n")
        names = {"endpoint, observe, backup, gate, close, s14-check, s14-install, release 중 하나": None, "root 소유의 후보 tools 폴더": REPO / "tools",
                 "승인된 Python의 절대 경로": PY, "PC5가 이 PC에 접속할 때 쓰는 기존 계정. 접속 관문을 쓰면 none": "none",
                 "gate와 close면 창설 상태 폴더의 절대 경로. 나머지는 none": "none"}
        before = sorted(os.listdir("/etc/sudoers.d"))
        for role, name in (("s14-check", "s14.py"), ("s14-check", "departure_note.py"), ("s14-install", "s14.py"), ("s14-install", "renewal_step.py"), ("s14-install", "cut_stop.py")):
            tool, had = REPO / "fieldtrial" / name, sorted(os.listdir("/opt/saintvision"))
            good = tool.read_bytes()
            tool.write_bytes(good + b"#")
            t.no(f"{role} with a changed {name}", "NB-151a", {**names, next(iter(names)): role}, "파일과 다릅니다", 2)
            tool.unlink()
            t.no(f"{role} without {name}", "NB-151a", {**names, next(iter(names)): role})
            put(tool, good, 0o666)
            t.no(f"{role} with {name} others can change", "NB-151a", {**names, next(iter(names)): role}, "root만 바꿀 수", 2)
            tool.chmod(0o644)
            assert sorted(os.listdir("/opt/saintvision")) == had and sorted(os.listdir("/etc/sudoers.d")) == before
        for r in ("s14-check", "s14-install", "release"):
            t.ok("NB-151a", {**names, next(iter(names)): r}, "LAYOUT_COMMAND_READY " + r)
        assert sorted(os.listdir("/etc/sudoers.d")) == before
        note("OK no sudo rule was added with SSH_USER none")
    got = subprocess.run(["/opt/saintvision/s14-check", "node1", batch, ids["node1"], "extra"], capture_output=True, stdin=subprocess.DEVNULL)
    assert got.returncode == 1
    got = subprocess.run(["/opt/saintvision/s14-install", "node5", batch, ids["node5"]], capture_output=True, stdin=subprocess.DEVNULL)
    assert got.returncode and b"ModuleNotFoundError" not in got.stderr, got.stderr[-400:]
    note("REFUSED s14-check with four arguments, s14-install for node5")
    return batch


def layouts():
    """Real age, synthetic node folders. Only the two signed files may reach the disk."""
    import io
    import tarfile
    backups, identity = PRIVATE / "backups", PRIVATE / "age/identity"
    for p in (backups, identity.parent):
        p.mkdir(mode=0o700)
    run("age-keygen", "-o", str(identity))
    to, nodes = run("age-keygen", "-y", str(identity)), ["nod_" + str(i) * 26 for i in range(1, 6)]
    put(backups / "backup.json", "{}")

    def one(node, inside):
        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode="w|") as tar:
            for name, data in (("node-key.pem", b"SYNTHETIC-KEY"), ("transition-layout/layout.json", canon(dict(node=inside))), ("transition-layout/layout.sig", b"s" * 64)):
                entry = tarfile.TarInfo(name)
                entry.size, entry.uid, entry.mode = len(data), 1000, 0o644
                tar.addfile(entry, io.BytesIO(data))
        (backups / (node + "-config.tar")).unlink(missing_ok=True)
        subprocess.run(["age", "-r", to, "-o", str(backups / (node + "-config.tar"))], input=raw.getvalue(), check=True)
    for node in nodes:
        one(node, node)
    out = PRIVATE / "layouts"
    values = {"첫 갱신 전 백업 폴더": backups, "PC4의 age 복구 신원 절대 경로": identity, "새로 만들 보호 폴더의 절대 경로": out}
    with Site() as t:
        t.ok("NB-176", values, "LAYOUTS_READY")
        found = sorted(str(p.relative_to(out)) for p in out.rglob("*") if p.is_file())
        assert found == sorted(f"{n}/layout.{x}" for n in nodes for x in ("json", "sig")), found
        assert all((p.stat().st_uid, p.stat().st_mode & 0o077) == (0, 0) for p in out.rglob("*"))
        t.no("second time", "NB-176", values, "아직 없는", 2)
        one(nodes[4], nodes[0])
        t.no("another node's layout", "NB-176", {**values, "새로 만들 보호 폴더의 절대 경로": PRIVATE / "layouts2"}, "다른 노드의 배치", 1)
        run("age-keygen", "-o", str(PRIVATE / "age/other"))
        t.no("another identity", "NB-176", {**values, "PC4의 age 복구 신원 절대 경로": PRIVATE / "age/other", "새로 만들 보호 폴더의 절대 경로": PRIVATE / "layouts3"})
        (backups / (nodes[0] + "-config.tar")).unlink()
        t.no("four nodes", "NB-176", {**values, "새로 만들 보호 폴더의 절대 경로": PRIVATE / "layouts4"}, "다섯 개가 아닙니다", 2)


def server():
    """The clock of the field PCs is not UTC; expiry-time is read in local time."""
    run("ln", "-sf", "/usr/share/zoneinfo/Asia/Seoul", "/etc/localtime")
    os.environ.pop("TZ", None)
    time.tzset()
    run("ssh-keygen", "-A")
    run("useradd", "--create-home", "--shell", "/bin/bash", USER)
    home = Path("/home") / USER
    run("chown", "-R", "root:root", str(home))
    (home / ".ssh").mkdir()
    run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "someone-else", "-f", str(PRIVATE / "someone"))
    put(LIST, "# kept\nrestrict,command=\"/bin/true\" " + (PRIVATE / "someone.pub").read_text(), 0o644)
    for p in (home, home / ".ssh"):
        p.chmod(0o755)
    run("systemctl", "restart", "ssh.service")


def ssh(*extra, source=PC4, command="measure-first-release", popen=False, data=b""):
    """The options of the product's issue command."""
    argv = ["/usr/bin/ssh", "-F", "/dev/null", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "HostKeyAlias=release-control",
            "-o", "GlobalKnownHostsFile=/dev/null", "-o", "UpdateHostKeys=no", "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none",
            "-o", "ConnectTimeout=10", "-o", f"UserKnownHostsFile={TRUST}/release-cp.known_hosts", "-i", f"{TRUST}/release-cp.identity", "-b", source,
            *(() if extra else ("-o", "ClearAllForwardings=yes")), *extra, "-p", "22", "-l", USER, SERVER, *([command] if command else [])]
    if popen:
        return subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    got = subprocess.run(argv, input=data, capture_output=True, timeout=40)
    return got.returncode, got.stdout.decode(), got.stderr.decode()


def refused(label, got, *words):
    code, out, err = got
    assert code and "MEASURE" not in out and all(w in err for w in words), (label, code, out[-300:], err[-300:])
    note("REFUSED ssh", label, code)


def session():
    p = ssh(popen=True)
    assert select.select([p.stdout], [], [], 20)[0]
    assert p.stdout.readline().startswith(b"MEASURE 0 "), p.stderr.read()
    return p


def environments():
    found = []
    for p in Path("/proc").glob("[0-9]*/environ"):
        try:
            found.append(p.read_bytes())
        except OSError:  # gone meanwhile
            pass
    return found


def ended(p, seconds):
    try:
        return p.wait(seconds)
    except subprocess.TimeoutExpired:
        p.kill()
        raise AssertionError("the open measurement went on")


def stamp(seconds):
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


KEY_LINE = "PC4 화면의 KEY_LINE에 붙일 줄. ssh-ed25519로 시작하는 한 줄"
HOST_LINE = "PC3 화면의 HOST_LINE에 붙일 줄. ssh-ed25519로 시작하는 한 줄"


def shown(out):
    """What a person copies from the other screen: the one line that starts with the key type."""
    return re.search(r"(?m)^ssh-ed25519 \S+(?=\s*$)", out)[0]


def host(t):
    out = t.ok("NB-175a", (), "HOST_KEY_SHOWN")
    return {HOST_LINE: shown(out), "PC3 화면을 보고 적은 지문. SHA256:으로 시작": re.search(r"SHA256:\S+", out)[0]}


def access(ids, state, bundle, commits, batch):
    original = LIST.read_bytes()
    hidden = []
    kept, commits = commits, Path("/etc/saintvision/s14-files") / batch / "commits"  # where the round puts them
    commits.parent.parent.mkdir(mode=0o700, exist_ok=True)
    commits.parent.mkdir(mode=0o700)
    shutil.copytree(kept, commits)
    shutil.copytree(commits.parent, commits.parent.parent / ("0" * 64))
    note("FACT the runner image's own sudo files:", subprocess.run("visudo -c 2>&1 | grep -v 'parsed OK'", shell=True, capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout.strip())
    for p in Path("/etc/sudoers.d").iterdir():  # the image's, not ours: a mode visudo accepts
        p.chmod(0o440)
    with Site() as t:
        said = {BATCH: batch, "PC4 화면의 RELEASE_KEY_REMOVED 줄 전체": f"RELEASE_KEY_REMOVED sv-s14-{batch[:16]} SHA256:" + "B" * 43}
        line = list(said)[1]
        t.no("never registered", "NB-175f", said, "이번 묶음의 등록을 지운 기록이 없습니다", 3)
        stale = RECORD / "closed-20200101T000000Z"
        stale.mkdir(parents=True, mode=0o700)
        RECORD.chmod(0o700)
        put(stale / "batch", "1" * 64 + "\n")
        put(stale / "key-pin", "SHA256:" + "B" * 43 + "\n")
        t.no("only another batch's record", "NB-175f", said, "이번 묶음의 등록을 지운 기록이 없습니다", 3)
        t.ok("NB-175d", (), "MEASURE_ACCESS_ABSENT")
        make = {**host(t), BATCH: batch}
        wrong = {**make, "PC3 화면을 보고 적은 지문. SHA256:으로 시작": "SHA256:" + "A" * 43}
        t.no("another fingerprint", "NB-175b", wrong, "아무것도 만들지 않았습니다", 2)
        assert not list(TRUST.glob("release-cp.*"))
        t.no("a line cut in two", "NB-175b", {**make, HOST_LINE: make[HOST_LINE][:40]}, "지문과 다릅니다", 2)
        t.no("more than the key", "NB-175b", {**make, HOST_LINE: make[HOST_LINE] + " x"}, "한 줄짜리", 2)
        out = t.ok("NB-175b", make, "RELEASE_KEY_READY")
        pin = re.search(r"SHA256:\S+", out)[0]
        hidden += (TRUST / "release-cp.identity").read_text().splitlines()[1:-1]
        assert (TRUST / "release-cp.identity").stat().st_mode & 0o777 == 0o600
        t.no("an old key is there", "NB-175b", make, "앞의 키가 남아 있습니다", 2)
        refused("before registration", ssh(), "Permission denied")
        names = {"PC3에 이미 있는 중계 계정. 예: sv-relay": USER, "PC4의 고정 IPv4 주소": PC4,
                 KEY_LINE: shown(out), "PC4 화면을 보고 적은 지문. SHA256:으로 시작": pin,
                 BATCH: batch, "만료 시각. 예: 2027-01-31T05:00:00Z": stamp(3600), "창설 상태 폴더의 절대 경로": state,
                 "이번 묶음 폴더의 절대 경로": bundle, "root 소유의 배포 사본 폴더": TREE, "승인된 Python의 절대 경로": PY}
        account, address, key, expiry = list(names)[:3] + [list(names)[5]]
        yes = dict(answer=lambda number: f"{USER} {number}")
        t.no("no such account", "NB-175c", {**names, account: "nobody-here"}, "새로 만들지 않습니다", 2)
        t.no("root account", "NB-175c", {**names, account: "root"}, "고치세요", 2)
        t.no("another fingerprint", "NB-175c", {**names, list(names)[3]: "SHA256:" + "A" * 43}, "등록하지 않았습니다", 2)
        t.no("options before the key", "NB-175c", {**names, KEY_LINE: 'command="x" ' + names[KEY_LINE]}, "한 줄짜리", 2)
        t.no("seven hours", "NB-175c", {**names, expiry: stamp(7 * 3600)}, "6시간 안", 2)
        t.no("already over", "NB-175c", {**names, expiry: stamp(-60)}, "6시간 안", 2)
        t.no("another batch", "NB-175c", {**names, BATCH: "0" * 64}, "묶음의 해시", 2)
        LIST.parent.chmod(0o777)
        t.no("a list others can replace", "NB-175c", names, "root만 바꿀 수", 2)
        LIST.parent.chmod(0o755)
        LIST.chmod(0o600)
        t.no("a list the account cannot read", "NB-175c", names, "읽지 못합니다", 2)
        LIST.chmod(0o644)
        (CLI.parents[2] / "tools").chmod(0o777)
        t.no("a package others can change", "NB-175c", names, "root만 바꿀 수", 2)
        (CLI.parents[2] / "tools").chmod(0o755)
        d = TREE / "fieldtrial/departure_note.py"
        good = d.read_bytes()
        d.write_bytes(good + b"#")
        t.no("a changed note tool", "NB-175c", names, "승인된 파일과 다릅니다", 2)
        d.write_bytes(good)
        t.no("another copy of the product", "NB-175c", {**names, "root 소유의 배포 사본 폴더": "/opt/saintvision/normal"}, "/opt/saintvision/repo여야", 2)
        one = commits / (sorted(ids.values())[4] + ".json")
        one.rename(PRIVATE / one.name)
        t.no("four receipts", "NB-175c", names, "5장이 아닙니다. NB-141부터", 2)
        (PRIVATE / one.name).rename(one)
        t.no("wrong answer", "NB-175c", names, "실행하지 않았습니다", 2, answer=lambda number: "other " + number)
        assert LIST.read_bytes() == original and not MEASURE.exists() and not RULE.exists() and not (RECORD / "open").exists()
        names[expiry] = stamp(3600)
        t.ok("NB-175c", names, "MEASURE_ACCESS_OPEN", **yes)
        assert LIST.read_bytes().endswith(original) and LIST.read_bytes().count(b"\n") == original.count(b"\n") + 1
        t.no("registered twice", "NB-175c", names, "앞의 등록이 남아 있습니다", 2)

        code, out, err = ssh(data=b"one\n")
        assert code == 0 and f"MEASURE 0 False serve --state {state} --batch {bundle} --commits {commits} []" in out and "ECHO one" in out, (code, out, err)
        note("OK ssh the measurement with the product's options, both directions")
        refused("another command", ssh(command="id"))
        refused("the command with an argument", ssh(command="measure-first-release x"))
        refused("the command and another", ssh(command="measure-first-release; id"))
        refused("a login shell", ssh(command=None))
        refused("another address", ssh(source=OTHER), "Permission denied")
        refused("sftp", ssh("-s", command="sftp"))
        copy = subprocess.run(["/usr/bin/scp", "-O", "-F", "/dev/null", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "HostKeyAlias=release-control",
                               "-o", f"UserKnownHostsFile={TRUST}/release-cp.known_hosts", "-o", "IdentitiesOnly=yes", "-o", f"BindAddress={PC4}",
                               "-i", f"{TRUST}/release-cp.identity", "/etc/hostname", f"{USER}@{SERVER}:/tmp/copied"], capture_output=True, stdin=subprocess.DEVNULL, timeout=40)
        assert copy.returncode and not Path("/tmp/copied").exists()
        note("REFUSED ssh scp", copy.returncode)
        refused("a port through the server", ssh("-W", "127.0.0.1:22", command=None), "administratively prohibited")
        refused("a port back", ssh("-o", "ExitOnForwardFailure=yes", "-R", "127.0.0.1:2299:127.0.0.1:22"), "forwarding failed")
        code, out, err = ssh("-tt")
        assert "PTY allocation request failed" in err and "MEASURE 0 True" not in out, (code, out, err)
        note("REFUSED ssh a terminal")
        agent = subprocess.run(["ssh-agent", "-s"], capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout
        os.environ["SSH_AUTH_SOCK"] = re.search(r"SSH_AUTH_SOCK=([^;]+)", agent)[1]
        listing = lambda: set(Path("/tmp").glob("ssh-*/agent.*"))  # noqa: E731
        had, p = listing(), ssh("-A", popen=True)
        assert p.stdout.readline().startswith(b"MEASURE") and listing() == had
        p.stdin.close()
        ended(p, 20)
        note("REFUSED ssh agent forwarding")
        got = subprocess.run(["sudo", "-u", USER, "sudo", "-n", str(MEASURE), "x"], capture_output=True, stdin=subprocess.DEVNULL)
        other = subprocess.run(["sudo", "-u", USER, "sudo", "-n", "/usr/bin/id"], capture_output=True, stdin=subprocess.DEVNULL)
        write = subprocess.run(["sudo", "-u", USER, "sh", "-c", f"echo x >>{LIST}"], capture_output=True, stdin=subprocess.DEVNULL)
        assert got.returncode and other.returncode and write.returncode
        note("REFUSED sudo with an argument, another sudo command, writing the key list")
        known = TRUST / "release-cp.known_hosts"
        good = known.read_bytes()
        put(known, "release-control " + " ".join((PRIVATE / "someone.pub").read_text().split()[:2]) + "\n")
        refused("another host key", ssh(), "Host key verification failed")
        put(known, good)

        def changed(number):
            with LIST.open("a") as out:
                out.write("# while asking\n")
            return f"{USER} {number}"
        put(bundle / "batch.json", (bundle / "batch.json").read_bytes() + b" ")
        refused("a batch file changed after registration", ssh())
        put(bundle / "batch.json", (bundle / "batch.json").read_bytes()[:-1])
        assert "MEASURE 0" in ssh()[1]
        note("OK the measurement works again with the registered batch file")
        t.no("still registered", "NB-175f", said, "남음", 3)
        for nb in ("NB-160", "NB-161"):
            values = {m: "none" for m in re.findall(r"'<([^'<>]+)>'", __import__("terminal").BLOCKS[nb]["text"])}
            with Site(pc3=True) as s:
                s.no("before removal", nb, values, "임시 접속이 남아 있습니다", 2)
        p = session()
        held = (RECORD / "open/id").read_text().strip()
        assert sum(f"SV_S14_ACCESS={held}".encode() in e for e in environments()) >= 2
        others = [subprocess.Popen([PY, "-B", str(CLI), "serve", "--state", str(state), "--batch", where_, "--commits", str(commits)],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, env={"PATH": "/usr/bin", **extra})
                  for where_, extra in ((str(PRIVATE / "another"), {}), (str(bundle), {"SV_S14_ACCESS": "0" * 32}))]
        stop = threading.Event()

        def write():
            while not stop.is_set():
                with LIST.open("a") as out:
                    out.write("# racing\n")
                time.sleep(0.001)
        writer = threading.Thread(target=write)
        before = LIST.read_bytes()
        writer.start()
        try:
            t.no("the list changes during removal", "NB-175d", (), "지우는 사이에 열쇠 목록이 바뀌었습니다", 1)
        finally:
            stop.set()
            writer.join()
        now = LIST.read_bytes()
        assert now.startswith(before) and set(now[len(before):].splitlines()) == {b"# racing"} and not MEASURE.exists() and not RULE.exists()
        assert not list(LIST.parent.glob(".s14.*"))
        refused("the key left in the list, its command gone", ssh())
        note("OK a stopped removal leaves the list alone and the command is already gone")
        put(LIST, before, 0o644)
        t.ok("NB-175d", (), "열쇠 목록이 등록 전과 똑같습니다")
        ended(p, 15)
        assert not any(f"SV_S14_ACCESS={held}".encode() in e for e in environments()) and all(o.poll() is None for o in others)
        note("OK only this registration's measurement ended; two others went on")
        t.no("another registration's measurement", "NB-175f", said, "돌고 있는 측정", 3)
        for o in others:
            o.stdin.close()
            o.wait(20)
        assert LIST.read_bytes() == original and not MEASURE.exists() and not RULE.exists()
        note("OK removal ends an open measurement; the list is byte for byte the old one")
        refused("after removal", ssh(), "Permission denied")
        t.ok("NB-175d", (), "MEASURE_ACCESS_ABSENT")
        t.no("the PC4 line of another key", "NB-175f", said, "이번 등록의 열쇠와 다릅니다", 3)
        t.no("PC4 said nothing", "NB-175f", {**said, line: "RELEASE_KEY_ABSENT"}, "PC4의 줄", 2)
        got = re.search(r"RELEASE_KEY_REMOVED \S+ \S+", t.ok("NB-175e", (), "RELEASE_KEY_REMOVED"))[0]
        assert not list(TRUST.glob("release-cp.*")) and got.endswith(pin)
        assert got in t.ok("NB-175e", (), "RELEASE_KEY_ABSENT")
        t.ok("NB-175f", {**said, line: got}, "NO_MEASURE_ACCESS " + batch)

        make.update(host(t))
        out = t.ok("NB-175b", make, "RELEASE_KEY_READY")
        names[KEY_LINE], names[list(names)[3]] = shown(out), re.search(r"SHA256:\S+", out)[0]
        names[expiry] = stamp(40)
        t.ok("NB-175c", names, "MEASURE_ACCESS_OPEN", **yes)
        p = session()
        ended(p, 60)
        assert stamp(0) >= names[expiry]
        note("OK the open measurement ended at the expiry")
        time.sleep(2)
        refused("after the expiry", ssh(), "Permission denied")
        with LIST.open("a") as out:
            out.write("# added meanwhile\n")
        t.ok("NB-175d", (), "등록 뒤에 다른 줄이 바뀌었습니다")
        assert LIST.read_bytes() == original + b"# added meanwhile\n"
        t.no("the first key's line for the second registration", "NB-175f", {**said, line: got}, "이번 등록의 열쇠와 다릅니다", 3)

        # Changed between the question and the answer: no key is added.
        put(LIST, original, 0o644)
        names[expiry] = stamp(600)
        t.no("the list changes during registration", "NB-175c", names, "열쇠는 더하지 않았습니다", 1, answer=changed)
        assert LIST.read_bytes() == original + b"# while asking\n"
        t.ok("NB-175d", (), "MEASURE_ACCESS_REMOVED " + batch)

        # Stopped after the record and before the key was added.
        put(LIST, original, 0o644)
        names[expiry] = stamp(600)
        t.ok("NB-175c", names, "MEASURE_ACCESS_OPEN", **yes)
        put(LIST, original, 0o644)
        RULE.unlink()
        t.ok("NB-175d", (), "MEASURE_ACCESS_REMOVED " + batch)
        # PC4 stopped after the secret key was gone and before the rest.
        (TRUST / "release-cp.identity").unlink()
        got = re.search(r"RELEASE_KEY_REMOVED \S+ \S+", t.ok("NB-175e", (), "RELEASE_KEY_REMOVED"))[0]
        t.ok("NB-175f", {**said, line: got}, "NO_MEASURE_ACCESS " + batch)
        assert LIST.read_bytes() == original

        # One node left during this renewal: four receipts, and the measurement goes through the note tool.
        gone = ids["node5"]
        left = put(Path("/etc/saintvision/renewal-departure") / (batch + ".json"), canon({k: gone if k == "node" else "x" for k in ("batch", "approval", "node", "departure", "revocations", "tenant", "epoch")} | dict(batch=batch)))
        left.parent.chmod(0o700)
        make.update(host(t))
        out = t.ok("NB-175b", make, "RELEASE_KEY_READY")
        names[KEY_LINE], names[list(names)[3]] = shown(out), re.search(r"SHA256:\S+", out)[0]
        names[expiry] = stamp(600)
        note_bytes = left.read_bytes()
        for label, bad in (("another batch in the note", note_bytes.replace(batch.encode(), b"0" * 64)), ("a damaged note", note_bytes + b" "), ("another node number", note_bytes.replace(gone.encode(), b"nod_bad"))):
            left.write_bytes(bad)
            t.no(label, "NB-175c", names, "이탈 표시를 읽지 못했습니다", 2)
        left.write_bytes(note_bytes)
        one = commits / (ids["node4"] + ".json")
        one.rename(PRIVATE / one.name)
        t.no("three receipts after a departure", "NB-175c", names, "4장이 아닙니다. NB-46c의 commit부터", 2)
        (PRIVATE / one.name).rename(one)
        assert LIST.read_bytes() == original and not MEASURE.exists() and not (RECORD / "open").exists()
        for had in (True, False):  # with and without the receipt of the one that left
            if not had:
                (commits / (gone + ".json")).unlink()
            t.ok("NB-175c", names, "MEASURE_ACCESS_OPEN", **yes)
            last = MEASURE.read_text().splitlines()[-1]
            assert last.endswith(f"-B {d} measure") and "serve" not in last, last
            refused("the note tool without its product and its window", ssh())
            t.ok("NB-175d", (), "MEASURE_ACCESS_REMOVED " + batch)
            assert LIST.read_bytes() == original
        note("OK after a departure the door calls only the note tool's measurement")
        t.ok("NB-175e", (), "RELEASE_KEY_REMOVED")
    log = Path("/var/tmp/field-steps").read_text()
    assert not any(line in log for line in hidden)
    note("access PASS")


if __name__ == "__main__":
    with where():
        ids, state, bundle, commits, founding, checked = fixture()
        batch = plans(ids, state, bundle, founding, checked)
        layouts()
        server()
        access(ids, state, bundle, commits, batch)
