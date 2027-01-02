"""The archive account end to end: its blocks, the real WAL service, a real base backup and the release archive. One machine plays both hosts."""
import os, re, shutil, sys, time
from term import *
ROOT = Path.cwd(); sys.path.insert(0, str(ROOT / "tests"))
import pg_pitr_archive as lab
ME, HOST, TOP = os.environ["USER"], "127.0.0.1", "/mnt/pc4/sv-archive"
BASE, VENV = Path("/srv/field"), "/opt/saintvision/venv/bin/python"
root = lambda *a, **k: sh("sudo", *a, **k)
for d in (BASE, "/opt/saintvision", "/opt/saintvision/venv/bin"): root("install", "-d", "-o", ME, d)
Path(VENV).symlink_to(sys.executable)
sh("git", "clone", "-q", "--no-local", ROOT, "/opt/saintvision/current")
private, work = BASE / "private", BASE / "work"; seen, seenbase, wrong = Path("/mnt/sv-seen-wal"), Path("/mnt/sv-seen-base"), BASE / "seen"
for d in (seen, seenbase): root("install", "-d", "-o", ME, "-m", "700", d)
print(sh("bash", "-c", "sudo sshd -T | grep -i subsystem | cat -A; grep -hE 'mount|@\\{' /etc/apparmor.d/fusermount3 || echo 'no fusermount3 profile'", ok=False).stdout)
for d in (wrong, private, work): d.mkdir(mode=0o700)
place = lab.Place(BASE / "lab"); key = place.base / "restore-pc/key"
# what the account must not reach
for d, o, m in (("/etc/saintvision/founding-node", "0:0", "700"), ("/srv/saintvision-node/node4/config", "0:1000", "750")):
    root("install", "-d", d); root("chown", o, d); root("chmod", m, d); root("bash", "-c", f"umask 077; echo synthetic >{d}/node-key.pem")
known = private / "known"; known.write_text(f"{HOST} " + sh("ssh-keyscan", "-t", "ed25519", HOST).stdout.split(" ", 1)[1])
before = {f: root("cat", f).stdout for f in ("/etc/passwd", "/etc/group")}

pc3, pc4, pc4root, pc3root = Shell("bash", "--norc", "-i"), Shell("bash", "--norc", "-i"), Shell("sudo", "bash", "--norc", "-i"), Shell("sudo", "bash", "--norc", "-i")
sha = lab.run("git", "rev-parse", "HEAD").stdout.strip()
pc3.paste(f"export REPO='/opt/saintvision/current' PYTHON_BIN='{VENV}' PRIVATE='{private}' APPROVED_SHA={sha}")
key3 = lambda step: fill("259a", STEP=step, HOST=HOST, KNOWN=known)
block(pc3, "259a look before make", key3("look"), 2)
config = Path.home() / ".ssh/config"; config.parent.mkdir(mode=0o700, exist_ok=True); config.write_text("Host other.invalid\n  User x"); config.chmod(0o600)
out = block(pc3, "259a make", key3("make"), 0, "ARCHIVE_KEY ssh-ed25519 "); pub = re.search(r"ARCHIVE_KEY (ssh-ed25519 \S+)", out)[1]
check("259a make again gives the same key", pub in block(pc3, "259a repeat", key3("make"), 0, "ARCHIVE_KEY"))
check("the earlier SSH setting is kept", config.read_text().startswith("Host other.invalid\n  User x\n# sv-archive"))
acct = lambda step, **k: fill("259b", **{**dict(STEP=step, TOP=TOP, FROM=HOST, PUB=pub, READER=ME), **k})
block(pc4root, "259b look before make", acct("look"), 2)
block(pc4root, "259b make refused without the answer", acct("make"), 2, "번호가 다릅니다", answers=["no"])
check("nothing was made", sh("getent", "passwd", "sv-archive", ok=False).returncode == 2 and root("test", "!", "-e", TOP).returncode == 0)
block(pc4root, "259b make", acct("make"), 0, "ARCHIVE_ACCOUNT_READY", answers=["sv-archive %N"])
block(pc4root, "259b make twice refused", acct("make"), 2, "이미 있습니다")
block(pc4root, "259b look", acct("look"), 0, "ARCHIVE_ACCOUNT_READY")
block(pc4root, "259b look with another address", acct("look", FROM="127.0.0.9"), 2)
now = {f: root("cat", f).stdout.splitlines() for f in before}
check("no other account or group changed", all([r for r in now[f] if not r.startswith("sv-archive:")] == before[f].splitlines() for f in before))
link = fill("259c", HOST=HOST, TOP=TOP)
block(pc3, "259c", link, 0, "ARCHIVE_LINK_OK")
# the same questions asked with the landlock part taken away must fail: the trial can tell
gate = "/usr/local/libexec/sv-archive-gate"; root("cp", "-p", gate, "/root/gate.good"); root("sed", "-i", "s/^    enclosed(); /    /", gate)
block(pc3, "259c notices a gate that does not enclose", link, 3, "막히지 않았습니다"); block(pc4root, "259b look notices it", acct("look"), 3, "다릅니다"); root("cp", "-p", "/root/gate.good", gate)
root("rm", "-f", *[f"{d}/{n}" for d in ("/tmp", "/var/tmp", "/dev/shm") for n in os.listdir(d) if n.startswith(".sv-probe")], ok=False)

settings = private / "pitr.json"; doc = json.loads(place.path.read_bytes()); doc.update(offsite=str(seen / "wal"), keepDays=14); settings.write_text(json.dumps(doc))
wal = fill("90a", TOP=TOP); connect = fill("90b", CONFIG=settings, FAR_HOST=f"sv-archive@{HOST}", FAR_WAL=TOP + "/wal", SEEN=seen)
block(pc4, "90a", wal, 0, "FAR_WAL_OK")
for what, spoil, mend in (("a docker group", ("usermod", "-aG", "docker", "sv-archive"), ("gpasswd", "-d", "sv-archive", "docker")),
                          ("an open folder", ("chmod", "2770", TOP + "/base"), ("chmod", "2750", TOP + "/base")),
                          ("another reading group", ("chgrp", "daemon", TOP + "/base"), ("bash", "-c", f"chgrp $(id -g {ME}) {TOP}/base; chmod 2750 {TOP}/base")),
                          ("another folder owner", ("chown", ME, TOP + "/wal/wal"), ("chown", "sv-archive", TOP + "/wal/wal")),
                          ("a second key", ("bash", "-c", f"echo '{pub} x' >>/var/lib/sv-archive-login/.ssh/authorized_keys"), ("sed", "-i", "2d", "/var/lib/sv-archive-login/.ssh/authorized_keys"))):
    root(*spoil); block(pc3, "90b refuses with " + what, connect, 2, "예상과 다릅니다")
    got = sh("bash", "-c", f"echo pwd | sftp -q -o BatchMode=yes -b - sv-archive@{HOST}", ok=False); check("SFTP does not open with " + what, got.returncode and "Connection closed" in got.stderr and "Remote working" not in got.stdout, got.stdout + got.stderr)
    got = sh("ssh", "-n", "-o", "BatchMode=yes", f"sv-archive@{HOST}", "list", ok=False); check("nor the list", got.returncode == 126 and "ARCHIVE_REFUSED" in got.stderr and not got.stdout, got.stdout + got.stderr); root(*mend)
block(pc3, "90b refuses a folder outside /mnt", fill("90b", CONFIG=settings, FAR_HOST=f"sv-archive@{HOST}", FAR_WAL=TOP + "/wal", SEEN=wrong), 2, "offsite가 SEEN")
tried = sh("sshfs", "-o", "BatchMode=yes", f"sv-archive@{HOST}:{TOP}/wal", wrong, ok=False); print("sshfs under /srv:", tried.returncode, tried.stderr.strip()[-200:]); sh("fusermount3", "-u", wrong, ok=False)
print(root("bash", "-c", "dmesg | grep -i 'apparmor.*fusermount3' | tail -2", ok=False).stdout[-500:])
check("nothing was installed on PC3", not Path("/etc/saintvision/pitr.json").exists())
block(pc3, "90b", connect, 0, "OFFSITE_READY")
if bad: print(root("journalctl", "-u", "sv-pitr-offsite.service", "-n", "8", "--no-pager", ok=False).stdout[-1200:])
def off(): root("systemctl", "disable", "--now", "sv-pitr-offsite.service"); lab.wait("disconnect", lambda: not seen.is_mount(), 20)
off(); block(pc3, "90b again", connect, 0, "OFFSITE_READY")
block(pc3, "92", fill("92", CONTAINER=lab.CONTAINER, RESTART="no"), 0, "ENABLE_DONE", answers=[lab.CONTAINER + " %N"])
place.compose("up", "-d", "--pull=never", "--no-deps", "--force-recreate", "postgres"); lab.answering()
block(pc3, "93", B["93"], 0, "ARCHIVING_OK", limit=430)
state = fill("94", FAR_HOST=f"sv-archive@{HOST}", TOP=TOP)
block(pc3, "94 with another TOP", fill("94", FAR_HOST=f"sv-archive@{HOST}", TOP=TOP + "2"), 2, "BASE_COPY_UNREAD")
block(pc3, "94 before the first base backup", state, 1, "BASE_COPIES 0 / 0", absent="NO_ALARM\n")

name = "base-trial.tar.age"; domains = private / "map.json"
domains.write_text(json.dumps({"schemaVersion": "inv-off-site-failure-domains:2", "domains": [
    {"id": "control-server", "mounts": [{"locationPrefix": "control-server/base/", "readRoot": str(place.bases)}]},
    {"id": "restore-host", "mounts": [{"locationPrefix": "restore-host/base/", "readRoot": str(seenbase)}]}]}))
out = block(pc3, "82a", fill("82a", TENANT=lab.TENANT, ACTOR=place.user, CONTAINER=lab.CONTAINER, RECIPIENT=place.recipient, WORK=work, KEEP=place.bases, NAME=name), 0, "BASE_BACKUP_OK", answers=[lab.DSN])
_, backup, digest, plain = re.search(r"NAME='([^']+)' BACKUP='([^']+)' SHA256='([^']+)' PLAIN_SHA256='([^']+)'", out).groups()
block(pc3, "94 before the copy is sent", state, 1, "BASE_COPY_MISSING " + name)
move = fill("82b", NAME=name, BACKUP=backup, SHA256=digest, TENANT=lab.TENANT, ACTOR=place.user, KEEP=place.bases, MAP=domains, FAR_HOST=f"sv-archive@{HOST}", FAR=TOP + "/base", SEEN=seenbase)
there = f"{TOP}/base/{name}"; asarch = lambda text: root("-u", "sv-archive", "bash", "-c", text)
asarch(f"echo other >{there}"); block(pc3, "82b keeps another file of that name", move, 1, "FAILED"); check("and did not touch it", root("cat", there).stdout == "other\n" and not seenbase.is_mount()); asarch(f"rm {there}")
asarch(f"echo half >{there}.partial"); block(pc3, "82b after a cut transfer", move, 0, "OFFSITE_OK", answers=[lab.DSN])
check("one copy, readable for the everyday account", sorted(root("ls", TOP + "/base").stdout.split()) == [name] and sh("sha256sum", there).stdout.startswith(digest))
def cut():
    if not root("test", "-s", there + ".partial", ok=False).returncode: sh("pkill", "-9", "-x", "sshfs"); return True
asarch(f"rm {there}"); big = place.bases / name
block(pc3, "94 notices the lost copy", state, 1, "BASE_COPY_MISSING " + name)
block(pc3, "82b brings it back", move, 0, "OFFSITE_OK", answers=[lab.DSN])
out = block(pc3, "94 all there", state, 0, "NO_ALARM"); check("94 counts the copy", "BASE_COPIES 1 / 1" in out)
block(pc4, "82c", fill("82c", NAME=name, SHA256=digest, PLAIN_SHA256=plain, FAR=TOP + "/base", KEY=key, OPEN=BASE / "opened", IMAGE=place.image, AFTER="delete"), 0, "OPEN_OK")
sent = sorted(n for n in root("ls", TOP + "/wal/wal").stdout.split() if n.endswith(".age")); check("WAL arrived", bool(sent))
root("rm", f"{TOP}/wal/wal/{sent[0]}"); time.sleep(75); check("a lost WAL copy is sent again by the timer", not root("test", "-s", f"{TOP}/wal/wal/{sent[0]}", ok=False).returncode)
block(pc4root, "259b read", acct("read"), 0, "ARCHIVE_READABLE")
lab.run(VENV, "-B", "/opt/saintvision/current/tools/pitr_archive.py", "unpack", "--source", TOP + "/wal/wal", "--identity", key, "--out", BASE / "unpacked")
kept = {p.name: p.read_bytes() for p in (place.base / "wal").iterdir() if re.fullmatch("[0-9A-F]{24}", p.name)}
check("the everyday account decrypts the same WAL", bool(kept) and all((BASE / "unpacked" / n).read_bytes() == raw for n, raw in kept.items() if n + ".gz.age" in sent))

# the release archive: PC3 root -> the account's folder -> PC4 root
root("install", "-d", "-m", "700", "/root/D", "/root/store"); root("bash", "-c", f"head -c 60000000 /dev/urandom | age -r {place.recipient} -o /root/D/release.tar.age; chmod 600 /root/D/release.tar.age; cp {key} /root/identity; chmod 600 /root/identity")
pin = root("sha256sum", "/root/D/release.tar.age").stdout.split()[0]; where = f"{TOP}/release/release-{pin[:16]}.tar.age"
send = fill("259d", D="/root/D", PIN=pin, KEEPER=ME, HOST=HOST, TOP=TOP); take = fill("36take", FROM=where, STORE="/root/store", IDENTITY="/root/identity", PIN=pin)
block(pc3root, "259d wrong hash", fill("259d", D="/root/D", PIN="0" * 64, KEEPER=ME, HOST=HOST, TOP=TOP), 2)
def cut_release():
    if not root("test", "-s", where + ".partial", ok=False).returncode: sh("pkill", "-9", "-f", "sshfs.*release", ok=False); return True
block(pc3root, "259d cut in the middle", send, pc3root and 1, during=cut_release) if os.environ.get("CUT") else None
block(pc3root, "259d", send, 0, "RELEASE_SENT " + where); block(pc3root, "259d again", send, 0, "RELEASE_SENT")
check("nothing stays connected or behind in the home", not list(Path.home().glob(".sv-release.*")))
asarch(f"mv {where} {where}.x; ln -s /etc/shadow {where}"); block(pc4root, "the custodian does not follow a link", take, 1); asarch(f"rm {where}; mv {where}.x {where}; ln {where} {where}.y")
block(pc4root, "nor take a file with a second name", take, 1, "보통 파일이 아닙니다"); asarch(f"rm {where}.y; cp {where} {where}.ok; echo x >>{where}")
block(pc4root, "nor a changed file", take, 1, "해시가 다릅니다"); asarch(f"mv {where}.ok {where}")
step = '            need(ctypes.CDLL(None, use_errno=True).renameat2('; assert take.count(step) == 1; die = "            os.kill(os.getpid(), 9)\n"; line = next(r for r in take.splitlines(True) if r.startswith(step)); names = lambda: root("ls", "-A", "/root/store").stdout.split()
block(pc4root, "cut just before the kept copy gets its name", take.replace(line, die + line), 137); check("only a part is there, and the sent copy", len(names()) == 1 and names()[0].startswith("release.tar.age.part-") and root("sha256sum", where).stdout.startswith(pin), names())
left = names()[0]; taken = f"/root/store/{left}"
root("bash", "-c", "echo other >/root/store/release.tar.age; chmod 600 /root/store/release.tar.age"); block(pc4root, "never over another kept file", take, 1, "해시가 다릅니다"); check("the other file and the sent copy stay", root("cat", "/root/store/release.tar.age").stdout == "other\n" and root("sha256sum", where).stdout.startswith(pin)); root("rm", "/root/store/release.tar.age", taken)
race = '            open("/root/store/release.tar.age", "xb").close()\n'; block(pc4root, "nor over one that appears meanwhile", take.replace(line, race + line), 1, "이름을 주지 못했습니다"); check("that one is untouched and no part is left", names() == ["release.tar.age"] and root("stat", "-c", "%s", "/root/store/release.tar.age").stdout == "0\n" and root("sha256sum", where).stdout.startswith(pin), names()); root("rm", "/root/store/release.tar.age")
block(pc4root, "cut just after it", take.replace(line, line + die), 137); check("one kept copy with one name, and the sent copy", names() == ["release.tar.age"] and root("stat", "-c", "%h", "/root/store/release.tar.age").stdout == "1\n" and root("sha256sum", where).stdout.startswith(pin), names())
flush = "    os.fsync(s)  # every time"; assert take.count(flush) == 1
block(pc4root, "the folder cannot be flushed on the way back in", take.replace(flush, "    raise OSError(5, 'trial')  # every time"), 1); check("the sent copy and the kept one stay", names() == ["release.tar.age"] and root("sha256sum", where).stdout.startswith(pin), names())
block(pc4root, "it goes on from there", take, 0, pin); check("and then clears the sent copy", root("ls", TOP + "/release").stdout == "")
again = lambda what: (root("rm", "/root/store/release.tar.age"), block(pc3root, what, send, 0, "RELEASE_SENT"))
again("259d sends it once more"); block(pc4root, "cut just before the name again", take.replace(line, die + line), 137); part = names()
block(pc4root, "it goes on with that part still there", take, 0, pin); check("kept, cleared, and the part only named", len(part) == 1 and names() == ["release.tar.age", *part] and root("ls", TOP + "/release").stdout == "", names()); root("rm", "/root/store/" + part[0])
again("259d sends it a third time")
root("bash", "-c", "echo mine >/root/store/release.tar.age.part-old; cp -p /root/identity /root/identity.ok; age-keygen 2>/dev/null >/root/identity")
block(pc4root, "the custodian cannot open it", take, 1); check("then the sent copy stays", root("sha256sum", where).stdout.startswith(pin)); root("cp", "-p", "/root/identity.ok", "/root/identity")
asarch(f"mv {where} {where}.ok; echo other >{where}"); block(pc4root, "a kept copy and another sent one", take, 1, "지우지 않았습니다"); check("the other one stays", root("cat", where).stdout == "other\n"); asarch(f"mv {where}.ok {where}")
root("chmod", "644", "/root/store/release.tar.age"); block(pc4root, "a kept copy open to others", take, 1, "권한이 다릅니다"); check("then too", root("sha256sum", where).stdout.startswith(pin)); root("chmod", "600", "/root/store/release.tar.age")
block(pc4root, "another folder than the account's", fill("36take", FROM=where.replace(TOP, "/mnt/pc4/other"), STORE="/root/store", IDENTITY="/root/identity", PIN=pin), 2, "보관 폴더가 아닙니다")
block(pc4root, "the custodian takes it", take, 0, pin); block(pc4root, "and again", take, 0, pin); check("a part it did not make stays", root("cat", "/root/store/release.tar.age.part-old").stdout == "mine\n"); root("rm", "/root/store/release.tar.age.part-old")
check("only the custodian's copy is left", root("ls", TOP + "/release").stdout == "" and root("ls", "-A", "/root/store").stdout.split() == ["release.tar.age"])

asarch(f"ln -s /root/identity {TOP}/base/trap"); block(pc4root, "259b undo", acct("undo"), 0, "ARCHIVE_ACCOUNT_REMOVED", answers=["sv-archive %N"]); owners = set(root("find", TOP, "-printf", "%U\n").stdout.split())
check("the records stay and belong to root", owners == {"0"} and not root("test", "-s", there, ok=False).returncode and root("stat", "-c", "%U", "/root/identity").stdout == "root\n", owners)
check("passwd and group are as before", all(root("cat", f).stdout == before[f] for f in before))
block(pc3, "259c after undo", link, 3); off(); block(pc3, "259a discard", key3("discard"), 0, "ARCHIVE_KEY_REMOVED")
check("the PC3 account is as before", config.read_text() == "Host other.invalid\n  User x\n" and not list(config.parent.glob("sv-archive*")))
done("ARCHIVE_TRIAL")
