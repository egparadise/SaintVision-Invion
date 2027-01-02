"""The runner itself is PC1: real systemd, Docker, SSH server, sudo and firewall. PC5's part runs in Linux PowerShell 7.
Runs as root to change conditions; every block is pasted by an ordinary account. Only marks are printed."""
import difflib, os, pwd, re, secrets, shutil, subprocess as sp, sys, time, traceback
from pathlib import Path
assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted" and os.geteuid() == 0
import terminal
USER, PW = "pc1user", secrets.token_hex(12)
PORTS = "34501,34502"
CHECK = "first 또는 again. 준비일은 first, 준비일 도구를 놓은 뒤의 재점검은 again"
W = Path("/run/first-read")
say = lambda *a: print(*a, flush=True)
def root(*a, **k): return sp.run(list(map(str, a)), check=True, capture_output=True, text=True, timeout=300, **k).stdout.strip()
def as_user(env, path, argv, keep):
    me = pwd.getpwnam(USER)
    os.initgroups(USER, me.pw_gid); os.setgid(me.pw_gid); os.setuid(me.pw_uid)
    env(path, argv, dict(keep, HOME=me.pw_dir, USER=USER, LOGNAME=USER))
real = os.execve
os.execve = lambda p, a, k: as_user(real, p, a, k)   # used only by the terminal's own child
terminal.SECRET = f"[sudo] password for {USER}: "
def paste(name, good, mark, values=(), export=None, **kw):
    with terminal.Terminal(cwd=f"/home/{USER}") as t:
        if export: t.paste(export)
        code, out, _ = t.paste(terminal.block(name, values), dsn=PW, limit=100, **kw)
    if code != good or mark not in out:
        say("WRONG", name, "code", code, re.findall(r"(?m)^(?:중단: [^\n/]{0,80}|PC1_\w+|종료 코드 \d+|.{0,30}command not found)", out)[-5:])
        raise AssertionError(name)
    return out
def main():
    root("useradd", "-m", "-s", "/bin/bash", "-G", "sudo,docker", USER)
    root("chpasswd", input=f"{USER}:{PW}\n")
    root("chmod", "750", f"/home/{USER}")
    W.mkdir(mode=0o755); d = W / "pc5"; d.mkdir(mode=0o700)
    for n in ("mine", "other"): root("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "synthetic", "-f", d / n)
    fp = lambda p: root("ssh-keygen", "-lf", p).split()[1]
    host = fp("/etc/ssh/ssh_host_ed25519_key.pub")
    known = d / "known"; known.write_text("127.0.0.1 " + Path("/etc/ssh/ssh_host_ed25519_key.pub").read_text())
    pub = W / "mine.pub"; pub.write_text((d / "mine.pub").read_text()); pub.chmod(0o644)
    other = W / "other.pub"; other.write_text((d / "other.pub").read_text())
    box = Path(f"/home/{USER}/.ssh"); listed = box / "authorized_keys"
    def register(step, good, mark, key=None, **change):
        v = {"add 또는 remove": step, "PC5 공개키 파일의 절대 경로": pub, "PC5 화면에서 적어 온 공개키 지문. SHA256:으로 시작": fp(pub),
             "보관해 둔 PC1 호스트 키 지문. SHA256:으로 시작": host, "PC5의 내부망 IPv4 주소": "127.0.0.1"}
        return paste("NB-225a", good, mark, v | (key or {}), **({"paper": lambda w: w} | change))
    def enter(name):   # a real login; only the key decides
        r = sp.run(["ssh", "-F", "none", "-i", str(d / name), "-l", USER, "-T", "-oBatchMode=yes", "-oIdentitiesOnly=yes", "-oIdentityAgent=none", "-oStrictHostKeyChecking=yes",
                    "-oHostKeyAlgorithms=ssh-ed25519", "-oUserKnownHostsFile=" + str(known), "-oGlobalKnownHostsFile=none", "127.0.0.1", "echo IN"], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0 and r.stdout == "IN\n" or r.returncode == 255 and "Permission denied (publickey" in r.stderr, "login outcome"
        return r.returncode == 0
    # Somebody else's key is already there, without a final newline, as an editor may leave it.
    root("install", "-d", "-o", USER, "-g", USER, "-m", "700", box)
    before = other.read_text().rstrip("\n"); listed.write_text(before); listed.chmod(0o600); shutil.chown(listed, USER, USER)
    assert enter("other") and not enter("mine")
    for label, key in (("another key fingerprint", {"PC5 화면에서 적어 온 공개키 지문. SHA256:으로 시작": fp(other)}), ("another host fingerprint", {"보관해 둔 PC1 호스트 키 지문. SHA256:으로 시작": fp(other)})):
        register("add", 2, "바꾸지 않았습니다", key); assert listed.read_text() == before; say("REFUSED NB-225a", label)
    register("add", 2, "확인하지 않았습니다", paper=lambda w: "NO"); assert listed.read_text() == before; say("REFUSED NB-225a not confirmed")
    register("add", 0, "PC1_KEY_READY"); added = listed.read_text()
    lines = added.splitlines(); assert len(lines) == 2 and lines[0] == before and enter("mine") and enter("other"); say("OK NB-225a add")
    register("add", 0, "이미 등록되어 있습니다"); assert listed.read_text() == added; say("OK NB-225a add again")
    register("remove", 2, "확인하지 않았습니다", paper=lambda w: "NO"); assert listed.read_text() == added and enter("mine"); say("REFUSED NB-225a remove not confirmed")
    register("remove", 0, "PC1_KEY_REMOVED"); assert listed.read_text() == before + "\n" and not enter("mine") and enter("other"); say("OK NB-225a remove, removed key refused, other key works")
    register("remove", 0, "등록된 열쇠가 없습니다"); assert listed.read_text() == before + "\n" and not list(box.glob("ak.*")); say("OK NB-225a remove again")
    register("add", 0, "PC1_KEY_READY"); assert listed.read_text() == added and enter("mine"); say("OK NB-225a")
    win = d / "windows"; (win / "System32/OpenSSH").mkdir(parents=True)
    for n in ("ssh", "ssh-keygen"): (win / "System32/OpenSSH" / (n + ".exe")).symlink_to(shutil.which(n))
    words = {"맞음": "OK", "다름": "DIFF", "읽지 못함": "UNREAD", "값만 적음": "VALUE", "설치한 뒤 NB-243으로 다시 확인": "INSTALL", "PC1 앞에서 NB-254로 대조": "PLACED"}
    normal = {n: "OK" for n in range(11, 21)} | {15: "INSTALL", 18: "VALUE", 21: "VALUE"}
    def read(label, check="first", ssh=None, **other):
        want = normal | {int(k[1:]): v for k, v in other.items()}
        f = d / "b.ps1"
        f.write_text(terminal.block("NB-225b", {"PC1의 내부망 IPv4 주소": "127.0.0.1", "NB-225a 화면의 계정": USER, "PC5 접속 열쇠(개인키) 파일의 절대 경로": d / "mine",
            "PC1의 호스트 키를 보관한 known_hosts의 절대 경로": known, "보관해 둔 PC1 호스트 키 지문. SHA256:으로 시작": host, "PC1 노드와 탐색에 쓸 포트. 쉼표로 나눔": PORTS, CHECK: check}), "utf-8")
        exe = win / "System32/OpenSSH/ssh.exe"
        if ssh: exe.unlink(); exe.write_text(f"#!/bin/bash\n{shutil.which('ssh')} \"$@\" | {ssh}\nexit ${{PIPESTATUS[0]}}\n"); exe.chmod(0o755)
        r = sp.run(["pwsh", "-NoProfile", "-File", str(f)], capture_output=True, text=True, timeout=100, stdin=sp.DEVNULL,
                   env=dict(os.environ, HOME=str(d), SystemRoot=str(win), LOCALAPPDATA=str(d / "local")))
        if ssh:
            exe.unlink(); exe.symlink_to(shutil.which("ssh")); good = r.returncode and "빠지거나 겹칩니다" in r.stdout + r.stderr and "PC1_FIRST_READ_DONE" not in r.stdout
            say("REFUSED NB-225b" if good else "WRONG NB-225b", label); FAILED.extend([] if good else [label]); return
        got = {int(a): words[b] for a, b in re.findall(r"(?m)^(\d\d)번 (.+)$", r.stdout) if b in words}
        bad = sorted(k for k, v in want.items() if v in ("DIFF", "UNREAD") or check == "again" and (k, v) in ((15, "INSTALL"), (19, "OK")))
        line = "22번 다름 또는 읽지 못함: " + ", ".join(map(str, bad)) + "번." if bad else "재점검에서 막는 것 없음" if check == "again" else "첫 읽기에서 막는 것 없음"
        wrong = {k: (got.get(k), v) for k, v in want.items() if got.get(k) != v}
        if r.returncode or wrong or line not in r.stdout or "PC1_FIRST_READ_DONE" not in r.stdout:
            say("WRONG NB-225b", label, "code", r.returncode, "got/want", wrong, "END" if "PC1_FIRST_READ_DONE" in r.stdout else "STOPPED")
            FAILED.append(label); return
        say("OK NB-225b", label, other or "normal")
    read("normal PC before its packages")
    with sp.Popen([sys.executable, "-c", "import socket,time;s=socket.socket();s.bind(('0.0.0.0',34502));s.listen();print(1,flush=True);time.sleep(200)"], stdout=sp.PIPE) as p:
        p.stdout.readline(); read("port in use", n16="DIFF"); p.kill()
    with sp.Popen([sys.executable, "-c", "import socket,time;s=socket.socket(type=socket.SOCK_DGRAM);s.bind(('0.0.0.0',34501));print(1,flush=True);time.sleep(200)"], stdout=sp.PIPE) as p:
        p.stdout.readline(); read("udp port in use", n16="DIFF"); p.kill()
    ss = Path(shutil.which("ss")).resolve(); mode = ss.stat().st_mode & 0o777
    ss.chmod(0); read("ss cannot run", n16="UNREAD"); ss.chmod(mode)
    for top in ("/srv", "/opt"):
        os.chmod(top, 0o750); read("closed parent folder " + top, n19="UNREAD"); os.chmod(top, 0o755)
    Path("/opt/saintvision").mkdir(); read("our folder is already there at the first reading", n19="DIFF"); Path("/opt/saintvision").rmdir()
    os.chmod("/srv", 0o777); read("open parent folder", n19="DIFF"); os.chmod("/srv", 0o755)
    sock = Path("/var/run/docker.sock"); m = sock.stat().st_mode & 0o777
    sock.chmod(0o600); read("docker refuses", n12="UNREAD", n13="UNREAD", n18="UNREAD"); sock.chmod(m)
    conf = Path("/etc/apt/apt.conf.d/99trial")
    for v, s in (("yes", "DIFF"), ("true", "DIFF"), ("false", "OK")):
        conf.write_text(f'Unattended-Upgrade::Automatic-Reboot "{v}";\n'); read("auto reboot " + v, n20=s)
    conf.unlink()
    root("systemctl", "unmask", "sleep.target"); read("sleep allowed", n20="DIFF"); root("systemctl", "mask", "sleep.target")
    read("a row is lost", ssh="sed '/^R|19|/d'"); read("a row twice and another lost", ssh="sed '/^R|16|/d; /^R|15|/p'"); read("a row twice", ssh="sed '/^R|19|/p'")
    ours = Path("/opt/saintvision"); ours.mkdir(); ours.chmod(0o755); read("again, but programs are missing", "again", n19="PLACED"); ours.rmdir()
    # The firewall block
    wall = lambda pin, **k: {"PC3의 내부망 IPv4 주소": "192.0.2.3", "NB-225b에 적은 포트. 쉼표로 나눔": PORTS, "read 또는 관리자가 승인한 64자": pin} | k
    # Adding and removing a rule can leave an empty chain behind. Show exactly what differs, then start from the settled state.
    rule = ["INPUT", "-p", "tcp", "--dport", "34501", "-j", "DROP"]
    rules = lambda text: text.split("PORTS " + PORTS, 1)[1].split("RULES_SHA256", 1)[0].splitlines()
    first = rules(paste("NB-242", 3, "RULES_SHA256 ", wall("read")))
    root("iptables", "-I", *rule); root("iptables", "-D", *rule)
    out = paste("NB-242", 3, "RULES_SHA256 ", wall("read"))
    say("OK NB-242 left behind by add and remove", [x for x in difflib.ndiff(first, rules(out)) if x[0] in "+-"])
    assert "PC1_FIREWALL_OK" not in out
    pin, = re.findall(r"(?m)^RULES_SHA256 ([0-9a-f]{64})$", out)
    say("OK NB-242 read", [x for x in re.findall(r"(?m)^== (\S+)", out)])
    paste("NB-242", 0, "PC1_FIREWALL_OK " + pin, wall(pin)); say("OK NB-242 approved")
    paste("NB-242", 2, "승인한 값과 다릅니다", wall("0" * 64)); say("REFUSED NB-242 another hash")
    paste("NB-242", 2, "승인한 값과 다릅니다", wall(pin, **{"NB-225b에 적은 포트. 쉼표로 나눔": "34501"})); say("REFUSED NB-242 other ports")
    paste("NB-242", 2, "SSH 창입니다", wall("read"), export="export SSH_CONNECTION=synthetic"); say("REFUSED NB-242 SSH window")
    root("iptables", "-I", *rule); paste("NB-242", 2, "승인한 값과 다릅니다", wall(pin)); say("REFUSED NB-242 changed rule")
    assert "34501" in paste("NB-242", 3, "RULES_SHA256 ", wall("read")).split("PORTS " + PORTS, 1)[1]; say("OK NB-242 shows the blocking rule")
    root("iptables", "-D", *rule); paste("NB-242", 0, "PC1_FIREWALL_OK " + pin, wall(pin)); say("OK NB-242 same rules again")
    before = root("iptables-save", "-t", "filter").splitlines()[2:-2]
    # The packages
    paste("NB-243", 2, "아직 없는 프로그램: age age-keygen"); say("REFUSED NB-243 before install")
    root("apt-get", "update", "-qq"); root("apt-get", "install", "-qq", "-y", "age", "python3.12-venv", env=dict(os.environ, DEBIAN_FRONTEND="noninteractive"))
    paste("NB-243", 0, "PC1_TOOLS_READY"); say("OK NB-243 after install")
    read("after install", n15="OK"); read("again, but nothing was placed", "again", n15="OK", n19="DIFF")
    ours.mkdir(); ours.chmod(0o755); read("again, our folder is there", "again", n15="OK", n19="PLACED"); read("again, a row is lost", "again", ssh="sed '/^R|19|/d'")
    ours.chmod(0o775); read("again, others may write our folder", "again", n15="OK", n19="DIFF"); ours.chmod(0o755); shutil.chown(ours, USER); read("again, somebody else's folder", "again", n15="OK", n19="DIFF"); ours.rmdir()
    ours.symlink_to("/srv"); read("again, a link in its place", "again", n15="OK", n19="DIFF"); ours.unlink()
    assert before, "filter rules"
FAILED = []
if __name__ == "__main__":
    try: main()
    except BaseException as e:
        say("STOP", type(e).__name__, *(f"{Path(f.filename).name}:{f.lineno}" for f in traceback.extract_tb(e.__traceback__)))
        if isinstance(e, sp.CalledProcessError): say("COMMAND", Path(e.cmd[0]).name, e.returncode)
        sys.exit(1)
    if FAILED: say("FAILED", FAILED); sys.exit(1)
    say("PC1_BLOCKS_PASS")
