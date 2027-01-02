"""NB-248 pasted into a root terminal of a disposable Ubuntu with its own systemd, Docker and SSH. Runs inside that machine."""
import os, re, subprocess as sp, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); import terminal
assert os.environ["TRIAL"] == "disposable" and os.geteuid() == 0
sh = lambda s, ok=True: sp.run(["bash", "-c", s], capture_output=True, text=True, check=ok).stdout.strip()
say = lambda *a: print(*a, flush=True)
SRC = Path("/etc/apt/sources.list.d/ubuntu.sources"); KEYS = Path("/usr/share/keyrings/ubuntu-archive-keyring.gpg")
TOOL = "/root/field/pc1_additions.py"
PY="python%d.%d"%sys.version_info[:2]
ALL="age age-keygen "+PY+"-venv"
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
    assert "R|11|OK|" in out and "python="+PY in out,out[:230]
    row = re.search(r"(?m)^R\|15\|(\w+)\|(.*)$", out); assert row[1] == want, row[0]
    return re.search(r"to install:(.*?) not needed", row[2])[1].strip()
def tools(good):
    r = sp.run(["runuser", "-u", "pc1user", "--", "bash"], input=terminal.BLOCKS["NB-243"]["text"], capture_output=True, text=True)
    assert ("PC1_TOOLS_READY" in r.stdout) == good == (r.returncode == 0), r.stdout + r.stderr

for _ in range(80):
    if sp.run("docker info >/dev/null 2>&1 && systemctl -q is-active ssh",shell=True).returncode==0:break
    time.sleep(1)
else: raise AssertionError("startup")
print("DISTRO",PY,flush=True)
need=first_read("INSTALL")
assert need==ALL,need
tools(False)
print("PC1_READ_OK",flush=True)
code,out=paste(need,"preview")
assert code==0,out[-850:]
pin=re.search(r"(?m)^CHECK_ADDITIONS pc1 ([0-9a-f]{64})$",out)[1]
code,out=paste(need,"0"*64)
assert code and "not the approved one" in out,out[-800:]
code,out=paste(need,pin)
assert code==0 and "ADDITIONS_INSTALLED pc1 "+pin in out,out[-850:]
tools(True)
assert first_read("OK")==""
code,out=paste("-","preview")
assert code==0 and "NO_ADDITIONS pc1" in out,out[-600:]
print("PC1_ADDITIONS_OK",flush=True)
import again
again.place()
print("VENV_BIN",sorted(x.name for x in Path("/opt/saintvision/venv/bin").iterdir()),flush=True)
again.placed("make",0,"TOOLS_SHA256 ")
key=again.sha(again.KEEP)
again.placed(key,0,"PC1_PLACED_OK "+key)
again.placed("0"*64,1,"준비일에 승인한 목록과 다릅니다")
print("PC1_PLACED_BOTH_OK",PY,flush=True)
release=Path("/etc/os-release")
release.unlink()
release.write_text("ID=ubuntu\nVERSION_ID=25.10\nVERSION_CODENAME=questing\n")
tools(False)
code,out=paste("-","preview")
assert code and "unsupported PC1 OS" in out
again.placed(key,1,"배포판과 Python")
print("PC1_UNKNOWN_DENIED",flush=True)
