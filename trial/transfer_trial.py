"""The backup copy for S4 and S8, and the removal of the export key. The machine is PC3 and PC5, a container is PC4."""
import hashlib, os, pwd, signal
from term import *
root = lambda *a, **k: sh("sudo", *a, **k); on4 = lambda text, user="keeper", **k: sh("docker", "exec", "-u", user, "pc4", "bash", "-c", text, **k)
IP = sh("docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", "pc4").stdout.strip()
print(sh("getfacl", "-p", "/home").stdout, flush=True); root("setfacl", "-b", "-k", "/home")  # the runner image gives /home a default ACL, a real PC does not
for u in ("owner3", "export3"): root("adduser", "--quiet", "--disabled-password", "--gecos", "", u)
def backup(name, stage, size):
    top = f"/root/b/{name}"; doc = f"import hashlib,json,os;os.umask(0o77);os.makedirs('{top}');raw=os.urandom({size});open('{top}/snapshot.dump','wb').write(raw);open('{top}/manifest.json','w').write(json.dumps(dict(archiveSha256=hashlib.sha256(raw).hexdigest(),archiveBytes=len(raw))))"
    root("python3", "-c", doc); root("chmod", "700", "/root/b", top); root("sync"); return top, root("sha256sum", top + "/manifest.json").stdout.split()[0], root("sha256sum", top + "/snapshot.dump").stdout.split()[0]
def answer(pin, archive, stage, **k):
    return json.dumps({"manifestSha256": pin, "archiveSha256": archive, "revision": {"S4": "0074_device_withdrawal", "S8": "0091_single_operator_approval"}[stage], "rebind": stage == "S8", "network": "none",
                       **{n: True for n in ("pinConfirmed", "contentMatched", "databasePropertiesMatched", "rowCountsMatched", "ownerAclMatched", "sequencesMatched", "removed")}, **k})
r3, e3 = Shell("sudo", "bash", "--norc", "-i"), Shell("sudo", "-u", "export3", "-H", "bash", "--norc", "-i")
k4, root4 = Shell("docker", "exec", "-it", "-u", "keeper", "-w", "/home/keeper", "-e", "HOME=/home/keeper", "-e", "LC_ALL=C.UTF-8", "pc4", "bash", "--norc", "-i"), None
home = pwd.getpwnam("owner3").pw_dir; top = home + "/sv-pc4-copy"; root("chmod", "755", home)
src, pin, arch = backup("one", "S4", 40_000_000)
a = lambda step, **k: fill("257a", **{**dict(STEP=step, STAGE="S4", SRC=src, PIN=pin, OWNER="owner3"), **k}); sure = ["S4-" + pin[:16] + " %N"]; copy = f"{top}/S4-{pin[:16]}"
untouched = lambda: root("bash", "-c", f"ls -lnA --time-style=full-iso {src}; sha256sum {src}/*").stdout; first = untouched()
block(r3, "257a look first", a("look"), 0, "NEXT make"); block(r3, "257a wrong hash", a("make", PIN="0" * 64), 1, "적은 값과 다릅니다"); block(r3, "257a done without a copy", a("done"), 1)
root("-u", "owner3", "ln", "-s", "/root/b", top); block(r3, "257a does not follow a link", a("make"), 1); check("nothing went through the link", root("ls", "/root/b").stdout == "one\n"); root("rm", top)
root("rm", "-f", f"/root/sv-pc4-copy/S4-{pin[:16]}.json"); root("-u", "owner3", "mkdir", "-p", "-m", "700", copy); block(r3, "257a does not use a folder that is there", a("make"), 1, "이미 있습니다"); root("rm", "-r", top)
root("mount", "-t", "tmpfs", "-o", f"size=900m,mode=755,uid={pwd.getpwnam('owner3').pw_uid}", "tmpfs", home); block(r3, "257a does not start without room", a("make"), 1, "디스크가 모자랍니다"); check("and made nothing", root("ls", "-A", home).stdout == ""); root("umount", home)
root("ln", f"{src}/snapshot.dump", "/root/b/second"); block(r3, "257a refuses an original with a second name", a("make"), 1); root("rm", "/root/b/second")
def stop():
    got = root("bash", "-c", f"stat -c %s {copy}/snapshot.dump", ok=False)
    if got.returncode == 0 and 0 < int(got.stdout) : root("pkill", "-KILL", "-f", "^/usr/bin/python3 -I -B -c", ok=False); return True
big, bigpin, _ = backup("big", "S4", 900_000_000); save = (src, pin, copy); copy = f"{top}/S4-{bigpin[:16]}"
block(r3, "257a killed while copying", a("make", SRC=big, PIN=bigpin), 137, during=stop); src, pin, copy = save
b = lambda step: a(step, SRC=big, PIN=bigpin)
block(r3, "257a look says how to go on", b("look"), 0, "NEXT clear"); block(r3, "257a make refused", b("make"), 1, "clear로"); block(r3, "257a clear", b("clear"), 0, "PC3_COPY_REMOVED", answers=["S4-" + bigpin[:16] + " %N"]); check("nothing is left of it", root("test", "!", "-e", top).returncode == 0)
block(r3, "257a make after clear", b("make"), 0, "PC4_COPY_READY"); root("-u", "owner3", "touch", f"{top}/S4-{bigpin[:16]}/mine"); block(r3, "257a clear leaves an unknown file", b("clear"), 1, "모르는 파일", answers=["S4-" + bigpin[:16] + " %N"])
root("rm", f"{top}/S4-{bigpin[:16]}/mine"); root("-u", "owner3", "bash", "-c", f"printf x | dd of={top}/S4-{bigpin[:16]}/snapshot.dump conv=notrunc status=none"); block(r3, "257a clear leaves a changed copy", b("clear"), 1, "이번에 만든 사본이 아닙니다", answers=["S4-" + bigpin[:16] + " %N"]); root("rm", "-r", top)
check("the record then has no copy", "없음" in block(r3, "257a look", b("look"), 0)); root("-u", "owner3", "mkdir", "-m", "700", top); block(r3, "257a clear goes on after that", b("clear"), 0, "PC3_COPY_REMOVED", answers=["S4-" + bigpin[:16] + " %N"])

block(r3, "257a make", a("make"), 0, "PC4_COPY_READY " + copy); block(r3, "257a make twice", a("make"), 1, "이미 있습니다")
check("the copy is the user's alone", root("stat", "-c", "%U %a", copy, copy + "/manifest.json", copy + "/snapshot.dump").stdout == "owner3 700\nowner3 600\nowner3 600\n")
# the user's real transfer from PC5
pc5 = Path(os.environ["RUNNER_TEMP"]) / "pc5"; (pc5 / "SvSsh").mkdir(parents=True, mode=0o700); phrase = "trial " + os.urandom(6).hex()
sh("ssh-keygen", "-q", "-t", "ed25519", "-N", phrase, "-f", pc5 / "SvSsh/owner"); pub = (pc5 / "SvSsh/owner.pub").read_text().strip()
root("bash", "-c", f"install -d -o owner3 -g owner3 -m 700 {home}/.ssh; echo '{pub}' >{home}/.ssh/authorized_keys; chown owner3:owner3 {home}/.ssh/authorized_keys"); on4(f"mkdir -m 700 ~/.ssh ~/saintvision-share; echo '{pub}' >~/.ssh/authorized_keys; chmod 600 ~/.ssh/authorized_keys")
(pc5 / "SvSsh/known_hosts").write_text("".join(f"{h} " + sh("ssh-keyscan", "-t", "ed25519", h).stdout.split(" ", 1)[1] for h in ("127.0.0.1", IP)))
listing = pc5 / "sites.json"; listing.write_text(json.dumps([dict(slot="node3", host="127.0.0.1", user="owner3", owner=True), dict(slot="node4", host=IP, user="keeper", owner=True)]))
import pty, select
def copied(folder, when=None, kill=False):
    pid, fd = pty.fork()
    if not pid: os.environ.update(HOME=str(pc5), PYTHONIOENCODING="utf-8"); os.execv("/usr/bin/python3", ["python3", "-B", str(HERE / "copy_backup.py"), str(listing), folder])
    got, pos, end = "", 0, time.time() + 120
    while time.time() < end:
        if select.select([fd], [], [], .3)[0]:
            try: got += os.read(fd, 65536).decode("utf-8", "replace")
            except OSError: break
        if re.search(r"passphrase for key .*: $", got[pos:]): os.write(fd, (phrase + "\n").encode()); pos = len(got)
        if kill and on4("stat -c %s ~/saintvision-share/pc4-check.*/copy/snapshot.dump", ok=False).stdout.strip() not in ("", "0"): os.kill(pid, 9); kill = False
        if when and "COPIED" in got: when(); when = None
    return os.waitpid(pid, 0)[1], got
wait4 = lambda n: on4(f"cd ~/saintvision-share; mkdir -m 700 pc4-check.{n}; mkdir -m 700 pc4-check.{n}/copy; cd pc4-check.{n}; echo t >verify.tar; echo t >pc4_restore.py")
wait4("aaaaaaaa"); code, got = copied(src); check("copy_backup.py refuses root's own folder (L3)", code and ("PermissionError" in got or "not a backup folder" in got), got)
print(root("bash", "-c", f"journalctl -u ssh -n 15 --no-pager -o cat; namei -l {home}/.ssh/authorized_keys; passwd -S owner3; sshd -T | grep -E '^(allow|deny|authorizedkeys|strict|usepam)'", ok=False).stdout, flush=True)
d = lambda step, n: fill("257d", STEP=step, WORK=f"/home/keeper/saintvision-share/pc4-check.{n}")
root("mkdir", "-p", "/root/sv-trial"); code = block(r3, "257a big copy again", b("make"), 0, "PC4_COPY_READY"); code, got = copied(f"{top}/S4-{bigpin[:16]}", kill=True); check("a transfer killed on the way", code == 9, got)
time.sleep(3); block(k4, "257d look", d("look", "aaaaaaaa"), 0, "PC4_COPY_PRESENT"); on4("echo pc4-verify-0 >/tmp/docker-left"); block(k4, "257d waits for a restore that runs", d("clear", "aaaaaaaa"), 3, "복원이 도는 중"); on4("rm /tmp/docker-left; touch /tmp/docker-dead"); block(k4, "257d stops when docker ps cannot be read", d("clear", "aaaaaaaa"), 3, "Docker를 읽지 못했습니다"); on4("rm /tmp/docker-dead; touch /tmp/grep-dead"); block(k4, "257d stops when the check itself fails", d("clear", "aaaaaaaa"), 3, "가려내지 못했습니다"); on4("rm /tmp/grep-dead")
late = lambda what, text, code, mark, undo: (block(k4, "257d " + what, d("clear", "aaaaaaaa"), code, mark, answers=["aaaaaaaa %N"], ask=lambda: on4("cd ~/saintvision-share/pc4-check.aaaaaaaa; " + text)), check("and kept the copy", "snapshot.dump" in on4("ls ~/saintvision-share/pc4-check.aaaaaaaa/copy").stdout), on4("cd ~/saintvision-share/pc4-check.aaaaaaaa; " + undo))
late("a result that comes while it asks", "echo x >pc4-restore.json", 2, "복원 결과가 있습니다", "rm pc4-restore.json"); late("a copy that changes while it asks", "echo x >>copy/snapshot.dump", 3, "폴더가 바뀌었습니다", "true"); late("a file it does not know", "echo x >copy/mine", 2, "모르는 파일", "rm copy/mine"); late("a restore that starts while it asks", "echo pc4-verify-1 >/tmp/docker-left", 3, "복원이 도는 중", "rm /tmp/docker-left")
block(k4, "257d clear", d("clear", "aaaaaaaa"), 0, "PC4_COPY_REMOVED", answers=["aaaaaaaa %N"]); block(k4, "257d again", d("clear", "aaaaaaaa"), 0, "PC4_COPY_ABSENT"); block(r3, "257a clear the big copy", b("clear"), 0, "PC3_COPY_REMOVED", answers=["S4-" + bigpin[:16] + " %N"])
wait4("bbbbbbbb"); W = "~/saintvision-share/pc4-check.bbbbbbbb"
code, got = copied(copy, when=lambda: on4(f"umask 077; cat >{W}/r <<'E'\n{answer(pin, arch, 'S4')}\nE\nmv {W}/r {W}/pc4-restore.json"))
check("the user's transfer and the result", code == 0 and "RESULT RETURNED" in got, got); block(k4, "257d leaves a finished restore alone", d("clear", "bbbbbbbb"), 2, "NB-165"); shown = re.search(r"([0-9a-f]{64})\s*$", got)
block(r3, "257a clear refused when a result is there", a("clear"), 1, "done을", answers=sure); result = copy + ".pc4-restore.json"
root("cp", "-p", result, "/root/good"); root("-u", "owner3", "bash", "-c", f"sed -i 's/\"contentMatched\": true/\"contentMatched\": false/' {result}"); block(r3, "257a done refuses a failed result", a("done"), 1, "통과가 아닙니다"); check("the copy is still there", root("ls", copy).stdout.split() == ["manifest.json", "snapshot.dump"]); root("cp", "-p", "/root/good", result)
out = block(r3, "257a done", a("done"), 0, "PC3_COPY_REMOVED"); check("the hash shown is the returned one", shown and shown[1] in out); block(r3, "257a done again", a("done"), 0, "PC3_COPY_REMOVED"); block(r3, "257a look at the end", a("look"), 0, "NEXT 없음"); block(r3, "257a make after the end", a("make"), 1, "이미 쓰고 지웠습니다")
check("the user's home is clean and root's originals are untouched", root("test", "!", "-e", top).returncode == 0 and untouched() == first, first + untouched())
src, pin, arch = backup("eight", "S8", 1_000_000); copy = f"{top}/S8-{pin[:16]}"; e = lambda step: a(step, STAGE="S8", SRC=src, PIN=pin)
block(r3, "257a S8 make", e("make"), 0, "PC4_COPY_READY"); put = lambda text: root("-u", "owner3", "bash", "-c", f"umask 077; cat >{copy}.pc4-restore.json", input=text)
put(answer(pin, arch, "S4")); print(root("bash", "-c", f"ls -lanR {top}; id owner3; sudo -u owner3 bash -c umask").stdout, flush=True); block(r3, "257a S8 refuses the S4 revision", e("done"), 1, "통과가 아닙니다"); put(answer(pin, arch, "S8")); kept = f"/root/sv-pc4-copy/S8-{pin[:16]}"
root("bash", "-c", f"cp {copy}.pc4-restore.json {kept}.pc4-restore.json"); root("-u", "owner3", "bash", "-c", f"echo >>{copy}.pc4-restore.json")
block(r3, "257a S8 with another result than the kept one", e("done"), 1, "지우지 않았습니다"); check("nothing was removed", root("ls", top, copy).stdout.split() == [top + ":", f"S8-{pin[:16]}", f"S8-{pin[:16]}.pc4-restore.json", copy + ":", "manifest.json", "snapshot.dump"], root("ls", top, copy).stdout)
put(answer(pin, arch, "S8")); block(r3, "257a S8 done", e("done"), 0, "PC3_COPY_REMOVED"); check("the folder is gone", root("test", "!", "-e", top).returncode == 0)
root("sed", "-i", 's/"phase": "removed"/"phase": "removing"/', kept + ".json"); block(r3, "257a cut after the last removal, before the record", e("look"), 0, "NEXT done"); block(r3, "257a goes on from there", e("done"), 0, "PC3_COPY_REMOVED")
src, pin, arch = backup("nine", "S8", 1_000_000); copy, kept = f"{top}/S8-{pin[:16]}", f"/root/sv-pc4-copy/S8-{pin[:16]}"; e = lambda step: a(step, STAGE="S8", SRC=src, PIN=pin)
block(r3, "257a make for a cut clear", e("make"), 0, "PC4_COPY_READY"); root("sed", "-i", 's/"phase": "copied"/"phase": "removing"/', kept + ".json"); root("rm", "-r", top)
block(r3, "257a clear goes on from there", e("clear"), 0, "PC3_COPY_REMOVED", answers=["S8-" + pin[:16] + " %N"]); check("the originals are still there", root("ls", src).stdout.split() == ["manifest.json", "snapshot.dump"])

# the export key
root("-u", "export3", "-H", "bash", "-c", f"umask 077; mkdir -p ~/.ssh; ssh-keygen -q -t ed25519 -N '' -f ~/.ssh/to-pc4; ssh-keyscan -t ed25519 {IP} >~/.ssh/known4 2>/dev/null; printf 'Host pc4\\n  HostName {IP}\\n  User keeper\\n' >~/.ssh/config")
xpub = root("cat", "/home/export3/.ssh/to-pc4.pub").stdout.strip(); on4(f"printf '%s\\n' '# note' 'from=\"*\" {xpub}' 'ssh-ed25519 AAAAbroken other' >>~/.ssh/authorized_keys")
c = lambda step: fill("257c", STEP=step, P4="pc4", KNOWN="/home/export3/.ssh/known4", KEY="/home/export3/.ssh/to-pc4")
print(root("bash", "-c", "ls -lan /home/export3/.ssh; id export3").stdout, flush=True)
fp = re.search(r"KEY_WORKS (SHA256:\S+)", block(e3, "257c show", c("show"), 0, "KEY_WORKS"))[1]; block(e3, "257c refused is not said while it works", c("refused"), 3, "확인하지 못했습니다"); block(e3, "257c discard neither", c("discard"), 3)
kb = lambda step, mark=fp: fill("257b", STEP=step, FP=mark); block(k4, "257b look", kb("look"), 0, "KEY_LINE 1"); block(k4, "257b another key", kb("remove", "SHA256:" + "A" * 43), 0, "KEY_LINE_ABSENT")
on4(f"mkdir -p /root/.ssh; echo '{xpub}' >/root/.ssh/authorized_keys", "root"); block(k4, "257b finds the key at root too", kb("remove"), 1, "다른 곳에도"); on4("rm /root/.ssh/authorized_keys", "root")
on4(f"mkdir -p /root/sv-access-backup; echo '{xpub}' >/root/sv-access-backup/authorized_keys", "root"); rows = on4("echo mine >~/.ssh/authorized_keys.sv-new; cat ~/.ssh/authorized_keys").stdout
hold = subprocess.Popen(["sudo", "-u", "export3", "-H", "ssh", "-i", "/home/export3/.ssh/to-pc4", "-o", "UserKnownHostsFile=/home/export3/.ssh/known4", "pc4", "sleep 300"], stdin=subprocess.DEVNULL); time.sleep(3)
block(k4, "257b removes the line and waits for the open session", kb("remove"), 3, "KEY_LINE_REMOVED"); root("pkill", "-u", "export3", "ssh", ok=False); hold.wait(20); time.sleep(2)
out = block(k4, "257b after it closed", kb("remove"), 0, "NO_SSH_SESSION"); check("it says that undo brings the key back", "되살아납니다" in out); check("a temporary file it did not make stays", on4("cat ~/.ssh/authorized_keys.sv-new; ls ~/.ssh | grep -c sv-new").stdout == "mine\n1\n")
check("only that line went", on4("cat ~/.ssh/authorized_keys; stat -c %a ~/.ssh/authorized_keys").stdout == "".join(r for r in rows.splitlines(True) if xpub not in r) + "600\n")
sh("docker", "pause", "pc4"); block(e3, "257c a dead network is not a refusal", c("refused"), 3, limit=60); sh("docker", "unpause", "pc4"); time.sleep(2)
block(e3, "257c refused", c("refused"), 0, "KEY_REFUSED"); block(e3, "257c discard", c("discard"), 0, "KEY_FILES_REMOVED"); check("the key files are gone", root("ls", "/home/export3/.ssh").stdout.split() == ["config", "known4"])
code, got = copied(copy); check("the user's own key still gets in", "waiting WORK folder" in got, got)
done("TRANSFER_TRIAL")
