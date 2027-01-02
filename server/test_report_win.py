"""NB-309 pasted into a real Windows PowerShell 5.1 window. Disposable GitHub machine, administrator.
Real: ssh.exe with pinned keys to an sshd, the scheduled task, the product's report on a full 24 hour window made by the product's own test observer (its clock is simulated).
Stand-ins: one sshd answers for the four Linux machines on four loopback addresses, and tools/pc5_manager.py prints a prepared line."""
import ctypes, json, os, re, shutil, subprocess as sp, sys, time, uuid
from pathlib import Path
from types import SimpleNamespace
from winwindow import Window
assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted" and ctypes.windll.shell32.IsUserAnAdmin()
PRODUCT, HERE, PY = Path(sys.argv[1]), Path(__file__).resolve().parent, sys.executable
ok = bad = 0
def check(name, passed, seen=""):
    global ok, bad
    if passed: ok += 1; print("ok  ", name, flush=True)
    else: bad += 1; print("FAIL", name, "|", str(seen)[-1500:], flush=True)
def ps(text): r = sp.run(["powershell.exe", "-NoProfile", "-Command", "$ErrorActionPreference='Stop'; " + text], capture_output=True, text=True, errors="replace"); assert r.returncode == 0, text + r.stdout + r.stderr; return r.stdout.strip()
IPS = {f"node{i}": f"10.99.0.{i}" for i in range(1, 5)}; NODES = {f"node{i}": "nod_" + str(i) * 26 for i in range(1, 6)}
for d in ("C:/keys", "C:/trial", os.environ["ProgramData"] + "/ssh"): Path(d).mkdir(exist_ok=True)
ps("New-LocalUser sv-read -Password (ConvertTo-SecureString ('Aa1!' + [guid]::NewGuid()) -AsPlainText -Force) | Out-Null; if (-not (Test-Path $env:SystemRoot\\System32\\OpenSSH\\sshd.exe)) { Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0 | Out-Null }; " + f"& '{HERE}\\win_address.ps1' {','.join(IPS.values())}")
for k in ("read", "other"): sp.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", "C:/keys/" + k], check=True)
shutil.copy("C:/keys/read.pub", "C:/keys/sv-read")
row = lambda slot: dict(node=NODES[slot], tenant="11111111-1111-4111-8111-111111111111", epoch="22222222-2222-4222-8222-222222222222", boot=str(uuid.UUID(int=int(slot[-1]))), container="a" * 64, started="2020-01-01T10:00:00+00:00", certificate="c" * 64, policy="d" * 64)
Path("C:/trial/rows.json").write_text(json.dumps({**{ip: row(s) for s, ip in IPS.items()}, "pc5": row("node5")}))
Path("C:/trial/say.py").write_text('''import json, os, sys
who = "pc5" if len(sys.argv) > 1 else os.environ["SSH_CONNECTION"].split()[2]; row = json.load(open("C:/trial/rows.json"))[who]; row["at"] = open("C:/trial/at").read()
how, at = (open("C:/trial/how").read().split() + ["", ""])[:2]
if at == who:
    if how == "fail": sys.exit(2)
    if how == "node": row["node"] = "nod_" + "9" * 26
    if how == "more": row["path"] = "x"
    if how == "two": print("{}")
print(json.dumps(row, sort_keys=True))
''')
how = lambda text="": Path("C:/trial/how").write_text(text); when = lambda text: Path("C:/trial/at").write_text(text); how(); when("2026-01-01T00:00:00+00:00")
Path(os.environ["ProgramData"], "ssh/sshd_config").write_text("AuthorizedKeysFile C:/keys/%u\nStrictModes no\nPasswordAuthentication no\nMatch User sv-read\n  ForceCommand " + PY.replace("\\", "/") + " -I C:/trial/say.py\n"); ps("Restart-Service sshd -Force")
repo = Path("C:/repo"); (repo / "tools").mkdir(parents=True); Path(repo, "tools/pc5_manager.py").write_text("import runpy, sys; assert sys.argv[1:] == ['capture']; sys.argv = ['say', 'pc5']; runpy.run_path('C:/trial/say.py')")
for f in ("founding_observation_report.py", "external_monotonic_observer.py"): shutil.copy(PRODUCT / "tools" / f, repo / "tools")
root = Path(os.environ["USERPROFILE"], "SaintVisionIssuance"); keep = root / "observation"; root.mkdir(); (root / "relay.json").write_text(json.dumps(dict(nodes=NODES))); (root / "relay-hosts.json").write_text(json.dumps(dict(hosts={s: dict(host=ip) for s, ip in IPS.items()})))
host = " ".join(Path(os.environ["ProgramData"], "ssh/ssh_host_ed25519_key.pub").read_text().split()[:2])
for s in IPS: (root / f"{s}.known").write_text(f"{s} {host}\n")
ps("$a = New-ScheduledTaskAction -Execute ping.exe -Argument '-n 600 127.0.0.1'; $null = Register-ScheduledTask -TaskName SaintVisionObserver -TaskPath '\\' -Action $a -Principal (New-ScheduledTaskPrincipal -UserId 'S-1-5-19' -LogonType ServiceAccount)")
BLOCK = (HERE / "founding_blocks/NB-309.ps1").read_text("utf-8-sig"); W = Window(); WINDOW = uuid.uuid4().hex
holes = re.findall(r"= ('<[^']*>')", BLOCK); assert len(holes) == 5, holes
def paste(step, window="-", key="C:\\keys\\read"): return W.paste(BLOCK, list(zip(holes, (f"'{v}'" for v in (step, window, key, PY, "C:\\repo")))))
saved = lambda: sorted(p.relative_to(keep).as_posix() for p in keep.rglob("*")) if keep.exists() else []
def no(name, why, *a, **k): was = saved(); good, out = paste(*a, **k); check("거절: " + name, not good and re.search(rf"(?m)^중단: .*(?:{why})", out) and saved() == was, out)
no("틀린 낱말", "빈칸을", "start"); no("before에 창 번호", "창 번호를", "before", WINDOW); no("after에 창 번호가 없음", "창 번호를", "after"); no("없는 열쇠", "조회 열쇠", "before", key="C:\\keys\\none"); no("맞지 않는 열쇠", "읽지 못했습니다", "before", key="C:\\keys\\other")
ps("Start-ScheduledTask SaintVisionObserver"); time.sleep(2); no("관측 중", "관측이 돌고", "before"); ps("Stop-ScheduledTask SaintVisionObserver")
for mode, name in (("fail", "읽지 못함"), ("node", "다른 노드"), ("more", "항목이 더 있음"), ("two", "두 줄")):
    for at in ("10.99.0.3", "pc5"): how(f"{mode} {at}"); no(f"{name}: {at}", "읽지 못했습니다|노드 것이 아닙니다", "before")
how(); (root / "node2.known").write_text("node2 " + " ".join(Path("C:/keys/other.pub").read_text().split()[:2]) + "\n"); no("다른 서버 열쇠", "읽지 못했습니다", "before"); (root / "node2.known").write_text(f"node2 {host}\n")
(root / "relay.json").write_text(json.dumps(dict(nodes={**NODES, "node5": NODES["node1"]}))); no("같은 노드 둘", "다섯이 아닙니다", "before"); (root / "relay.json").write_text(json.dumps(dict(nodes=NODES)))
good, out = paste("before"); first = [p for p in keep.glob("before-*")] if keep.exists() else []; check("before", good and "BOUNDARY SAVED 5 before" in out and len(first) == 1 and sorted(p.name for p in first[0].iterdir()) == [f"node{i}.json" for i in range(1, 6)], out)
if not first: print("RESULT nb309", f"ok={ok} bad={bad}"); sys.exit(1)
# a finished window, made with the product's own test observer
sys.path[:0] = [str(PRODUCT)]; from tests import test_external_monotonic_observer as fx
folder = Path(os.environ["ProgramData"], "SaintVisionObserver/windows", WINDOW); made = Path("C:/trial/made"); made.mkdir()
a, b = fx._observe(made, payload=fx._self_payload(), local_addresses={fx.HOSTS["PC5"]}, resolver=lambda h: {h}, self_observed_target="PC5", reader=fx._unauthenticated_on("PC5", [20]))
no("없는 창", "없거나", "after", WINDOW); folder.mkdir(parents=True); shutil.copy(a, folder / ("a" * 40 + ".samples.jsonl")); shutil.copy(b, folder / "progress.jsonl"); state = lambda s: (folder / "status.json").write_text(json.dumps(dict(state=s)))
(folder.parents[1] / "reader.json").write_text(json.dumps(dict(nodes={f"PC{i}": NODES[f"node{i}"] for i in range(1, 6)})))
state("Running"); no("끝나지 않은 관측", "끝나지 않았습니다", "after", WINDOW); state("Passed"); no("after 전에 report", "after를 먼저", "report", WINDOW, "-")
when("2027-01-02T00:00:00+00:00"); rows = json.loads(Path("C:/trial/rows.json").read_text()); rows["10.99.0.2"]["boot"] = str(uuid.UUID(int=99)); Path("C:/trial/rows.json").write_text(json.dumps(rows))
good, out = paste("after", WINDOW); check("after", good and "BOUNDARY SAVED 5 after" in out and "관측 결과 Passed" in out, out); was = saved(); good, out = paste("after", WINDOW); check("after를 다시 붙여도 그대로", good and "바꾸지 않았습니다" in out and saved() == was, out)
no("나중에 뜬 앞 상태뿐", "대신하지 않습니다", "report", WINDOW, "-"); first[0].rename(keep / "before-20260101T000000Z")
samples = folder / ("a" * 40 + ".samples.jsonl"); raw = samples.read_bytes(); samples.write_bytes(raw[:-200]); no("바뀐 표본", "보고서를 내지 않았습니다", "report", WINDOW, "-"); samples.write_bytes(raw)
good, out = paste("report", WINDOW, "-"); file = keep / f"{WINDOW}-report.json"; check("report", good and "REPORT SAVED" in out and re.search(r"PC2 .*재부팅 True", out) and re.search(r"PC1 .*재부팅 False", out) and re.search("PC5 .*비정상 표본 1", out) and "관측기의 종료 코드 0" in out, out)
want = sp.run([PY, "-B", repo / "tools/founding_observation_report.py", "report", "--samples", samples, "--progress", folder / "progress.jsonl", "--reader", folder.parents[1] / "reader.json", "--before", *(keep / f"before-20260101T000000Z/node{i}.json" for i in range(1, 6)), "--after", *(keep / f"{WINDOW}-after/node{i}.json" for i in range(1, 6))], capture_output=True, text=True)
check("제품이 낸 보고서 그대로", file.exists() and json.loads(file.read_text()) == json.loads(want.stdout), want.stderr)
was = file.read_bytes() if file.exists() else b""; at = file.stat().st_mtime_ns if file.exists() else 0; good, out = paste("report", WINDOW, "-"); check("report를 다시 붙여도 그대로", good and file.read_bytes() == was and file.stat().st_mtime_ns == at and "같은 보고서가 이미" in out and not [p for p in keep.rglob("*.new-*")], out); file.write_bytes(was + b" "); no("다른 보고서가 있음", "다른 내용의 보고서", "report", WINDOW, "-"); check("그 보고서는 그대로", file.read_bytes() == was + b" ")
W.close(); print("RESULT nb309", f"ok={ok} bad={bad}"); sys.exit(bool(bad))
