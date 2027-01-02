# ---- P1 and A0: the keys and the host fingerprints, with the real tools
w = Window()
check("보통 계정의 창", "False" in w.line("([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole('Administrators')"))
w.line(f"Copy-Item -Recurse C:\\trial\\copy '{COPY}'")
w.line("New-Item -ItemType Directory SaintVisionIssuance, .ssh | Out-Null; ssh-keygen -q -t ed25519 -N '\"\"' -f .ssh\\agent-old; ssh-keygen -q -t ed25519 -N '\"\"' -f agent-read")
out = w.line(f"powershell.exe -NoProfile -ExecutionPolicy Bypass -File '{COPY}\\fieldtrial\\New-SvSsh.ps1' -Owner", [(r"Enter passphrase[^\n]*: ?", "owner phrase"), (r"same passphrase again: ?", "owner phrase")])
check("P1 열쇠 만들기", "SSH KEYS OK" in out, out)
w.line("Copy-Item SvSsh\\*.pub, .ssh\\agent-old.pub, agent-read.pub C:\\trial\\pub")
out = far("/opt/saintvision/venv/bin/python", "-B", "far.py", sys.argv[2], "/mnt/c/trial/out", "/mnt/c/trial/pub")
check("상대 네 대", "FAR READY" in out, out)
hosts, ids = json.loads((T / "out/far.json").read_text()), json.loads((T / "out/ids.json").read_text())
case = {p.name: json.loads(p.read_text()) for p in (T / "out/cases").iterdir()}
(T / "out/sites.json").write_text(json.dumps([dict(slot=s, host=hosts[s]["host"], user="owner", owner=s != "node2") for s in LINUX]))
w.line("Copy-Item C:\\trial\\out\\sites.json .; Copy-Item -Recurse C:\\trial\\out\\pc5\\* SaintVisionIssuance; Copy-Item -Recurse C:\\trial\\out\\exchange SaintVisionIssuance\\issuance; Copy-Item C:\\trial\\out\\ids.json SaintVisionIssuance\\trial-scope.json")
answers = []
for s in ("node2", "node3", "node4", "node1"):
    answers += [(rf"\[{s}\][^\n]*Enter: ?", ""), (r"8글자: ?", hosts[s]["finger"][-8:])] + ([(OWNER, "owner phrase")] if s != "node2" else []) + [(r"LATER: ?", "LATER")]
login = lines["login"][0].replace("<Test-NewLogin.ps1의 경로>", COPY + r"\fieldtrial\Test-NewLogin.ps1").replace("<승인 해시>", sha("pc5/Test-NewLogin.ps1")).replace("<접속 목록 파일>", HOME + r"\sites.json").replace("<조회 열쇠 파일>", HOME + r"\agent-read")
out = w.line(login, answers)
check("A0 접속표를 만들었다고 알림", "CONNECTION TABLES READY" in out, out)
check("A0 네 대의 새 접속 확인", all(f"[{s}] NEW LOGIN OK" in out for s in LINUX) and "ALL LOGIN CHECKS DONE" in out, out)
known = w.line("(Get-ChildItem -Recurse -Filter node?.known SvSsh, SaintVisionIssuance).FullName -join ';'")
where = re.search(r"([^;\s]+)\\node1\.known", known)
check("자리마다 한 줄 지문 파일이 생김", where, known)
settings = dict(hosts={s: dict(host=hosts[s]["host"], user="sv-relay", port=22, alias=s, knownHosts=rf"{where[1]}\{s}.known", identity=HOME + r"\SvSsh\relay") for s in LINUX})
def table(name):
    shown = w.line(f"Copy-Item SaintVisionIssuance\\{name} C:\\trial\\out\\made-{name}")
    made = T / "out" / ("made-" + name)
    return json.loads(made.read_bytes()) if made.exists() else shown


issue = {s: dict(settings["hosts"][s], user="sv-issue", identity=HOME + r"\SvSsh\issue") for s in ("node2", "node3")}
for name, want in (("relay-hosts.json", settings), ("hosts.json", settings["hosts"]), ("issuance-transfer.json", issue)):
    got = table(name)
    check("A0 접속표: " + name, got == want, got)
(T / "out/relay.json").write_text(json.dumps(dict(settings, nodes=ids["nodes"])))
w.line("New-Item -ItemType Directory SaintVisionIssuance\\founding-node\\public | Out-Null")
w.line("foreach ($n in 'node5.csr','node5.json','node5.argv.json','bootstrap.pub','bootstrap.spki-sha256','transfer.pub','transfer.spki-sha256') { [IO.File]::WriteAllText(\"$HOME\\SaintVisionIssuance\\founding-node\\public\\$n\", \"public $n\") }")
w.close()

# ---- K3: the two lines of a new window, wrong and unfilled
for name, more, why in (("잘못된 해시", {"<승인 해시>": "0" * 64}, "승인된 파일이 아닙니다"), ("해시 빈칸이 남음", {"<승인 해시>": "<승인 해시>"}, "승인된 파일이 아닙니다"),
                        ("경로 빈칸이 남음", {"<배포 사본>": "<배포 사본>"}, "승인된 파일이 아닙니다")):
    w = Window()
    out = "".join(w.line(text) for text in filled("round", **more)) + w.line("Invoke-SvRound gather")
    check(name + ": 멈추고 그 뒤의 명령도 돌지 않음", why in out and "GATHERED" not in out and "멈춘 곳" not in out, out)
    w.close()
w = Window()
for text in filled("round", **{"<서명 장비의 python>": "<서명 장비의 python>"}):
    w.line(text)
out = w.line("Invoke-SvRound gather")
check("python 빈칸이 남으면 아무것도 돌지 않음", "GATHERED" not in out and "not recognized" in out, out)
w.close()
w = ready()
out = w.line("Invoke-SvRound round <묶음 해시>")
check("묶음 해시 빈칸이 남으면 명령이 되지 않음", "RedirectionNotSupported" in out or "reserved for future use" in out, out)
for text, why in ((f"Invoke-SvRound round {HOME}\\SvSsh\\relay", "소문자 64자"), ("Invoke-SvRound round " + "F" * 64, "소문자 64자"), (f"Invoke-SvRound --key {HOME}\\SvSsh\\relay gather", "usage"), ("Invoke-SvRound scope install", "required")):
    out = w.line(text)
    check("거절: " + text[:60], why in out and "GATHERED" not in out and "BEGIN" not in out and w.code() not in (0, None), out)

# ---- S3
if part == "carry":
    from public_trial import before_gather
    early_request=before_gather(at,carry5,check)
out = w.line("Invoke-SvRound gather")
check("gather", "GATHERED 26" in out and w.code() == 0, out)
if "GATHERED 26" not in out:
    print("RESULT winround stopped", flush=True); sys.exit(1)
