# ---- the regular renewals once more, with the real one-slot program in place of the product's whole relay
S5 = HOME + r"\SaintVisionIssuance"
probe = [r"C:\Windows\System32\OpenSSH\ssh.exe", "-T", "-oBatchMode=yes", "-oStrictHostKeyChecking=no", "-oUserKnownHostsFile=NUL", "-i", r"C:\keys\door", "pc5@127.0.0.1", "findstr x"]
for name, how in (("NUL", dict(stdin=subprocess.DEVNULL)), ("an empty pipe", dict(input=b""))):
    began = time.monotonic()
    try: subprocess.run(probe, capture_output=True, timeout=20, **how); seen = "ended"
    except subprocess.TimeoutExpired: seen = "still waiting"
    print("      ssh.exe with", name + ":", seen, "after", round(time.monotonic() - began, 1), "s", flush=True)
w.line(f"Copy-Item C:\\trial\\out\\relay.json {S5}")
w.line(f"Copy-Item C:\\trial\\out\\pc5\\trial-node.key {S5} -Force")
every("""printf '#!/bin/bash\\nexec /usr/bin/env -i PATH=/usr/bin:/bin PYTHONPATH=/opt/saintvision/repo/tools:/opt/saintvision/repo/deploy/lan:/opt/saintvision/repo/services/control-plane/src:/opt/saintvision/repo /opt/saintvision/venv/bin/python -B /opt/saintvision/repo/fieldtrial/renewal_step.py "$@"\\n' > /opt/saintvision/renewal-step; chmod 755 /opt/saintvision/renewal-step; touch /etc/saintvision/trial-step""")
H = "/etc/saintvision/handover"       # before the seal: the public founding files, from and to this PC
at("node3", f"umask 077; mkdir -p {H}/installation {H}/limits; echo plan > {H}/installation/installation.json; for i in 1 2 3 4 5; do echo limit$i > {H}/limits/node$i.json; done")
out = w.line("Invoke-SvRound carry")
check("나르기: 설치 계획과 한도 파일", "CARRIED 6" in out and at("node4", f"cat {H}/limits/node4.json").strip() == "limit4" and at("node2", f"cat {H}/installation/installation.json").strip() == "plan", out)
out = w.line(f"(Get-ChildItem {S5}\\handover\\limits).Name; Get-Content {S5}\\handover\\limits\\node5.json; [IO.File]::WriteAllText('{S5}\\handover\\installation\\installation.sig', 'signed here')")
check("나르기: 이 PC에는 자기 한도만", "limit5" in out and "node4.json" not in out, out)
out = w.line("Invoke-SvRound carry")
check("나르기: 이 PC에서 만든 서명이 두 곳으로", "CARRIED 2" in out and all(at(s, f"cat {H}/installation/installation.sig").strip() == "signed here" for s in ("node2", "node3")), out)
at("node1", f"echo other > {H}/limits/node1.json")
out = w.line("Invoke-SvRound carry")
check("나르기: 내용이 다르면 멈춤", "서로 다름" in out and "CARRIED" not in out, out)
at("node1", f"echo limit1 > {H}/limits/node1.json")
out = w.line("Invoke-SvRound carry")
check("나르기: 다시 해도 그대로", "CARRIED 0" in out, out)
out = w.line("Invoke-SvRound seal", [(BACKUP, "BACKUP DONE"), (PHRASE, "trial passphrase")])
check("닫기", "RENEWAL ONLY node1 node2 node3 node4" in out, out)
turn("first")
B = case["first"]["batch"]
out = w.line("Invoke-SvRound round " + B, [(PLACE, "PLACE")])
check("첫 회차", "ROUND READY 5" in out, out)
every(f"echo x > /etc/saintvision/s14/{B}/SLOT/install/installed.json; echo x > /srv/saintvision-node/SLOT/worker/first-fixed-finalized.json")
check("첫 회차 마감", all("archived" in x for x in every(f"/usr/local/sbin/sv-renewal-window finish {B}")))


def step(action, b, slot, window=None):
    return (window or w).line(f"& '{PY}' -B '{COPY}\\fieldtrial\\renewal_step.py' {action} {b} {slot}", timeout=200)


def why(slots):
    """Only names of errors. Helps to see where a refusal came from."""
    return " ".join(at(s, "tail -n 3 /var/log/auth.log 2>/dev/null")[-200:] for s in slots)


def regular(name, count):
    b = case[name]["batch"]
    turn(name)
    slots = [f"node{i}" for i in range(1, count + 1)]
    out = w.line("Invoke-SvRound round " + b, [(PLACE, "PLACE")])
    check(f"{count}대: round", f"ROUND READY {count}" in out, out)
    kept = w.line(f"(Get-FileHash '{S5}\\issuance\\exchange\\{case[name]['operation']}\\batch.json').Hash.ToLower()")
    check(f"{count}대: 묶음이 이 PC에 보존됨", b in kept, kept)
    for action in ("install", "finalize"):
        out = step(action, b, "node1")
        check(f"{count}대 {action}: 범위를 놓기 전에는 멈춤", "STOP" in out and " verified" not in out, out)
        for s in slots:
            text = json.dumps(dict(attempt=str(uuid4()), batch=b, publication=action), sort_keys=True, separators=(",", ":"))
            at("node3", f"umask 077; printf '%s' '{text}' > /etc/saintvision/renewal-relay/{b}/{action}/{s}/issue/scope.json")
        if action == "finalize":
            out = at("node3", f"umask 077; /opt/saintvision/venv/bin/python -B /opt/saintvision/stub/trial_switch.py {b}")
            check(f"{count}대: 모두 설치된 것으로 서버에 적힘", f"SWITCHED {count}" in out, out)
        out = w.line(f"Invoke-SvRound scope {action} {b}")
        check(f"{count}대 {action}: scope", f"SCOPES PLACED {action} {count}" in out, out)
        out = step(action, b, "node2")
        check(f"{count}대 {action}: 앞 자리보다 먼저는 못 함", "STOP" in out and "node2 verified" not in out, out)
        for s in slots:
            if count == 5 and s in ("node2", "node5"):      # the window is closed while it waits, then the same line again
                v = Window()
                v.at = len(v.text()); v.send(f"& '{PY}' -B '{COPY}\\fieldtrial\\renewal_step.py' {action} {b} {s}")
                seen = v.wait(s + " published", 120); shown = v.text()[v.at:]; v.close()
                check(f"{action}: {s} 기다리는 중에 창을 닫음", seen, shown)
            if count == 5 and s == "node4":      # the node stops answering on the way
                # install: every connection to it, for as long as the command runs. finalize: only after the permit has gone out
                over, cuts = threading.Event(), []
                mark = len(w.text())

                def cut():
                    while action == "finalize" and "node4 published" not in w.text()[mark:] and not over.is_set():
                        time.sleep(0.05)
                    at("node4", "touch /root/cutting")
                    threading.Thread(target=lambda: (over.wait(), at("node4", "rm -f /root/cutting"))).start()
                    cuts.append(at("node4", "n=0; while [ -e /root/cutting ]; do pkill -KILL -u sv-relay && n=$((n+1)); sleep 0.05; done; echo CUTS $n"))
                cutter = threading.Thread(target=cut)
                cutter.start(); out = step(action, b, s); over.set(); cutter.join()
                check(f"{action}: 정말 끊음", cuts and int(cuts[0].split("CUTS ")[1]) > 0, cuts)
                check(f"{action}: 도중에 끊기면 멈춤", "STOP" in out and "node4 verified" not in out and "already verified" not in out, out)
            began = time.monotonic()
            out = step(action, b, s)
            check(f"{count}대 {action}: {s}", f"{s} verified" in out and "seconds left" in out and w.code() == 0, out + why(["node3"]))
            print("     ", s, round(time.monotonic() - began), "s", flush=True)
        out = step(action, b, slots[-1])
        check(f"{count}대 {action}: 다시 하면 확인만 함", f"{slots[-1]} already verified" in out, out)
    if count == 4:
        out = step("install", b, "node5")
        check("빠진 자리는 못 함", "STOP" in out and "node5 verified" not in out, out)
    check(f"{count}대 마감", all("archived" in x for x in every(f"/usr/local/sbin/sv-renewal-window finish {b}")))


regular("five", 5)
regular("four", 4)
w.close()
