"""The owner's Windows commands on a disposable Windows with a real console and a real ssh.exe and sshd."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time

from winpty import PtyProcess

H, KEYS, PD = Path.home(), Path("C:/keys"), Path(os.environ["ProgramData"]) / "ssh"
S, BIN = H / "SvSsh", Path(os.environ["SystemRoot"]) / "System32/OpenSSH"
bad = 0


def check(name, passed, detail=""):
    global bad
    bad += not passed
    print("ok  " if passed else "FAIL", name, "" if passed else "| " + str(detail)[-900:], flush=True)


def drive(argv, answers, timeout=90):
    """answers: (regex, text or callable). Each is used once, in order."""
    child, seen = PtyProcess.spawn(argv, dimensions=(50, 220)), []
    def pump():
        try:
            while True:
                seen.append(child.read(4096))
        except EOFError:
            pass
    threading.Thread(target=pump, daemon=True).start()
    text = lambda: re.sub(r"\x1b(\][^\x07]*\x07|\[[0-9;?]*[ -/]*[@-~])", "", "".join(seen))
    at, left, end = 0, list(answers), time.monotonic() + timeout
    while child.isalive() and time.monotonic() < end:
        found = left and re.search(left[0][0], text()[at:])
        if found:
            at += found.end()
            value = left.pop(0)[1]
            time.sleep(0.4)
            child.write((value() if callable(value) else value) + "\r\n")
        time.sleep(0.1)
    alive = child.isalive()
    if alive:
        child.terminate(force=True)
    time.sleep(0.5)
    return None if alive else child.exitstatus, text()


PS = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File"]
code, out = drive([*PS, "pc5\\New-SvSsh.ps1", "-Owner"], [(r"Enter passphrase[^\n]*: ?", ""), (r"same passphrase again: ?", "")])
check("빈 암호는 받지 않음", code not in (0, None) and "SSH KEYS OK" not in out and not (S / "owner").exists(), (code, out))
subprocess.run(["cmd", "/c", "rmdir", "/s", "/q", str(S)], check=True)
code, out = drive([*PS, "pc5\\New-SvSsh.ps1", "-Owner"], [(r"Enter passphrase[^\n]*: ?", "owner phrase"), (r"same passphrase again: ?", "owner phrase")])
check("열쇠 세 개를 만듦", code == 0 and "SSH KEYS OK" in out and {p.name for p in S.iterdir()} == {n + e for n in ("relay", "issue", "owner") for e in ("", ".pub")}, (code, out))
acl = subprocess.run(["icacls", str(S / "owner")], capture_output=True, text=True).stdout
check("나만 읽음", not re.search(r"Everyone|Users:|Authenticated|CodexSandbox", acl) and len(re.findall(r":\(", acl)) <= 3, acl)
check("중계 열쇠는 암호 없이 열림", subprocess.run([BIN / "ssh-keygen.exe", "-y", "-P", "", "-f", S / "relay"], capture_output=True).returncode == 0)
code, out = drive([*PS, "pc5\\New-SvSsh.ps1"], [])
check("이미 있으면 바꾸지 않음", code not in (0, None) and "SSH KEYS OK" not in out, (code, out))

(H / ".ssh").mkdir(exist_ok=True)
for path in (H / ".ssh/old", KEYS / "read"):
    subprocess.run([BIN / "ssh-keygen.exe", "-q", "-t", "ed25519", "-N", "", "-f", path], check=True)
put = lambda user, *pubs: (KEYS / user).write_text("".join(p.read_text() for p in pubs))
put("sv-read", KEYS / "read.pub"), put("sv-relay", S / "relay.pub"), put("trial", S / "owner.pub")
host = subprocess.run([BIN / "ssh-keygen.exe", "-lf", PD / "ssh_host_ed25519_key.pub"], capture_output=True, text=True).stdout.split()[1]
listing = Path("C:/keys/list.json")
slots = ("node2", "127.0.0.2", False), ("node3", "127.0.0.3", True), ("node4", "127.0.0.4", True), ("node1", "127.0.0.1", True)
listing.write_text(json.dumps([dict(slot=s, host=a, user="trial", owner=o) for s, a, o in slots]))
T = [*PS, "pc5\\Test-NewLogin.ps1", "-List", str(listing), "-ReadKey", str(KEYS / "read")]
ready, finger, cut, phrase = r"\[node\d\][^\n]*Enter: ?", r"8글자: ?", r"LATER: ?", r"passphrase for key[^\n]*: ?"
TRUST = H / "SaintVisionIssuance"
code, out = drive(T, [])
check("이 PC의 키 폴더가 없으면 시작하지 않음", code not in (0, None) and "키부터 만드세요" in out and not (S / "known_hosts").exists(), (code, out))
TRUST.mkdir()
code, out = drive(T, [(ready, ""), (finger, "AAAAAAAA")])
check("접속 지문이 다르면 아무것도 믿지 않음", code not in (0, None) and not (S / "known_hosts").exists(), (code, out))
code, out = drive(T, [(ready, ""), (finger, host[-8:]), (cut, ""), (ready, ""), (finger, host[-8:]), (phrase, "owner phrase"), (cut, ""), (phrase, "owner phrase"),
                      (ready, ""), (finger, host[-8:]), (phrase, "owner phrase"), (cut, "LATER"),
                      (ready, ""), (finger, host[-8:]), (phrase, "owner phrase"), (cut, lambda: put("trial", S / "owner.pub", H / ".ssh/old.pub") and "")], 180)
check("PC를 차례로 확인함", "[node2] LOGIN CHECK OK" in out and "[node3] LOGIN CHECK OK" in out and "[node4] NEW LOGIN OK" in out and "[node4] LOGIN CHECK OK" not in out, (code, out))
check("옛 열쇠가 아직 되면 그 PC에서 멈춤", code not in (0, None) and "[node1] NEW LOGIN OK" in out and "[node1] LOGIN CHECK OK" not in out, (code, out))
put("trial", S / "owner.pub")
code, out = drive([*T, "-Start", "node1"], [(ready, ""), (phrase, "owner phrase"), (cut, ""), (phrase, "owner phrase")])
check("남은 PC부터 이어감", code == 0 and "[node1] LOGIN CHECK OK" in out and "ALL LOGIN CHECKS DONE" in out, (code, out))

real = (PD / "ssh_host_ed25519_key.pub").read_text().split()[:2]
check("자리마다 한 줄짜리 지문 파일", all((TRUST / f"node{i}.known").exists() and not (S / f"node{i}.known").exists() and (TRUST / f"node{i}.known").read_text() == f"node{i} " + " ".join(real) + "\n" for i in (1, 2, 3, 4)))

tables = {n: TRUST / n for n in ("relay-hosts.json", "hosts.json", "issuance-transfer.json")}
was = {n: p.read_bytes() for n, p in tables.items()} if all(p.exists() for p in tables.values()) else {}
rows = json.loads(was["hosts.json"]) if was else {}
check("접속표 세 개", "CONNECTION TABLES READY" in out and json.loads(was["relay-hosts.json"]) == dict(hosts=rows) and sorted(rows) == ["node1", "node2", "node3", "node4"]
      and rows["node3"] == dict(host="127.0.0.3", user="sv-relay", port=22, alias="node3", knownHosts=str(TRUST / "node3.known"), identity=str(S / "relay"))
      and json.loads(was["issuance-transfer.json"]) == {s: dict(rows[s], user="sv-issue", identity=str(S / "issue")) for s in ("node2", "node3")}, was)
last = [*T, "-Start", "node1"], [(ready, ""), (phrase, "owner phrase"), (cut, "LATER")]
code, out = drive(*last)
check("다시 해도 접속표는 그대로", code == 0 and {n: p.read_bytes() for n, p in tables.items()} == was, (code, out))
tables["hosts.json"].write_text("{}")
code, out = drive(*last)
check("접속표가 다르면 덮어쓰지 않고 멈춤", code not in (0, None) and "다른 내용이 있습니다" in out and "ALL LOGIN CHECKS DONE" not in out and tables["hosts.json"].read_text() == "{}", (code, out))
tables["hosts.json"].unlink()
listing.write_text(json.dumps([dict(slot=s, host="127.0.0.9" if s == "node2" else a, user="trial", owner=o) for s, a, o in slots]))
code, out = drive(*last)
check("확인하지 않은 주소는 접속표에 넣지 않음", code not in (0, None) and "주소가 접속 지문을 확인한 주소와 다릅니다" in out and not tables["hosts.json"].exists(), (code, out))

# ssh.exe must ask for the passphrase on the console although its input and output are pipes.
probe = ("import sys; sys.path.insert(0, 'pc5'); import copy_backup as c\n"
         "link = c.connect(dict(user='trial', host='127.0.0.1'), 'import sys; sys.stdout.buffer.write(b\\\"[\\\" + sys.stdin.buffer.readline().strip() + b\\\"]\\\" + bytes([10]))')\n"
         "link.stdin.write(b'17\\n'); link.stdin.flush(); print('GOT', c.answer(link, 'x')); link.stdin.close(); print('END', link.wait(20))")
Path("probe.py").write_text(probe.replace('\\"', '"'))
code, out = drive([sys.executable, "probe.py"], [(phrase, "owner phrase")])
check("파이프로 이은 접속에서도 암호를 화면에서 물음", code == 0 and "GOT [17]" in out and "END 0" in out, (code, out))
print("RESULT windows bad", bad)
sys.exit(bool(bad))
