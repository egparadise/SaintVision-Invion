"""Loses the disk of PC2 or PC5 after a closed renewal, gets its keys back with the field blocks, and signs the next renewal with them.
Hosted only. The keys are made here for this trial. usage: driver.py pc2|pc5|access WINDOWS_ADDRESS
`access` has no keys and no renewal. It only shows early whether the accounts, connections and empty folders of both cases work."""
import hashlib, json, os, re, secrets, subprocess, sys, threading, time
from pathlib import Path

assert os.getenv("GITHUB_ACTIONS") == "true" and os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
sys.path.insert(0, str(Path(__file__).parent))
from window import Window, at, far

LOST, ME = sys.argv[1:]
HERE, BUS, HOME = Path(__file__).parent, Path("C:/bus"), r"C:\Users\pc5"
PY, TRUST = r"C:\Program Files\SV Python\Scripts\python.exe", HOME + r"\SaintVisionIssuance"
doc = json.loads((HERE / "blocks.json").read_text("utf-8"))
TEXT = doc["text"]
for name, value in doc["sources"].items():
    print("SOURCE", value, name)
SLOTS = ("node2", "node3", "node1", "node4")
pw = {n: secrets.token_hex(24) for n in ("bootstrap", "transfer", "root", "issuer", "operator", "enable", "outer2", "outer5", "owner", "owner-new")}
assert len(set(pw.values())) == len(pw)
(BUS / "private/pw.json").write_text(json.dumps(pw))
OWNER = r"passphrase for key[^\n]*?:"
good = 0


class Stop(Exception):
    pass


def hide(text):
    for n, v in pw.items():
        text = text.replace(v, "<" + n + ">")
    return text


def check(name, passed, detail=""):
    global good
    if not passed:
        print("FAIL", name, "|", hide(str(detail))[-3500:], flush=True)
        raise Stop(name)
    good += 1
    print("ok  ", name, flush=True)


def wire(label, limit=3600, **data):
    p = BUS / (label + ".json")
    if data:
        part = p.with_suffix(".part")
        part.write_text(json.dumps(data))
        os.replace(part, p)
        return data
    end = time.time() + limit
    while not p.exists():
        for name, done in ended.items():
            if done:
                raise Stop(f"{name} ended while waiting for {label}")
        if time.time() > end:
            raise Stop("no " + label)
        time.sleep(.5)
    return json.loads(p.read_text())


def fill(name, **values):
    """The block as it stands. Only its blanks are filled, each exactly once."""
    text, left = TEXT[name], set(re.findall(r"(?m)^(?:export )?\$?(\w+) ?= ?'<[^']*>'$", TEXT[name]))
    assert left == set(values), (name, left, set(values))
    for key, value in values.items():
        text, n = re.subn(rf"(?m)^((?:export )?\$?{key} ?= ?)'<[^']*>'$", lambda m: m[1] + "'" + value + "'", text)
        assert n == 1, (name, key)
    return text


T1 = dict(REPO="/opt/saintvision/repo", APPROVED_SHA="825de23c349467ee959921bf426ded0194bdb7a8", PRIVATE="/root")


def linux(slot, *pastes, user="root", ready=True):
    """Pastes into one new shell of that PC. Each is (text, answers). Returns (code, screen) of the last one."""
    rows = [(TEXT["T0"], []), *([(fill("T1", **T1), [])] if user == "root" else [])] if ready else []
    job = dict(slot=slot, user=user, pastes=[dict(text=t, answers=a) for t, a in [*rows, *pastes]])
    raw = far("python3", "-B", "paste_tty.py", data=json.dumps(job).encode())
    try:
        seen = json.loads(raw)
    except ValueError:
        raise Stop("terminal of " + slot + ": " + raw[-1500:])
    for row, one in zip(seen, [*rows, *pastes]):
        if row["rc"] == 124:
            raise Stop("no end on " + slot + ": " + hide(row["out"]))
    return seen[-1]["rc"], seen[-1]["out"]


def paste(slot, name, mark, answers=(), user="root", ready=True, **values):
    rc, out = linux(slot, (fill(name, **values), list(answers)), user=user, ready=ready)
    check(f"{slot} {name} {mark}", rc == 0 and re.search("(?m)^" + mark, out) and "중단" not in out, (rc, out))
    return out


def refuse(slot, name, why, answers=(), user="root", **values):
    rc, out = linux(slot, (fill(name, **values), list(answers)), user=user)
    check(f"{slot} {name} 거절: {why}", rc != 0 and why in out, (rc, out))


def ps(w, name, mark, answers=(), **values):
    out = w.line(fill(name, **values).rstrip("\n").replace("\n", "\r"), answers)
    # The echoed block never holds the mark with its values filled in.
    check(f"PC5 {name} {mark}", mark in out and not out.endswith("TIMEOUT"), out)
    return out


def ps_refuse(w, name, why, answers=(), **values):
    out = w.line(fill(name, **values).rstrip("\n").replace("\n", "\r"), answers)
    check(f"PC5 {name} 거절: {why}", why in out and "_OK " not in out.split(why, 1)[1], out)


def literal(name, **words):
    text = TEXT[name]
    for a, b in words.items():
        text, n = re.subn("<" + a + "[^>]*>", lambda _: b, text)
        assert n == 1, (name, a)
    return text


sha = lambda p: hashlib.sha256(Path(p).read_bytes()).hexdigest().upper()
ended = {}


def start_linux():
    p = subprocess.Popen(["wsl", "-d", "far", "-u", "root", "--cd", "/root/t", "--", "env", "DISPOSABLE_PAIR=synthetic-only", "PATH=/opt/v/bin:/usr/sbin:/usr/bin:/sbin:/bin",
                          "python3", "-B", "-u", "tests/issuance_pair/terminal.py"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    def pump():
        for line in p.stdout:
            print("  [linux]", hide(line.decode("utf-8", "replace").rstrip()), flush=True)
        ended["linux"] = p.wait() != 0 or not (BUS / "finished.json").exists()
    threading.Thread(target=pump, daemon=True).start()


def start_windows():
    def run():
        w = Window()
        w.line("$env:DISPOSABLE_PAIR='synthetic-only'; Set-Location C:\\trial\\repo")
        out = w.line(f"& '{PY}' -B -u tests\\issuance_pair\\terminal.py", timeout=3600)
        for line in out.splitlines()[-120:]:
            print("  [windows]", hide(line), flush=True)
        ended["windows"] = "windows complete" not in out
        w.close()
    threading.Thread(target=run, daemon=True).start()


def sites():
    (BUS / "sites.json").write_text(json.dumps([dict(slot=s, host="172.30.0.1" + s[-1], user="owner", owner=s != "node2") for s in SLOTS]))


def p1(w, phrase):
    out = w.line(literal("P1", **{"New-SvSsh": r"C:\trial\repo\tests\owner_disk\pc5\New-SvSsh.ps1", "승인 해시": sha(HERE / "pc5/New-SvSsh.ps1")}),
                 [(r"Enter passphrase[^\n]*: ?", phrase), (r"same passphrase again: ?", phrase)])
    check("PC5 P1 SSH KEYS OK", "SSH KEYS OK" in out, out)


def a0(w, hosts, asks, last, phrase, owner_twice=False):
    answers = []
    for s in SLOTS:
        answers.append((rf"\[{s}\][^\n]*Enter: ?", ""))
        if s in asks:
            answers.append((r"8글자: ?", hosts[s]["finger"][-8:]))
        if s != "node2":
            answers.append((OWNER, phrase))
        answers.append((r"LATER: ?", last))
        if s != "node2" and owner_twice:
            answers.append((OWNER, phrase))
    out = w.line(literal("A0", **{"Test-NewLogin": r"C:\trial\repo\tests\owner_disk\pc5\Test-NewLogin.ps1", "승인 해시": sha(HERE / "pc5/Test-NewLogin.ps1"),
                                  "접속 목록": r"C:\bus\sites.json", "조회 열쇠": HOME + r"\.ssh\agent-read"}), answers)
    if out.endswith("TIMEOUT"):   # say what hangs, on both sides. The trial still fails below
        print("A0_HUNG windows", subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process -Filter \"name='ssh.exe'\" | ForEach-Object { $_.ProcessId, $_.CreationDate.ToString('HH:mm:ss'), ($_.CommandLine -replace '.*-F none','') -join ' ' }"], capture_output=True, text=True).stdout[-1500:], flush=True)
        for s in SLOTS:
            print("A0_HUNG", s, at(s, "ps -eo pid,ppid,etimes,stat,args | grep -i '[s]sh\\|[s]v-' | tail -15")[-1500:], flush=True)
        now = len(w.text())
        w.send("")
        time.sleep(20)
        print("A0_HUNG after one Enter:", hide(w.text()[now:])[-600:], flush=True)
    check("PC5 A0 CONNECTION TABLES READY", "CONNECTION TABLES READY" in out and "ALL LOGIN CHECKS DONE" in out, out)
    if last == "":
        check("PC5 A0 네 대의 LOGIN CHECK OK", all(f"[{s}] LOGIN CHECK OK" in out for s in SLOTS), out)


def kit5(w):
    w.line(f"New-Item -ItemType Directory '{TRUST}\\product', '{TRUST}\\product\\deploy' | Out-Null; Copy-Item -Recurse C:\\trial\\repo\\tools '{TRUST}\\product\\tools'; Copy-Item -Recurse C:\\trial\\repo\\deploy\\lan '{TRUST}\\product\\deploy\\lan'; Set-Location C:\\trial\\repo\\tests\\owner_disk\\kit")
    ps(w, "kit5", "KIT_READY 6")
    w.line("Set-Location ~")


def kit(slot):
    rc, out = linux(slot, ("cd /root/kit", []), (TEXT["kit"], []), (TEXT["entry"].replace("<PC2는 node2, PC3은 node3>", slot), []), ready=False)
    check(slot + " 보관 도구", rc == 0 and "TRANSFER_ENTRY_READY " + slot in out, out)


def create(*slots):
    out = far("python3", "-B", "hosts.py", "create", ME, *slots)
    check("접속 계정 " + " ".join(slots), "CREATED " in out, out)
    hosts = json.loads(out.split("CREATED ", 1)[1])
    (BUS / "hosts.json").write_text(json.dumps(hosts))
    return hosts


def accounts():
    """With the field's own steps: the tools, the accounts on the four PCs and the connection tables of PC5."""
    w = Window()
    w.line(f"New-Item -ItemType Directory '{TRUST}\\issuance\\sealed', '{TRUST}\\issuance\\rescue' | Out-Null; New-Item -ItemType Directory .ssh -Force | Out-Null")
    w.line("ssh-keygen -q -t ed25519 -N '\"\"' -f .ssh\\agent-old; ssh-keygen -q -t ed25519 -N '\"\"' -f .ssh\\agent-read")
    kit5(w)
    p1(w, pw["owner"])
    w.line("Copy-Item SvSsh\\*.pub, .ssh\\*.pub C:\\bus\\pub; Copy-Item -Recurse SvSsh oldkeys")
    if LOST == "access":
        out = far("bash", "-c", "cd /mnt/c/bus/pub; openssl genpkey -algorithm ed25519 | openssl pkey -pubout -out bootstrap.pub; openssl pkey -pubin -in bootstrap.pub -outform DER | sha256sum | cut -c1-64 >bootstrap.spki-sha256; cat bootstrap.spki-sha256")
        check("서명 없는 공개 열쇠", re.search("^[0-9a-f]{64}$", out.strip()), out)
    else:
        for name, text in wire("pins")["pins"].items():
            if name.startswith("bootstrap"):
                (BUS / "pub" / name).write_bytes(text.encode())
    out = far("python3", "-B", "hosts.py", "up", ME, "node1", "node2", "node3", "node4")
    check("네 대를 켬", "UP" in out, out)
    kit("node2"), kit("node3")
    hosts = create("node1", "node2", "node3", "node4")
    for s in ("node1", "node4"):
        rc, out = linux(s, (TEXT["folder"], []), user="owner", ready=False)
        check(s + " 보관 폴더", "RECOVERY_FOLDER_READY" in out, out)
    sites()
    a0(w, hosts, SLOTS, "LATER", pw["owner"])
    return w, hosts


def custody(tenant, epoch):
    """Before the first renewal: the two sealed copies and the origin."""
    w, hosts = accounts()
    outer = lambda n: [(r"Separate recovery passphrase: ?", pw[n]), (r"Repeat recovery passphrase: ?", pw[n])]
    rc, out = linux("node2", (f"/usr/bin/python3 /opt/saintvision/owner_custody.py seal {tenant}; echo \"종료 코드 $?\"", outer("outer2")))
    check("PC2 봉인", rc == 0 and "Sealed pc2 " in out, out)
    box2 = re.search("Sealed pc2 ([0-9a-f]{64})", out)[1]
    w.line(f"$Py = '{PY}'; Set-Location '{TRUST}'")
    out = w.line(f"& $Py .\\owner_custody.py seal {tenant}", outer("outer5"))
    check("PC5 봉인", "Sealed pc5 " in out, out)
    box5 = re.search("Sealed pc5 ([0-9a-f]{64})", out)[1]
    for role, box in (("pc2", box2), ("pc5", box5)):
        out = w.line(f"& $Py .\\owner_custody.py store {role} {box}", [(r"enter STORE: ?", "STORE"), (OWNER, pw["owner"])])
        check("보관 " + role, f"Stored {role} {box}" in out, out)
    rc, out = linux("node3", (f"python3 /opt/saintvision/owner_custody.py origin {tenant} {epoch} {box2} {box5}", []))
    check("PC3 기점", "New origin" in out, out)
    w.close()
    return hosts, box2, box5


def export(head):
    wrong = dict(head, TIP="0" * 64)
    refuse("node3", "380", "STOP: owner recovery not confirmed", STEP="look", LOST=LOST, **wrong)
    paste("node3", "380", "RECOVERY_HEAD_OK " + head["SEQ"], STEP="look", LOST=LOST, **head)
    out = paste("node3", "380", "RECOVERY_EXPORT_OK " + LOST, [(r"enter EXPORT: ", "EXPORT")], STEP="export", LOST=LOST, **head)
    return re.search("Recovery export ([0-9a-f]{64})", out)[1]


def fetch(w, name, head, phrase, **more):
    values = dict(python=PY, lost=LOST, list=name, receive="-", sequence=head["SEQ"], tip=head["TIP"])
    out = ps(w, "383", "RECOVERY_STEP_OK fetch", [(OWNER, phrase)], **dict(values, step="fetch"))
    return values, re.search(r"Ledger ([0-9a-f]{64}) (\d+) box ([0-9a-f]{64}) (\d+)", out)


def new_pc2(tenant):
    out = far("python3", "-B", "hosts.py", "lose") + far("python3", "-B", "hosts.py", "up", ME, "fresh")
    check("PC2를 잃고 빈 PC2를 켬", "LOST" in out and "UP" in out, out)
    gone = at("node2", "ls -A /var/lib/saintvision-issuance /etc/saintvision 2>&1")
    check("새 PC2에는 키도 기록도 없음", "No such file" in gone and "node-transition" not in gone, gone)
    w = Window()
    ps(w, "381", "OLD_PIN_RETIRED node2", [(r"CHANGED node2 을 적으세요: ?", "CHANGED node2")], slot="node2", address="172.30.0.12")
    ps(w, "381", "OLD_PIN_RETIRED node2", slot="node2", address="172.30.0.12")
    kit("node2")
    hosts = create("node2")
    a0(w, hosts, ("node2",), "LATER", pw["owner"])
    paste("node2", "382a", "RECOVERY_FOLDERS_READY pc2 13", TENANT=tenant)
    paste("node2", "382a", "RECOVERY_FOLDERS_READY pc2 13", TENANT=tenant)
    return w


def lose_pc2(head, tenant):
    w = new_pc2(tenant)
    name = export(head)
    values, got = fetch(w, name, head, pw["owner"])
    check("두 화면의 해시가 같음", got and got[1] == name and got[3] == head["BOX2"], got)
    size = dict(LIST=name, SEQ=head["SEQ"], TIP=head["TIP"])
    out = paste("node2", "384", "RECOVERY_STEP_OK allow", STEP="allow", SIZE=got[2], BOX=got[3], BOXSIZE=got[4], RECEIVE="-", **size)
    nonce = re.search("One receive only ([0-9a-f]{64})", out)[1]
    ps(w, "383", "RECOVERY_STEP_OK forward", **dict(values, step="forward", receive=nonce))
    ps_refuse(w, "383", "STOP: owner recovery not confirmed", **dict(values, step="forward", receive=nonce))
    back = dict(STEP="recover", SIZE="-", BOX="-", BOXSIZE="-", RECEIVE=nonce, **size)
    refuse("node2", "384", "STOP: owner recovery not confirmed", [(r"Separate recovery passphrase: ", pw["outer5"])], **back)
    check("틀린 바깥 암호는 아무것도 놓지 않음", at("node2", "find /var/lib/saintvision-issuance /etc/saintvision/node-transition-approval -type f ! -path '*/rescue/*'").strip() == "")
    paste("node2", "384", "RECOVERY_STEP_OK recover", [(r"Separate recovery passphrase: ", pw["outer2"])], **back)
    refuse("node2", "384", "STOP: owner recovery not confirmed", **back)
    refuse("node2", "382a", "이미 파일이나 다른 폴더가 있습니다", TENANT=tenant)
    asks = lambda a, b: [(r"root 키의 안쪽 암호: ", pw[a]), (r"issuer 키의 안쪽 암호: ", pw[b])]
    refuse("node2", "385a", "root 키를 열지 못했습니다", asks("issuer", "issuer")[:1], LIST=name, RECEIVE=nonce)
    out = paste("node2", "385a", "OWNER_KEYS_READY pc2 2", asks("root", "issuer"), LIST=name, RECEIVE=nonce)
    check("PC2의 두 키가 서명함", out.count("KEY_SIGNS") == 2 and head["TIP"] in out, out)
    w.close()


def new_pc5(tenant, hosts):
    w = Window()
    w.line(f"Set-Location ~; Remove-Item -Recurse -Force '{TRUST}', SvSsh, .ssh")
    out = w.line("(Test-Path SaintVisionIssuance), (Test-Path SvSsh), (Test-Path .ssh) -join ' '")
    check("PC5의 키와 접속 열쇠와 기록이 없음", "False False False" in out, out)
    ps(w, "382b", "RECOVERY_FOLDERS_READY pc5 13", tenant=tenant)
    ps(w, "382b", "RECOVERY_FOLDERS_READY pc5 13", tenant=tenant)
    kit5(w)
    p1(w, pw["owner-new"])
    login = literal("A0", **{"Test-NewLogin": r"C:\trial\repo\tests\owner_disk\pc5\Test-NewLogin.ps1", "승인 해시": sha(HERE / "pc5/Test-NewLogin.ps1"), "접속 목록": r"C:\bus\sites.json", "조회 열쇠": HOME + r"\.ssh\agent-read"})
    w.line("New-Item -ItemType Directory .ssh | Out-Null")
    out = w.line(login)
    check("PC5 A0은 .ssh에 열쇠가 하나도 없으면 멈춤", "에이전트가 쓰던 열쇠를 찾지 못해" in out, out)
    w.line(TEXT["readkey"])
    first = re.search(r"\b[0-9A-F]{64}\b", w.line("(Get-FileHash .ssh\\agent-read).Hash"))[0]
    out = w.line(TEXT["readkey"])
    check("이미 있는 조회 열쇠는 덮어쓰지 않음", "중단: 이미 있습니다" in out and first in w.line("(Get-FileHash .ssh\\agent-read).Hash"), out)
    out = ps(w, "386a", "NEW_KEYS_COPIED 4", read=HOME + r"\.ssh\agent-read", out=r"C:\trial\usb\keys")
    prints = dict(re.findall(r"(?m)^([a-z-]+)\.pub\s+(SHA256:\S+)", out))
    check("네 지문", len(prints) == 4, out)
    old = lambda s: w.line(f"ssh -F none -i oldkeys\\relay -o IdentitiesOnly=yes -o IdentityAgent=none -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=C:\\trial\\old.known sv-relay@172.30.0.1{s[-1]} hello")
    for s, n in (("node2", 3), ("node3", 4), ("node1", 3), ("node4", 3)):
        far("docker", "cp", "/mnt/c/trial/usb/keys", s + ":/home/owner/usb")
        at(s, "chown -R owner:owner /home/owner/usb")
        check(s + " 옛 열쇠가 아직 들어옴", "refused" in old(s))
        asks = [(k + " 지문의 끝 8글자[^\n]*: $", prints[k][-8:]) for k in ("agent-read", "relay", *(["issue"] if s in ("node2", "node3") else []), *(["owner"] if s != "node2" else []))]
        where = dict(FROM="/home/owner/usb", ADDR=ME)
        refuse(s, "386b", "지문이 종이와 다릅니다", [(asks[0][0], "AAAAAAAA")], user="owner", **where)
        check(s + " 틀린 지문 뒤에도 옛 열쇠 그대로", "refused" in old(s))
        paste(s, "386b", f"PC5_KEYS_REPLACED {n}", [*asks, (r"번호 (\d{4}): $", "pc" + s[-1] + " {0}")], user="owner", **where)
        out = old(s)
        check(s + " 옛 열쇠를 거절함", "Permission denied" in out, out)
        out = paste(s, "386b", f"PC5_KEYS_REPLACED {n}", user="owner", **where)
        check(s + " 다시 붙이면 바꾸지 않음", out.count("이미 바꿨습니다") == n, out)
    a0(w, hosts, SLOTS, "", pw["owner-new"], owner_twice=True)
    return w


def lose_pc5(head, tenant, hosts):
    w = new_pc5(tenant, hosts)
    name = export(head)
    values, got = fetch(w, name, head, pw["owner-new"])
    check("두 화면의 해시가 같음", got and got[1] == name and got[3] == head["BOX5"], got)
    outer = r"Separate recovery passphrase: ?"
    ps_refuse(w, "383", "STOP: owner recovery not confirmed", [(outer, pw["outer2"])], **dict(values, step="recover"))
    ps(w, "383", "RECOVERY_STEP_OK recover", [(outer, pw["outer5"])], **dict(values, step="recover"))
    ps_refuse(w, "383", "STOP: owner recovery not confirmed", **dict(values, step="recover"))
    roles = ("bootstrap", "transfer", "operator", "enable")
    ps_refuse(w, "385b", "STOP bootstrap did not open", [(r"bootstrap inner passphrase: ?", pw["enable"])], python=PY, list=name)
    out = ps(w, "385b", "OWNER_KEYS_READY pc5 4", [(r + " inner passphrase: ?", pw[r]) for r in roles], python=PY, list=name)
    check("PC5의 네 키가 서명함", all("KEY_SIGNS " + r in out for r in roles) and head["TIP"] in out, out)
    w.close()


def sign_again():
    """The next renewal with the field's renewal blocks. Both owners' keys are needed, and one of them is a recovered one."""
    two = wire("renew-two")
    job, digest, current = two["job"], two["digest"], two["pin"]
    w = Window()
    ps(w, "273a", "CURRENT_READY node5 " + job, python=PY, job=job, current=current)
    step = lambda name, answers=(): ps(w, "274", f"RENEWAL_STEP_OK {name} {job}", answers, python=PY, step=name, job=job)
    out = step("request", [(r"from source screen: ?", digest)])
    check("요청이 보관 기록과 이어짐", "ON HOLD" not in out, out)
    step("confirm", [(r"Retype request SHA256: ?", digest), (r"Key passphrase: ?", pw["bootstrap"])])
    paste("node2", "273b", "CURRENT_READY node2 " + job, JOB=job, CURRENT=current)
    made = {}
    def sign():
        out = paste("node2", "275", "RENEWAL_SIGNED " + job, [(r"Key passphrase: ", pw["issuer"])], JOB=job)
        made["answer"] = re.findall(r"(?m)^([0-9a-f]{64})  response\.json", out)[-1]
        return "GET"
    step("issue", [(r"type GET: ?", sign), (r"from source screen: ?", lambda: made["answer"])])
    out = step("import")
    check("새 갱신의 사용 기록도 보관됨", "Ledger copies checked" in out and "ON HOLD" not in out, out)
    w.close()


def main():
    if LOST == "access":
        tenant = "11111111-1111-4111-8111-111111111111"
        w, hosts = accounts()
        w.close()
        new_pc2(tenant).close()
        hosts = json.loads((BUS / "hosts.json").read_text())
        new_pc5(tenant, hosts).close()
        print("OWNER_DISK_ACCESS_OK", "checks", good, flush=True)
        return
    start_windows()
    start_linux()
    ready = wire("ready")
    tenant, epoch = ready["tenant"], ready["epoch"]
    hosts, box2, box5 = custody(tenant, epoch)
    wire("custody", ok="1")
    closed = wire("closed")
    head = dict(SEQ=closed["seq"], TIP=closed["tip"], PLAN=ready["plan"], BOX2=box2, BOX5=box5)
    out = far("python3", "-B", "hosts.py", "split")
    check("PC2의 기록을 PC3에서 떼어 냄", "SPLIT" in out, out)
    lose_pc2(head, tenant) if LOST == "pc2" else lose_pc5(head, tenant, hosts)
    wire("recovered", ok="1")
    sign_again()
    wire("signed", ok="1")
    last = wire("finished")
    check("되찾은 키로 서명한 갱신이 마감됨", last["seq"] == str(int(closed["seq"]) + 1) and last["tip"] != closed["tip"], last)
    print("OWNER_DISK_RECOVERED", LOST, "signed and closed", last["seq"], "checks", good, flush=True)


try:
    main()
except BaseException as exc:
    (BUS / "stop").write_text("x")
    print("OWNER_DISK_STOPPED", LOST, type(exc).__name__, hide(str(exc))[:1500], flush=True)
    if not isinstance(exc, Stop):
        import traceback
        traceback.print_exc()
    time.sleep(8)
    sys.exit(1)
