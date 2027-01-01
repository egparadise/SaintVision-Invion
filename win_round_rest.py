# ---- permissions of the owner's own files
S5 = HOME + r"\SaintVisionIssuance"
w.line(f"icacls {S5}\\relay-hosts.json /grant '*S-1-1-0:M' | Out-Null")
out = w.line("Invoke-SvRound gather")
check("누구나 고칠 수 있는 접속 설정은 거절", "GATHERED" not in out and "ACL" in out and w.code() == 1, out)
w.line(f"icacls {S5}\\relay-hosts.json /remove '*S-1-1-0' | Out-Null; icacls {S5} /grant '*S-1-5-32-545:(OI)(CI)M' | Out-Null")
out = w.line("Invoke-SvRound gather")
check("누구나 고칠 수 있는 폴더는 거절", "GATHERED" not in out and "ACL" in out, out)
w.line(f"icacls {S5} /remove '*S-1-5-32-545' | Out-Null; icacls {HOME}\\SvSsh\\relay /grant '*S-1-1-0:R' | Out-Null")
out = w.line("Invoke-SvRound gather")
check("남이 읽을 수 있는 접속 열쇠로는 들어가지 않음", "GATHERED" not in out and "node1 public-send" in out, out)
w.line(f"icacls {HOME}\\SvSsh\\relay /remove '*S-1-1-0' | Out-Null")
w.line(f"Move-Item {S5}\\founding-node\\public\\node5.csr keep.csr; Copy-Item {HOME}\\SvSsh\\relay {S5}\\founding-node\\public\\node5.csr")
out = w.line("Invoke-SvRound gather")
check("공개 파일 자리에 키 파일이 있으면 거절", "공개 파일이 아닙니다" in out and "GATHERED" not in out, out)
w.line(f"Remove-Item {S5}\\founding-node\\public\\node5.csr; Move-Item keep.csr {S5}\\founding-node\\public\\node5.csr")
out = w.line("Invoke-SvRound gather")
check("되돌리면 그대로 됨", "GATHERED 26" in out, out)
w.line(f"Copy-Item C:\\trial\\out\\relay.json {S5}")

# ---- S12: seal
out = w.line("Invoke-SvRound seal", [(BACKUP, "no")])
check("백업을 끝냈다고 적지 않으면 닫지 않음", "멈췄습니다" in out and "RENEWAL ONLY" not in out and w.code() == 1, out)
out = w.line("Invoke-SvRound seal", [(BACKUP, "BACKUP DONE"), (PHRASE, "wrong phrase")])
check("암호가 틀리면 닫지 않음", "RENEWAL ONLY" not in out and "중단" in out and w.code() == 1, out)
v = ready()
v.at = len(v.text()); v.send("Invoke-SvRound seal"); check("창을 닫기 전", v.wait(BACKUP, 120)); v.close()
out = w.line("Invoke-SvRound seal", [(BACKUP, "BACKUP DONE"), (PHRASE, "trial passphrase")])
check("창을 닫았다가 새로 해도 닫힘", "RENEWAL ONLY node1 node2 node3 node4" in out and w.code() == 0 and "trial passphrase" not in out, out)
out = w.line("Invoke-SvRound seal")
check("다시 하면 암호 없이 같은 답", "RENEWAL ONLY" in out and "passphrase" not in out, out)

# ---- the first round
out = w.line("Invoke-SvRound observe")
check("observe", "OBSERVED 5" in out and re.search(r"nonce\s+[0-9a-f]{64}", out) and w.code() == 0, out)
turn("first")
B = case["first"]["batch"]
v = ready(codepage=949)
out = v.line("Invoke-SvRound round " + B, [(PLACE, "no")])
check("한국어 코드 페이지의 창에서도 한글이 그대로", all(t in out for t in ("첫 갱신", "대상 node1", "마감 기한", "이 갱신의 계획과 확인서를 각 PC에 놓고 열려면 PLACE 를 적으세요", "중단: 멈췄습니다")) and not opened(), out)
v.at = len(v.text()); v.send("Invoke-SvRound round " + B); asked = v.wait(PLACE, 120); v.close()
check("묻는 화면에서 창을 닫으면 아무것도 놓이지 않음", asked and not opened())
far("docker", "pause", "node2")
began = time.monotonic()
out = w.line("Invoke-SvRound round " + B, [(PLACE, "PLACE")])
check("한 대가 응답하지 않으면 그 이름을 알리고 멈춤", "node2 place" in out and "모두 끝나지 않았습니다" in out and "ROUND READY" not in out and time.monotonic() - began < 90, (time.monotonic() - began, out))
far("docker", "unpause", "node2")
check("나머지는 열린 채로 남음", opened() == ["node1", "node3", "node4"], opened())
cutter = threading.Thread(target=at, args=("node2", "for i in $(seq 200); do pkill -KILL -u sv-relay; sleep 0.05; done"))
v = ready()
v.at = len(v.text()); v.send("Invoke-SvRound round " + B); v.wait(PLACE, 120)
cutter.start(); time.sleep(0.5); v.send("PLACE")
v.wait(r"중단: |ROUND READY", 120); out = v.text()[v.at:]
check("도중에 SSH가 끊기면 알리고 멈춤", "node2" in out and "중단: " in out and "ROUND READY" not in out, out)
cutter.join(); v.close()
v = ready()
v.at = len(v.text()); v.send("Invoke-SvRound round " + B); v.wait(PLACE, 120); v.send("PLACE"); v.wait(r"OPEN node1", 120); v.close()
check("모두 연 뒤 검사 중에 창을 닫음", opened() == LINUX, opened())
v = Window()
for step, batch, why in (("first", "-", "BATCH를 확인하세요"), ("gather", B, "BATCH를 확인하세요"), ("scope", B, "빈칸과 STEP을 확인하세요")):
    out = v.line(block(step, batch))
    check(f"NB-174 원문: {step}에 맞지 않는 값은 부르기 전에 멈춤", why in out and f"ROUND_STEP_OK {step}" not in out and "나릅니다" not in out, out)
out = v.line(block("round", B), [(PLACE, "PLACE")])
check("NB-174 원문으로 이어서 첫 회차를 마침", "OPEN node1 node2 node3 node4" in out and "ROUND READY 5" in out and "ROUND_STEP_OK round" in out, out)
v.close()
# ---- the files of the first renewal: one window that waits, and the product's own results appear on each host one by one
S1 = "/opt/saintvision/venv/bin/python -B /opt/saintvision/stub/trial_first.py "
node, R5 = ids["nodes"], HOME + rf"\SaintVisionIssuance\renewal-node5\{B}"
x = Window()
def five(name, text): x.line(f"New-Item -ItemType Directory -Force '{R5}\\results' | Out-Null; [IO.File]::WriteAllText('{R5}\\results\\{name}', '{text}')")
def carried(pattern, seconds=90): return v.wait(pattern, seconds)
v = ready()
v.at = len(v.text()); v.send("Invoke-SvRound first " + B)
check("나르기: 시작 안내", carried("닫지 마세요"), v.text()[v.at:])
every(S1 + f"receipt SLOT {B}"); five("install.json", json.dumps(dict(nodeId=node["node5"])))
check("나르기: 설치 영수증 다섯 장", all(carried(rf"\[node{i}\] 설치 영수증을 놓음") for i in range(1, 6)), v.text()[v.at:])
v.close()
v = Window()
v.at = len(v.text()); v.send(block("first", B))
check("나르기: 창을 닫았다가 새 창에서 NB-174 원문으로 이어 감", carried("이미 놓인 설치 영수증 node1 node2 node3 node4 node5"), v.text()[v.at:])
at("node3", S1 + "commits " + B)
check("나르기: 커밋 다섯 장", carried(r"\[node5\] 서버의 커밋을 놓음"), v.text()[v.at:])
for s in ("node1", "node2", "node3", "node4", "node5"):
    far("docker", "pause", "node2") if s == "node2" else None
    at("node4", S1 + f"permit {node[s]} {B} 290")
    if s == "node2":
        check("나르기: 그 PC가 답하지 않으면 알리고 계속 시도함", carried("다시 해 봅니다: [^\n]*node2", 200), v.text()[v.at:]); far("docker", "unpause", "node2")
    check(f"나르기: {s} 허가", carried(rf"\[{s}\] 첫 마감 허가를 놓음\. \d\d:\d\d:\d\d까지", 200), v.text()[v.at:])
    if s == "node5":
        names = x.line(f"(Get-ChildItem '{R5}\\finalize').Name -join ','")
        check("나르기: 서명 장비 노드의 폴더에 정해진 세 파일만", "commit-receipt.json,first-release.json,first-release.sig" in names, names)
        x.line(f"Copy-Item C:\\trial\\out\\pc5\\trial-node.key {HOME}\\SaintVisionIssuance -Force"); five("finalize.completed", "x"); five("finalize.json", "{}")
    else:
        out = at(s, S1 + f"done {s} {B} {node[s]}")
        check(f"나르기: {s}에 놓인 파일로 마감함", "DONE done" in out, out)
    check(f"나르기: {s} 마감 증명", carried(rf"\[{s}\] 마감 증명을 놓음", 200), v.text()[v.at:])
    if s in ("node3", "node4"):
        check(f"나르기: {s}를 먼저 닫아도 이어짐", "archived" in at(s, f"/usr/local/sbin/sv-renewal-window finish {B}"))
check("나르기: 끝", carried("FIRST FILES DONE", 60) and carried("ROUND_STEP_OK first", 20), v.text()[v.at:])
check("나르기: 증명 다섯 장이 제어 서버에 있음", len(at("node3", f"ls /etc/saintvision/s14-files/{B}/proofs").split()) == 5)
v.close(); x.close()
check("첫 회차 마감", all("archived" in x for x in every(f"/usr/local/sbin/sv-renewal-window finish {B}")))

# ---- K4: the database copy
def waiting(name, extra=""):
    at("node4", f"umask 077; {extra} mkdir -p ~/saintvision-share/pc4-check.{name}/copy; cd ~/saintvision-share/pc4-check.{name}; echo tar > verify.tar; echo py > pc4_restore.py", "owner")
    return f"/home/owner/saintvision-share/pc4-check.{name}"


def forget():
    at("node4", "mkdir -p ~/old; for d in ~/saintvision-share/pc4-check.*; do date > $d/start.utc; done", "owner")


def backup(name, size):
    at("node3", f"umask 077; mkdir -p ~/backup/{name}; cd ~/backup/{name}; head -c {size} /dev/urandom > snapshot.dump; echo '{{\"a\": \"{name}\"}}' > manifest.json", "owner")
    return f"/home/owner/backup/{name}"


copy = lambda folder, **more: filled("copy", **{"<제어 서버의 백업 폴더>": folder, **more})[0]
both = [(OWNER, "owner phrase"), (OWNER, "owner phrase")]
where = backup("b1", 90_000_000)
out = w.line(copy(where, **{"<승인 해시>": "0" * 64}))
check("사본: 잘못된 해시", "승인된 파일이 아닙니다" in out and "암호" not in out, out)
out = w.line(copy(where, **{"<접속 목록 파일>": "<접속 목록 파일>"}))
check("사본: 목록 빈칸", "중단" in out and "COPIED" not in out and w.code() == 1, out)
out = w.line(copy("<제어 서버의 백업 폴더>"))
check("사본: 폴더 빈칸", "영문 절대 경로" in out and w.code() == 1, out)
out = w.line(copy(where, **{"<접속 목록 파일>": HOME + r"\SvSsh\owner"}))
check("사본: 목록 자리에 키 파일", "중단" in out and "OPENSSH" not in out and "COPIED" not in out, out)
out = w.line(copy(where), both)
check("사본: 기다리는 창이 없음", "one waiting WORK" in out and "COPIED" not in out and w.code() == 1, out)
out = w.line(copy(where), [(OWNER, "wrong"), (OWNER, "wrong"), (OWNER, "wrong")])
check("사본: 암호가 틀림", "중단" in out and "COPIED" not in out and w.code() == 1, out)
# disk: refused before anything is sent, and a disk that fills up on the way
at("node4", "mkdir -p /small/s; chown owner /small/s; rm -rf /home/owner/saintvision-share; ln -s /small/s /home/owner/saintvision-share")
waiting("DISKFULL")
big = backup("b2", 200_000_000)
out = w.line(copy(big), both)
check("사본: 자리가 부족하면 시작하지 않음", "not enough space" in out and "COPIED" not in out and w.code() == 1 and not at("node4", "ls /small/s/*/copy").strip(), out)
filler = threading.Thread(target=at, args=("node4", "for i in $(seq 4000); do [ -s /small/s/pc4-check.DISKFULL/copy/manifest.json ] && break; sleep 0.02; done; head -c 200000000 /dev/zero > /small/fill"))
filler.start()
out = w.line(copy(where), both); filler.join()
check("사본: 받는 도중 디스크가 차면 끝났다고 하지 않음", "COPIED" not in out and "중단" in out and w.code() == 1, out)
at("node4", "rm -rf /small/fill /small/s /home/owner/saintvision-share", "root")
at("node4", "mkdir -m 700 ~/saintvision-share", "owner")
# cut on the way
W1 = waiting("CUTCUTCU")
large = backup("b3", 600_000_000)
cutter = threading.Thread(target=at, args=("node4", f"for i in $(seq 4000); do [ $(stat -c %s {W1}/copy/snapshot.dump 2>/dev/null || echo 0) -gt 20000000 ] && break; sleep 0.02; done; pkill -KILL -u owner sshd"))
cutter.start()
out = w.line(copy(large), both); cutter.join()
check("사본: 옮기다 끊기면 알리고 멈춤", "COPIED" not in out and "중단" in out and w.code() == 1, out)
check("사본: 반쪽 사본은 남고 원본은 그대로", 0 < int(at("node4", f"stat -c %s {W1}/copy/snapshot.dump") or 0) < 600_000_000 and at("node3", f"stat -c %s {large}/snapshot.dump").strip() == "600000000")
out = w.line(copy(large), both)
check("사본: 반쪽이 남은 자리에는 덮어쓰지 않음", "one waiting WORK" in out and w.code() == 1, out)
W2 = waiting("WINDOWWI")
v = Window()
v.at = len(v.text()); v.send(copy(large))
for _ in range(2):
    v.wait(OWNER, 60); v.at = len(v.text()); v.send("owner phrase"); time.sleep(1)
for _ in range(400):
    if int(at("node4", f"stat -c %s {W2}/copy/snapshot.dump 2>/dev/null").strip() or 0) > 20_000_000: break
v.close(); time.sleep(6)
size = at("node4", f"stat -c %s {W2}/copy/snapshot.dump; ls {W2}")
check("사본: 창을 닫으면 상대도 멈춤", "pc4-restore.json" not in size and not at("node4", "pgrep -u owner python3").strip(), size)
# a failed copy does not stand in the way of a renewal: neither the leftovers nor a copy that still waits
forget()
W3 = waiting("WAITWAIT")
k = Window()
k.at = len(k.text()); k.send(copy(where))
for _ in range(2):
    k.wait(OWNER, 60); k.at = len(k.text()); k.send("owner phrase"); time.sleep(1)
check("사본: 결과를 기다리는 창", k.wait(r"COPIED", 120), k.text()[-900:])


def regular(name, count):
    b = case[name]["batch"]
    turn(name)
    slots = [f"node{i}" for i in range(1, count + 1)]
    out = w.line("Invoke-SvRound observe" + ("" if count == 5 else " --without node5"))
    check(f"{count}대: observe", f"OBSERVED {count}" in out, out)
    out = w.line("Invoke-SvRound round " + b, [(PLACE, "PLACE")])
    check(f"{count}대: round", "OPEN node1 node2 node3 node4" in out and f"ROUND READY {count}" in out and ("빠진 자리 node5" in out) == (count == 4), out)
    for action in ("install", "finalize"):
        out = w.line(f"Invoke-SvRound scope {action} {b}")
        check(f"{count}대 {action}: 등록 전에는 알려 줌", "not registered yet" in out and w.code() == 1, out)
        for s in slots:
            text = json.dumps(dict(attempt=str(uuid4()), batch=b, publication=action), sort_keys=True)
            at("node3", f"umask 077; printf '%s' '{text}' > /etc/saintvision/renewal-relay/{b}/{action}/{s}/issue/scope.json")
        out = w.line(f"Invoke-SvRound scope {action} {b}")
        sums = {s: at("node3", f"sha256sum /etc/saintvision/renewal-relay/{b}/{action}/{s}/issue/scope.json")[:64] for s in slots}
        check(f"{count}대 {action}: scope", f"SCOPES PLACED {action} {count}" in out and all(f"SCOPE {s} {x}" in out for s, x in sums.items()), out)
        permit = "fleet-check" if action == "install" else "commit-receipt"
        every(f"umask 077; echo {{}} > /etc/saintvision/renewal-relay/{b}/{action}/SLOT/worker/{permit}.json")
        if count == 5:
            out = w.line(f"[IO.File]::WriteAllText('{S5}\\renewal-node5\\{b}\\{action}\\{permit}.json', '{{}}'); & '{PY}' -B '{COPY}\\tools\\pc5_manager.py' renew {action} {b}")
            check(f"{action}: 다섯째 노드의 폴더에는 정해진 두 파일만", "ready for renewal relay" in out, out)
        out = w.line(f"& '{PY}' -B '{COPY}\\tools\\renewal_relay.py' {action} {b}")
        check(f"{count}대 {action}: 제품의 중계가 모두 verified", len(re.findall(r"node\d verified", out)) == count and w.code() == 0, out)
        out = w.line(f"& '{PY}' -B '{COPY}\\tools\\renewal_relay.py' {action} {b}")
        check(f"{count}대 {action}: 다시 하면 확인만 함", out.count("already verified") == count, out)
    check(f"{count}대 마감", all("archived" in x for x in every(f"/usr/local/sbin/sv-renewal-window finish {b}")))


regular("five", 5)
check("사본: 갱신하는 동안에도 그대로 기다림", "RESULT RETURNED" not in k.text() and at("node4", f"ls {W3}/copy").split() == ["manifest.json", "snapshot.dump"])
pin = at("node3", f"sha256sum {where}/manifest.json")[:64]
at("node4", f"umask 077; cd {W3}; date > start.utc; echo '{{\"manifestSha256\": \"{pin}\"}}' > r; ln r pc4-restore.json; rm r", "owner")
done = k.wait(r"RESULT RETURNED[^\0]*PS C:", 60)
result = at("node3", f"sha256sum {where}.pc4-restore.json")[:64]
check("사본: 결과가 제어 서버로 돌아오고 해시를 보여 줌", done and result in k.text() and at("node3", f"sha256sum {where}/snapshot.dump")[:64] == at("node4", f"sha256sum {W3}/copy/snapshot.dump")[:64], k.text()[-900:])
k.close()
waiting("EXISTING")
out = w.line(copy(where), both)
check("사본: 결과가 이미 있는 백업은 다시 하지 않음", "already has a result" in out and "COPIED" not in out and w.code() == 1, out)
v = Window()
v.at = len(v.text()); v.send(copy(backup("b4", 5_000_000)))
for _ in range(2):
    v.wait(OWNER, 60); v.at = len(v.text()); v.send("owner phrase"); time.sleep(1)
v.wait(r"COPIED", 60); v.send("\x03", enter=False); stopped = v.wait(r"PS C:\\[^>]*> ?$", 40)
check("사본: 기다리다 Ctrl+C로 그만둠", stopped and "RESULT RETURNED" not in v.text()[v.at:], v.text()[-700:])
v.close()
left = w.line("Get-ChildItem -Recurse -File $HOME, $env:TEMP -ErrorAction SilentlyContinue | Where-Object { $_.Length -gt 4MB -and $_.Name -match 'dump|snapshot|tmp' } | ForEach-Object { 'LEFT ' + $_.FullName }; 'LOOKED'")
check("사본은 이 PC의 디스크에 남지 않음", "LOOKED" in left and "LEFT C:" not in left, left)
regular("four", 4)
w.close()
