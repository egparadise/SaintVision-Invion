"""NB-248 pasted into a root terminal of a disposable Ubuntu 24.04 with its own systemd, Docker and SSH. Runs inside that machine."""
import os, re, subprocess as sp, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); import terminal
assert os.environ["TRIAL"] == "disposable" and os.geteuid() == 0
sh = lambda s, ok=True: sp.run(["bash", "-c", s], capture_output=True, text=True, check=ok).stdout.strip()
say = lambda *a: print(*a, flush=True)
SRC = Path("/etc/apt/sources.list.d/ubuntu.sources"); KEYS = Path("/usr/share/keyrings/ubuntu-archive-keyring.gpg")
TOOL = "/root/field/pc1_additions.py"
ALL = "age age-keygen python3.12-venv"
state = lambda: (sh("dpkg-query -W"), sh("ls -A /var/tmp; ls -lR --time-style=full-iso /var/lib/apt/lists; ls -A /var/cache/apt/archives; find /etc -type f -newer /root/mark | sort"), sh("systemctl show -p MainPID docker ssh"))
def same(was, label):
    """The same comparison as ==, and it says what differs and what the machine itself did in that time."""
    now = state()
    if now == was: return True
    for a, b in zip(was, now):
        a, b = a.splitlines(), b.splitlines(); say("CHANGED", label, "| before:", [x for x in a if x not in b][:12], "| after:", [x for x in b if x not in a][:12])
    say("JOURNAL", sh("journalctl --no-pager -o short-precise -n 40 | cut -c1-170", False)); return False
def paste(need, check, tool=TOOL, env=None):
    with terminal.Terminal(cwd="/root", env=env) as t:
        t.paste(terminal.BLOCKS["NB-T0"]["text"])
        code, out, _ = t.paste(terminal.block("NB-248", {"검토한 pc1_additions.py 절대 경로": tool, "NB-225b 기록 파일의 15번 줄에서 to install: 뒤의 이름들. 없으면 -": need, "preview 또는 승인받은 64자": check}), limit=400)
    return code, out
def refused(label, said, *a, **k):
    was = state(); code, out = paste(*a, **k)
    assert code and said in out and same(was, label), (label, code, out[-900:])
    say("REFUSED", label, "|", next(l for l in out.splitlines() if said in l)[:150])
def first_read(want):
    """The script that NB-225b sends over SSH, unchanged, as its ordinary account runs it."""
    body = re.search(r"(?s)\$script=@'\n(.*?)\n'@", terminal.BLOCKS["NB-225b"]["text"])[1]
    out = sp.run(["runuser", "-u", "pc1user", "--", "bash"], input="PORTS=34501\n" + body, capture_output=True, text=True).stdout
    # Its time question starts systemd-timedated, which ends by itself after 30 seconds and takes its own folder in /var/tmp away. Measure after that.
    for _ in range(90):
        if sh("systemctl show -p ActiveState --value systemd-timedated") == "inactive": break
        time.sleep(1)
    else: raise AssertionError("systemd-timedated still runs")
    row = re.search(r"(?m)^R\|15\|(\w+)\|(.*)$", out); assert row[1] == want, row[0]
    return re.search(r"to install:(.*?) not needed", row[2])[1].strip()
def tools(good):
    r = sp.run(["runuser", "-u", "pc1user", "--", "bash"], input=terminal.BLOCKS["NB-243"]["text"], capture_output=True, text=True)
    assert ("PC1_TOOLS_READY" in r.stdout) == good == (r.returncode == 0), r.stdout + r.stderr
def normal():
    guards(); container()
    tools(False); need = first_read("INSTALL"); assert need == ALL, need; say("OK NB-225b says", need)
    refused("another list than NB-225b", "differ. missing now: " + ALL, "age age-keygen", "preview")
    refused("nothing told", "differ", "-", "preview")
    changed = Path("/root/field/changed.py"); changed.write_bytes(Path(TOOL).read_bytes() + b"#\n")
    refused("another tool", "검토한 것과 다릅니다", ALL, "preview", tool=str(changed))
    refused("an SSH window", "PC1 앞에서", ALL, "preview", env={"SSH_CONNECTION": "synthetic"})
    refused("neither preview nor 64 letters", "approved 64 letters", ALL, "yes")
    real = SRC.read_bytes()
    for label, text, said in (("another server", real.replace(b"archive.ubuntu.com", b"archive.example.com"), "not an approved Ubuntu source"), ("another release", real.replace(b"noble-updates", b"oracular"), "not an approved Ubuntu source"),
                              ("trusted without a signature", real.replace(b"Types: deb", b"Trusted: yes\nTypes: deb"), "not an approved Ubuntu source")):
        assert text != real; SRC.write_bytes(text); refused(label, said, ALL, "preview"); SRC.write_bytes(real)
    key = KEYS.read_bytes(); KEYS.write_bytes(b""); refused("a list without Ubuntu's signature", "apt-get failed", ALL, "preview"); KEYS.write_bytes(key)
    was = state(); code, out = paste(ALL, "preview")
    assert code == 0 and same(was, "preview"), (code, out[-900:])
    pin = re.findall(r"(?m)^CHECK_ADDITIONS pc1 ([0-9a-f]{64})$", out); assert len(pin) == 1; pin = pin[0]
    add = dict(re.findall(r"(?m)^ADD (\S+) (\S+) [0-9a-f]{64}$", out)); say("OK preview changes nothing", add, re.findall(r"(?m)^KEEP (\S+)$", out))
    assert add["python3.12-venv"] == sh("dpkg-query -W -f='${Version}' python3.12")
    refused("another approval", "not the approved one. Nothing was installed", ALL, "0" * 64)
    was = state(); log = Path("/var/log/dpkg.log").read_bytes()   # another hook changes a file after the tool has compared it
    unknown("a file changed just before dpkg", "apt-get failed", 'DPkg::Pre-Install-Pkgs {"while read -r f; do echo x >>$f; done";};\n', ALL, pin)
    assert same(was, "guard") and Path("/var/log/dpkg.log").read_bytes() == log; say("OK the guard ended it before dpkg: packages and dpkg's own log as before")
    lock = sp.Popen(["python3", "-c", "import fcntl,time;f=open('/var/lib/dpkg/lock-frontend','w');fcntl.lockf(f,fcntl.LOCK_EX);print(1,flush=True);time.sleep(300)"], stdout=sp.PIPE); lock.stdout.readline()
    refused("the package manager is busy", "apt-get failed", ALL, pin); lock.kill(); lock.wait()
    code, out = paste(ALL, pin); assert code == 0 and "ADDITIONS_INSTALLED pc1 " + pin in out and "Docker, its running containers and SSH not restarted" in out, (code, out[-1200:])
    now = state(); old, new = (set(x[0].splitlines()) for x in (was, now))
    assert old < new and {l.split("\t")[0] for l in new - old} == set(add) and now[2] == was[2] and not sh("ls -A /var/tmp/sv-apt-* 2>/dev/null", False), new - old
    assert not os.path.exists("/run/reboot-required"); say("OK installed exactly the list,", len(old), "packages as before, same Docker and SSH process")
    assert first_read("OK") == ""; tools(True); say("OK NB-225b 15 and NB-243 after it")
    was = state(); code, out = paste("-", pin); assert code == 0 and "NO_ADDITIONS pc1" in out and same(was, "again"); say("OK again changes nothing")
    sh("dpkg --remove age >/dev/null"); need = first_read("INSTALL"); assert need == "age age-keygen"
    code, out = paste(need, "preview"); pin = re.search(r"(?m)^CHECK_ADDITIONS pc1 (\w+)$", out)[1]; assert re.findall(r"(?m)^ADD (\S+)", out) == ["age"] and "KEEP python3.12-venv" in out
    code, out = paste(need, pin); assert code == 0 and "ADDITIONS_INSTALLED" in out; say("OK only the one that is missing")
    for label, said, hook in (("apt fails after dpkg has installed", "apt-get failed", 'DPkg::Post-Invoke {"false";};\n'), ("the container restarts meanwhile", "Docker, a container", 'DPkg::Post-Invoke {"docker restart -t 0 keep >/dev/null";};\n')):
        sh("dpkg --remove age >/dev/null"); need = first_read("INSTALL"); code, out = paste(need, "preview"); pin = re.search(r"(?m)^CHECK_ADDITIONS pc1 (\w+)$", out)[1]
        unknown(label, said, hook, need, pin); assert sh("dpkg-query -W -f='${Status}' age") == "install ok installed"; say("OK it was not taken back")
def container():
    """A running container of its own, so that a restart of it can be seen."""
    sh("tar -ch -C / usr/bin/sleep lib/x86_64-linux-gnu/libc.so.6 lib64/ld-linux-x86-64.so.2 | docker import - tiny && docker run -d --name keep --network none tiny /usr/bin/sleep infinity")
    assert sh("docker inspect -f '{{.State.Running}}' keep") == "true"
def guards():
    """The last check before dpkg, by itself: only exactly the approved contents pass."""
    sys.path.insert(0, str(Path(TOOL).parent)); import hashlib, pc1_additions as tool
    d = Path("/root/guard"); d.mkdir(); files = [d / n for n in ("a.deb", "b c.deb", "d.deb")]
    for f in files: f.write_bytes(f.name.encode())
    g = d / "guard"; g.write_text(tool.guard(hashlib.sha256(f.read_bytes()).hexdigest() for f in files[:2])); g.chmod(0o700)
    ends = lambda *fs: sp.run([str(g)], input="".join(f"{f}\n" for f in fs), text=True, capture_output=True).returncode
    assert ends(*files[:2]) == 0 == ends(*files[1::-1]); got = dict(missing=ends(files[0]), none=ends(), added=ends(*files), twice=ends(files[0], *files[:2]), absent=ends(files[0], d / "gone.deb"))
    files[1].write_bytes(b"other"); got["changed"] = ends(*files[:2]); assert all(got.values()), got; say("OK guard passes the approved files only; it ended with", got)
HOOK = Path("/etc/apt/apt.conf.d/00trial")
def unknown(label, said, hook, need, pin):
    HOOK.write_text(hook); code, out = paste(need, pin); HOOK.unlink()
    line = [l for l in out.splitlines() if "STOP: CHANGE_UNKNOWN pc1" in l]; assert code and line and said in line[0] and "ADDITIONS_INSTALLED" not in out, (label, code, out[-900:]); say("OK change unknown:", label, "|", line[0][-120:])
def older():
    """An Ubuntu whose own Python is older than the list: installing would have to change it."""
    say("python3.12", sh("dpkg-query -W -f='${Version}' python3.12")); need = first_read("INSTALL")
    was = state(); code, out = paste(need, "preview"); line = [l for l in out.splitlines() if "STOP" in l]
    assert code and line and same(was, "older") and re.search("would change an installed package|apt-get failed", line[0]), (code, out[-900:])
    say("REFUSED would change the installed Python |", line[0][:170])
if __name__ == "__main__":
    for _ in range(60):
        if sp.run("docker info >/dev/null 2>&1 && systemctl -q is-active ssh", shell=True).returncode == 0: break
        time.sleep(1)
    Path("/root/mark").touch(); time.sleep(1); {"normal": normal, "older": older}[sys.argv[1]](); say("PC1_INSTALL_PASS", sys.argv[1])
