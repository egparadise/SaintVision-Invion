"""PC5's blocks pasted unchanged into an open Windows PowerShell 5.1 window of a disposable machine. Synthetic values only.
docker.exe and the outside programs are stand-ins that keep what they were given. Where a block names the hash of a fixed tool, that hash alone is exchanged for the stand-in's (SWAPPED);
the same block is then pasted whole with the real tool, which must take the arguments and stop because nothing of the site is there (REAL)."""
import ctypes, hashlib, io, json, os, re, shutil, socket, subprocess as sp, sys, tarfile, threading, time, traceback
from ctypes import wintypes
from datetime import datetime, timedelta, timezone
from pathlib import Path
HERE = Path(__file__).resolve().parent; sys.path.insert(0, str(HERE))
from screen import typed
assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted" and os.name == "nt"
B = json.loads((HERE / "blocks.json").read_text("utf-8"))["blocks"]
for n, b in B.items(): assert hashlib.sha256(b["text"].encode()).hexdigest() == b["sha256"], n
TEMP, HOME, LOCAL = Path(os.environ["RUNNER_TEMP"]) / "field a b", Path(os.environ["USERPROFILE"]), Path(os.environ["LOCALAPPDATA"])
ROOT, PRODUCT, PY = HOME / "SaintVisionIssuance", Path(os.environ["GITHUB_WORKSPACE"]), os.environ["FIELD_PYTHON"]
IMAGE, MANAGER, WORK, CID, BATCH = "sha256:" + "a" * 64, "sha256:" + "b" * 64, "sha256:" + "e" * 64, "c" * 64, "5" * 64
NODE, OP, PIPE = "nod_" + "0" * 25 + "5", "12345678-1234-4234-8234-123456789012", "--host=npipe:////./pipe/dockerDesktopLinuxEngine"
CP949 = "chcp 949 | Out-Null\n[Console]::OutputEncoding=[Text.Encoding]::GetEncoding(949)"   # a Korean PC's window
say = lambda *a: print(*a, flush=True)
sha = lambda p: hashlib.sha256(p if isinstance(p, bytes) else Path(p).read_bytes()).hexdigest()
hide = lambda s: re.sub(r"[0-9a-fA-F]{32,}", "#", s)
FAILED, TEXT = [], {n: b["text"] for n, b in B.items()}

def ps(text): return sp.run(["powershell.exe", "-NoProfile", "-Command", text], check=True, capture_output=True, text=True).stdout.strip()
def own_files():
    """The runner is elevated, so Administrators would own new files. PC5's owner is an ordinary account."""
    api, kernel = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    api.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    api.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    api.SetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    token, size, user = wintypes.HANDLE(), wintypes.DWORD(), ctypes.create_string_buffer(256)
    assert api.OpenProcessToken(kernel.GetCurrentProcess(), 0x0088, ctypes.byref(token)) and api.GetTokenInformation(token, 1, user, len(user), ctypes.byref(size))
    owner = ctypes.c_void_p.from_buffer(user); assert api.SetTokenInformation(token, 4, ctypes.byref(owner), ctypes.sizeof(owner))

def paste(name, values=(), answers=(), after="", limit=180):
    """A blank is '<label>' or $Name=''. Nothing else of the text changes."""
    text = TEXT[name]
    for k, v in dict(values).items():
        old, new = (k + "=''", k + "='" + str(v) + "'") if k[0] == "$" else ("'<" + k + ">'", "'" + str(v) + "'")
        assert text.count(old) == 1, (name, k, text.count(old)); text = text.replace(old, new)
    code, out = typed(text.rstrip("\n") + after, answers, CP949, limit); return code, out.replace("\r", "")
def good(name, label, want, values=(), code=0, **more):
    got, out = paste(name, values, **more); flat = out.replace("\n", "")
    assert got == code and all(w in flat for w in ([want] if isinstance(want, str) else want)), (name, label, got, hide(out)[-1500:])
    say("OK", name, B[name]["sha256"][:8], label); return out
def bad(name, label, want, values=(), never=(), **more):
    got, out = paste(name, values, **more); flat = out.replace("\n", "")
    assert got and want in flat and not any(n in flat for n in never), (name, label, got, hide(out)[-1500:]); say("REFUSED", name, label); return out
def swap(name, tool):
    """Only the fixed tool's hash, once."""
    hit = re.findall(r"'([0-9A-Fa-f]{64})'", B[name]["text"]); assert len(hit) == 1, (name, len(hit)); new = sha(tool)
    TEXT[name] = B[name]["text"].replace(hit[0], new.upper() if hit[0].isupper() else new); say("SWAPPED", name, "the hash of the fixed tool, one place")
def real(name, tool, at, values, label="", want=None, code=1):
    """The block whole, with the tool it names."""
    TEXT[name] = B[name]["text"]; shutil.copy(HERE / "real" / tool, at); got, out = paste(name, values); flat = out.replace("\n", "")
    wrong = re.search(r"usage:|unrecognized|invalid choice|required:|not enough values|too many values|positional argument|list index|SyntaxError|UnicodeError|UnicodeEncodeError", flat)
    assert got == code and not wrong and not re.search("검토된 파일과|승인된 파일과|승인된 판이|검토본과|승인본과|도구가 다릅니다", flat) and (not want or want in flat), (name, label, got, hide(out)[-1500:])
    say("REAL", name, B[name]["sha256"][:8], label, "|", hide(" ".join(l for l in out.splitlines() if re.search("STOP|stopped|refused|Error|중단|미확인|종료 코드", l)))[:200])

class Tool:
    """A stand-in for one Python program: keeps every argument and the folder, speaks Korean, ends as told."""
    def __init__(self, path, more=""):
        self.path, self.log, self.end = Path(path), TEMP / (Path(path).name + ".log"), TEMP / (Path(path).name + ".end"); self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(f"""import json, os, sys
from pathlib import Path
with open({str(self.log)!r}, 'a', encoding='utf-8') as f: f.write(json.dumps([os.getcwd(), *sys.argv[1:]]) + '\\n')
if not sys.stdout.isatty(): sys.stdout.reconfigure(encoding='utf-8')  # this machine's own code page has no Korean
print('대역이 받았습니다: 다섯 대')
end = Path({str(self.end)!r})
if end.exists(): sys.exit(int(end.read_text()))
{more}""", encoding="utf-8", newline="\n")
    def calls(self): return [json.loads(l) for l in self.log.read_text("utf-8").splitlines()] if self.log.exists() else []
    def ends(self, code): self.end.write_text(str(code)) if code else self.end.unlink(missing_ok=True)
KO = "대역이 받았습니다: 다섯 대"
def took(tool, name, label, want, values, args, cwd=None, **more):
    """Right once: every argument arrives whole, in order, and Korean is readable."""
    before = len(tool.calls()); out = good(name, label, [KO, *([want] if isinstance(want, str) else want)], values, **more); new = tool.calls()[before:]
    assert [c[1:] for c in new] == [[str(a) for a in args]] and (cwd is None or Path(new[0][0]) == Path(cwd)), (name, label, new); return out
def kept(tool, name, label, want, values, **more):
    """Stops before the tool."""
    before = len(tool.calls()); out = bad(name, label, want, values, **more); assert len(tool.calls()) == before, (name, label, "the tool ran"); return out
def failed(tool, name, label, want, values, code=1, **more):
    tool.ends(code)
    try: before = len(tool.calls()); bad(name, label, want, values, **more); assert len(tool.calls()) == before + 1
    finally: tool.ends(0)

class Engine:
    """docker.exe: the first rule whose pattern fits answers. A rule may put the next set of rules in place."""
    def __init__(self):
        self.exe, self.at = Path(os.environ["ProgramFiles"]) / "Docker/Docker/resources/bin/docker.exe", TEMP / "engine"; assert not self.exe.exists(); self.exe.parent.mkdir(parents=True, exist_ok=True); self.at.mkdir()
        (TEMP / "engine.cs").write_text("""using System; using System.IO; using System.Text.RegularExpressions; class P { static int Main(string[] a) { string h = @"HERE", s = string.Join(" ", a);
File.AppendAllText(Path.Combine(h,"log"), string.Join("\\n", a) + "\\n\\n");
foreach (string line in File.ReadAllLines(Path.Combine(h,"rules"))) { string[] r = line.Split('\\t'); if (r.Length < 4 || !Regex.IsMatch(s, r[0])) continue;
byte[] b = File.ReadAllBytes(Path.Combine(h,r[2])); Stream o = Console.OpenStandardOutput(); o.Write(b,0,b.Length); o.Flush(); int code = int.Parse(r[1]);
if (code == 0 && a[0] == "cp") File.WriteAllText(a[a.Length-1], "synthetic node"); if (r[3] != "") File.Copy(Path.Combine(h,r[3]), Path.Combine(h,"rules"), true); return code; }
Console.Error.WriteLine("no rule"); return 97; } }""".replace("HERE", str(self.at)), encoding="utf-8")
        ps(f"Add-Type -TypeDefinition (Get-Content -Raw '{TEMP / 'engine.cs'}') -OutputAssembly '{self.exe}' -OutputType ConsoleApplication"); self.n = 0
    def rules(self, *rows, name="rules"):
        lines = []
        for pattern, code, text, *then in rows:
            self.n += 1; (self.at / f"o{self.n}").write_bytes(text.encode()); lines.append("\t".join((pattern, str(code), f"o{self.n}", then[0] if then else "")))
        (self.at / name).write_text("\n".join(lines) + "\n", encoding="utf-8")
    def calls(self): return [c.split("\n") for c in (self.at / "log").read_text("utf-8").split("\n\n") if c] if (self.at / "log").exists() else []
DOWN = ("^", 1, "")

def argv(e):   # NB-148b finds docker on PATH
    N, F = "NB-148b", "SaintVisionIssuance 아래에 새로 만들 폴더 이름"; v = lambda name="argv-1", image=IMAGE: {"승인된 노드 이미지의 sha256: ID": image, F: name}
    words = ["--serve", "--client-ca", "/config/client-ca.pem"]; cmd = json.dumps(words)
    rows = lambda **c: [(r"^image inspect --format \{\{\.Id\}\} " + IMAGE + "$", c.get("image", 0), "" if c.get("image") else IMAGE + "\n"), ("^create ", c.get("create", 0), "" if c.get("create") else CID + "\n"),
        (r"^inspect --format \{\{\.State\.Status\}\} \{\{\.Path\}\} " + CID, 0, c.get("state", "created /inv-node") + "\n"), (r"^inspect --format \{\{json \.Config\.Cmd\}\} " + CID, c.get("cmd", 0), cmd + "\n"), (f"^cp {CID}:/inv-node ", c.get("cp", 0), ""), (f"^rm {CID}$", c.get("rm", 0), CID + "\n")]
    old = os.environ["PATH"]; os.environ["PATH"] = str(e.exe.parent) + os.pathsep + old
    try:
        e.rules(*rows()); bad(N, "a name instead of the image number", "빈칸을 확인하세요", v(image="node:latest")); bad(N, "a folder name with a space", "빈칸을 확인하세요", v("argv 1")); assert not e.calls()
        out = good(N, "argv and the program are out, the container is gone", "NODE_ARGV_READY", v()); at = ROOT / "argv-1"
        assert (at / "argv.json").read_bytes() == (cmd + "\n").encode() and (at / "inv-node").read_text() == "synthetic node" and sha(at / "argv.json").upper() in out
        assert e.calls()[1] == ["create", "--pull", "never", "--network", "none", IMAGE, "--serve", "--client-ca", "/config/client-ca.pem", "--tls-cert", "/config/node-cert.pem", "--tls-key", "/config/node-key.pem", "--peer-policy", "/state/peer-policy.json"] and e.calls()[-1] == ["rm", CID]
        bad(N, "the folder is there", "이미 있는 폴더입니다", v())
        for i, (label, c, want) in enumerate((("the image is not here", dict(image=1), "이미지가 이 PC에 없습니다"), ("no container was made", dict(create=1), "컨테이너를 만들지 못했습니다"), ("another program", dict(state="created /other"), "컨테이너가 다릅니다"),
                ("the arguments cannot be read", dict(cmd=1), "실행 인자를 읽지 못했습니다"), ("the program cannot be copied", dict(cp=1), "실행 파일을 꺼내지 못했습니다"), ("the container stays", dict(rm=1), "임시 컨테이너를 지우지 못했습니다"))):
            e.rules(*rows(**c)); before = len(e.calls()); out = bad(N, label, want, v(f"argv-no-{i}"), ["NODE_ARGV_READY"]); made = e.calls()[before:]; assert (["rm", CID] in made) is (i > 1) and (i or not (ROOT / "argv-no-0").exists())
            if "rm" in c: assert "지우지 못한 임시 컨테이너: " + CID in out
    finally: os.environ["PATH"] = old
def old_nodes(e):
    N, a, b = "NB-169b", "1" * 64, "2" * 64; PI = re.escape(PIPE)
    def rows(*pairs): e.rules((PI + " ps -aq --no-trunc$", 0, "".join(i + "\n" for i, _ in pairs)), *((PI + r" inspect --format .* " + i, 0 if t else 1, t + "\n" if t else "") for i, t in pairs))
    rows((a, "/inv-node|exited|no|/old node"), (b, "/usr/bin/web|running|always|/web")); good(N, "one old node is off, another program runs", "OLD_NODES_OFF 1")
    assert e.calls()[-1] == [PIPE, "inspect", "--format", "{{.Path}}|{{.State.Status}}|{{.HostConfig.RestartPolicy.Name}}|{{.Name}}", b]
    rows(); good(N, "no container at all", "OLD_NODES_OFF 0")
    rows((a, "/inv-node|running|no|/old")); bad(N, "a node runs", "켜져 있는 노드 컨테이너: /old (running)", never=["OLD_NODES_OFF"])
    rows((a, "/app/inv-node|exited|unless-stopped|/old")); bad(N, "a node that starts by itself", "자동 시작이 켜진 노드 컨테이너: /old (unless-stopped)", never=["OLD_NODES_OFF"])
    rows((a, None)); bad(N, "a container cannot be read", "컨테이너를 읽지 못했습니다"); e.rules(DOWN); bad(N, "Docker does not answer", "컨테이너를 조회하지 못했습니다")
def alive(e):
    N, k, PI = "NB-205", "NB-152 목록에서 node5의 container 64자", re.escape(PIPE); ten, ep = "ten_1", OP; line = "/inv-node|running|false|0|no|2027-01-02T00:00:00Z\n"; v = {k: CID}
    def rows(first=line, cmd=f"--serve\n--tenant\n{ten}\n--node\n{NODE}\n--epoch\n{ep}\n\n", out='{"nodeId":"' + NODE + '","x":1}\n', code=0, second=line, listed=0):
        tail = [(PI + r" inspect --type=container --format \{\{range ", listed, cmd), (PI + " exec ", code, out, "later")]; e.rules((PI + r" inspect --type=container --format \{\{\.Path", 0, second), *tail, name="later"); e.rules((PI + r" inspect --type=container --format \{\{\.Path", 0, first), *tail)
    rows(); good(N, "the node answers", "FIRST_START_ALIVE " + NODE, v); got = e.calls()[-2]
    assert re.fullmatch("[0-9a-f]{64}", got.pop()) and got == [PIPE, "exec", CID, "/inv-node", "--observe-peer-policy-floor", "--fixed-layout-generation", "1", "--tenant", ten, "--node", NODE, "--epoch", ep, "--state", "/state/journal", "--peer-policy", "/state/peer-policy.json", "--tls-cert", "/config/node-cert.pem", "--tls-key", "/config/node-key.pem", "--peer-floor-nonce"], got
    bad(N, "capital letters", "컨테이너 번호 64자를", {k: CID.upper()})
    for label, c, want in (("the node is off", dict(first=line.replace("running", "exited")), "켜져 있지 않거나"), ("it was restarted", dict(first=line.replace("|0|", "|1|")), "켜져 있지 않거나"), ("no epoch in the arguments", dict(cmd=f"--tenant\n{ten}\n--node\n{NODE}\n"), "실행 인자를 읽지 못했습니다"),
            ("the arguments cannot be read", dict(listed=1), "컨테이너를 읽지 못했습니다"), ("the first record cannot be read", dict(code=1), "첫 기록을 읽지 못했습니다"), ("the record of another node", dict(out='{"nodeId":"other"}\n'), "첫 기록을 읽지 못했습니다"), ("it changed meanwhile", dict(second=line.replace("|0|", "|1|")), "보는 동안 노드가 바뀌었습니다")):
        rows(**c); bad(N, label, want, v, ["FIRST_START_ALIVE"])
    e.rules(DOWN); bad(N, "Docker does not answer", "켜져 있지 않거나", v)

def create(e):
    """NB-151c. tar.exe and Python are real; docker.exe, pc5_manager.py and the four modules of the check are stand-ins. The check's own text is the block's."""
    N, PI, repo = "NB-151c", re.escape(PIPE), TEMP / "repo c"; node, tools = ROOT / "node5", repo / "tools"; founding = json.dumps(dict(operation=OP, note="한글"), ensure_ascii=False).encode(); S = sha(founding)
    manager = Tool(tools / "pc5_manager.py", "")
    body = manager.path.read_text("utf-8")
    manager.path.write_text("import sys\ndef engine(): return [" + repr(str(e.exe)) + ", " + repr(PIPE) + "]\ndef inspect_volume(cmd): assert len(cmd) == 2\nif __name__ == '__main__':\n" + "".join("    " + l + "\n" for l in body.splitlines())
        + f"    if (Path({str(TEMP)!r}) / ('fail-' + sys.argv[1])).exists(): sys.exit('대역이 멈췄습니다')\n    import shutil\n    if sys.argv[1] == 'create-founding': shutil.copy({str(e.at / 'made')!r}, {str(e.at / 'rules')!r})\n", encoding="utf-8")
    (tools / "node_signed_layout.py").write_text("def check_volume_mount(mount, host, target): assert mount['Destination'] == target\n")
    (tools / "renewal_relay.py").write_text("import json\ndecode = json.loads\nprotected = lambda p: p\n")
    (tools / "pc5_material.py").write_text("import json\ndef inputs(folder, limits, protected): return folder\ndef check(data, node, sha, image, work, profile, program, limits):\n    assert (data.name, profile, program) == ('node5', 'training:renewable:2', '/probe')\n    return json.dumps(dict(command=['--serve', '--node', node], address='127.0.0.1', port=18555))\n")
    (ROOT / "relay.json").write_text(json.dumps(dict(nodes=dict(node5=NODE))))
    parts = {n: n.encode() for n in ("ca.pem", "node-cert.pem", "peer-policy.json", "signer.pub")} | {"founding.json": founding}
    def bundle(name, files):
        with tarfile.open(TEMP / name, "w") as out:
            d = tarfile.TarInfo("node5"); d.type, d.mode = tarfile.DIRTYPE, 0o700; out.addfile(d)
            for n, c in files.items(): t = tarfile.TarInfo("node5/" + n); t.size, t.mode = len(c), 0o600; out.addfile(t, io.BytesIO(c))
        return TEMP / name
    tar, key, limits = bundle("node5.tar", parts), TEMP / "node-key.pem", TEMP / "limits.json"; key.write_bytes(b"synthetic key"); limits.write_bytes(b'{"limits":5}')
    row = dict(Id=CID, Name="/saintvision-" + NODE.lower(), Image=IMAGE, RestartCount=0, Config=dict(Entrypoint=["/inv-node"], Cmd=["--serve", "--node", NODE], User="1000:1000"), State=dict(Status="created", StartedAt="0001-01-01T00:00:00Z"),
        HostConfig=dict(RestartPolicy=dict(Name="no"), Privileged=False, ReadonlyRootfs=True, CapDrop=["ALL"], SecurityOpt=["no-new-privileges"], NetworkMode="bridge", Memory=128 << 20, NanoCpus=500000000, PidsLimit=64, LogConfig=dict(Type="json-file", Config={"max-size": "5m", "max-file": "3"}), PortBindings={"8443/tcp": [dict(HostIp="127.0.0.1", HostPort="18555")]}),
        Mounts=[dict(Destination="/config", Type="volume", Source="x"), dict(Destination="/state", Type="volume", Source="x"), dict(Destination="/var/run/docker.sock", Type="bind", Source="/var/run/docker.sock")])
    def rules(there="none", made=row):
        vol = lambda own, more, name: e.rules((PI + " volume ls .*--filter ", 0, "sv-pc5-fixed\n" if own else ""), (PI + " volume ls ", 0, "other\n" + ("sv-pc5-fixed\n" if own is not None else "")), *more, name=name)
        inspect = (PI + " container inspect " + CID, 0, json.dumps([made]) + "\n"); create = (PI + " volume create ", 0, "sv-pc5-fixed\n", "ours"); none = (PI + " container ls ", 0, "")
        vol(True, [(PI + " container ls ", 0, CID + "\n"), inspect], "made"); vol(True, [none], "ours"); vol(None, [create, none], "none"); vol(False, [none], "other"); shutil.copy(e.at / there, e.at / "rules")
    v = {"승인된 Python의 절대 경로": PY, "후보 저장소 폴더의 절대 경로": repo, "옮겨 온 node5.tar의 절대 경로": tar, "PC3 화면에서 적은 이 묶음의 해시": sha(tar), "이 PC에서 만든 node-key.pem의 절대 경로": key, "이 노드용으로 승인된 limits.json의 절대 경로": limits, "따로 적어 둔 limits.json의 SHA-256 64자": sha(limits),
         "따로 적어 둔 창설 원문의 SHA-256 64자": S, "승인된 노드 이미지의 sha256: ID": IMAGE, "승인된 작업 이미지의 sha256: ID": WORK, "서버 설정과 같은 실행 프로필 이름": "training:renewable:2", "작업 이미지 안의 실행 파일 절대 경로": "/probe"}
    TAR, TARSHA = "옮겨 온 node5.tar의 절대 경로", "PC3 화면에서 적은 이 묶음의 해시"; no = lambda label, want, more={}: kept(manager, N, label, want, v | more, never=["NODE_CREATED"])
    rules(); no("a hash in capitals", "해시는 소문자", {TARSHA: sha(tar).upper()}); no("a name instead of the image number", "이미지 번호를 고치세요", {"승인된 노드 이미지의 sha256: ID": "node:latest"})
    was = ROOT / f"kept-{OP}-node5"; was.mkdir(); no("a folder kept for a succession", "보관한 node5 폴더가 있습니다"); was.rmdir()
    e.rules(DOWN); no("Docker does not answer", "Linux 엔진을 확인하지 못했습니다"); rules("other"); no("a volume of another founding", "이번 창설이 만든 것이 아닙니다"); rules()
    no("another bundle", "묶음의 해시가", {TARSHA: "0" * 64}); short = bundle("short.tar", {"founding.json": founding}); no("a file is missing in the bundle", "묶음 안의 파일 목록이 다릅니다", {TAR: short, TARSHA: sha(short)})
    no("another founding than noted", "준비한 폴더가", {"따로 적어 둔 창설 원문의 SHA-256 64자": "0" * 64}); assert not node.exists() and not any(c[1:3] == ["volume", "create"] for c in e.calls())
    for what, want in (("import-node5", "자료를 넣지 못했습니다"), ("create-founding", "컨테이너를 만들지 못했습니다")):
        stop = TEMP / ("fail-" + what); stop.touch(); out = bad(N, what + " fails", want, v, ["NODE_CREATED"]); assert "대역이 멈췄습니다" in out; stop.unlink()
    mark = ROOT / f"node5.new-{S[:16]}" / "imported"; assert mark.read_text() == S and sorted(p.name for p in node.iterdir()) == sorted([*parts, "node-key.pem", "limits.json"])
    create_ = [c for c in e.calls() if c[1:3] == ["volume", "create"]]; assert create_ == [[PIPE, "volume", "create", "--driver", "local", "--label", "saintvision.founding=" + S, "sv-pc5-fixed"]], create_
    good(N, "goes on where it stopped", [CID, "NODE_CREATED node5"], v); once = ["import-node5", "--sha256", S, "--image", IMAGE, "--cpu-image", WORK, "--profile", "training:renewable:2", "--executable", "/probe", "--limits-sha256", sha(limits)]
    assert [c[1:] for c in manager.calls()] == [once, once, ["create-founding"], ["create-founding"]] and {Path(c[0]) for c in manager.calls()} == {repo}, manager.calls()
    again = len(manager.calls()); good(N, "pasted again: looks only", "NODE_CREATED node5", v); assert len(manager.calls()) == again
    for label, change in (("more memory than allowed", dict(HostConfig=row["HostConfig"] | dict(Memory=1 << 30))), ("it was started before", dict(State=dict(Status="exited", StartedAt="2027-01-02T00:00:00Z"))), ("another image", dict(Image=WORK))):
        rules("made", row | change); no(label, "이번 창설의 것이 아니거나")
    rules("made"); mark.unlink(); no("a container without the note of the import", "자료를 넣었다는 기록이 없습니다"); mark.write_text("0" * 64); no("a note of another founding", "깨졌습니다"); mark.write_text(S)
    rules(); no("the volume is gone", "노드 볼륨이나 node5 폴더가 없습니다"); rules("ours"); (node / "extra").write_text("x"); no("one file more in the folder", "이 창설의 것이 아니거나"); (node / "extra").unlink()
    shutil.rmtree(node); shutil.rmtree(mark.parent); mark.parent.parent.mkdir(exist_ok=True); rules(); good(N, "in one go", "NODE_CREATED node5", v)

COPY, SLOT = TEMP / "배포 사본", "node1부터 node5 가운데 이번 한 자리"
PYTHON, AT = "승인된 Python의 절대 경로", "fieldtrial이 든 배포 사본 폴더의 절대 경로"
def copied(name, tool, v, run, more=""):
    """What every block with a deployed copy does first."""
    t = Tool(COPY / "fieldtrial" / tool, more); kept(t, name, "another tool than the block names", "다릅니다" if name != "NB-237e" else "승인된 판이 아닙니다", v); swap(name, t.path); return t
def git_copy(t, name, v, label=AT):
    (COPY / ".git").mkdir(); kept(t, name, "a Git checkout instead of the copy", "Git 저장소가 아니라", v); (COPY / ".git").rmdir()
def installs():
    base, B1 = {PYTHON: PY, AT: COPY}, "따로 적어 둔 batch.json의 SHA-256 64자"; result = ROOT / "renewal-node5" / BATCH / "results/install.json"; result.parent.mkdir(parents=True); result.write_bytes(b"{}")
    v = base | {SLOT + ". 설치": "node5", B1: BATCH}; t = copied("NB-139", "s14.py", v, None)
    out = took(t, "NB-139", "node5, and the hash of its receipt", ["INSTALL_FROM 20", "NODE_INSTALLED node5", sha(result).upper()], v, ["install", "node5", BATCH], COPY); took(t, "NB-139", "node1", "NODE_INSTALLED node1", v | {SLOT + ". 설치": "node1"}, ["install", "node1", BATCH], COPY)
    kept(t, "NB-139", "no such place", "빈칸을 확인하세요", v | {SLOT + ". 설치": "node6"}); git_copy(t, "NB-139", v); failed(t, "NB-139", "the tool stops", "설치 영수증과", v, never=["NODE_INSTALLED"]); real("NB-139", "s14.py", t.path, v)
    R = "PC4 화면에서 읽은 이번 요청의 SHA-256 64자"; v = base | {SLOT: "node4", B1: BATCH, R: "7" * 64}; t = copied("NB-142b", "s14.py", v, None)
    took(t, "NB-142b", "one signature", "SIGNED node4", v, ["sign", "node4", BATCH, "7" * 64], COPY); kept(t, "NB-142b", "a request in capitals", "빈칸을 확인하세요", v | {R: "A" * 64}); git_copy(t, "NB-142b", v); failed(t, "NB-142b", "the tool stops", "PC4의 발급 상태와", v, never=["SIGNED node4"]); real("NB-142b", "s14.py", t.path, v)
    S, P = "install 또는 finalize", "node1부터 node5 가운데 이번 갱신의 대상 한 자리"; v = base | {S: "install", B1: BATCH, P: "node2"}; t = copied("NB-187", "renewal_step.py", v, None)
    for s in ("install", "finalize"): took(t, "NB-187", s, f"RENEWAL_STEP_OK {s} node2", v | {S: s}, [s, BATCH, "node2"], COPY)
    kept(t, "NB-187", "another step", "빈칸을 확인하세요", v | {S: "close"}); git_copy(t, "NB-187", v); failed(t, "NB-187", "the tool stops", "이 자리가 끝나지 않았습니다", v, never=["RENEWAL_STEP_OK"]); real("NB-187", "renewal_step.py", t.path, v)
def closing():
    O, H = "창설 작업 번호 UUID", "따로 적어 둔 창설 원문의 SHA-256 64자"; v = {PYTHON: PY, AT: COPY, O: OP, H: "8" * 64}; t = copied("NB-168", "s12.py", v, None)
    took(t, "NB-168", "one closing", [], v, [OP, "8" * 64], COPY); kept(t, "NB-168", "another form of the number", "빈칸을 확인하세요", v | {O: OP.replace("-", "")}); git_copy(t, "NB-168", v); failed(t, "NB-168", "the tool stops", "마감을 확인하지 못했습니다", v); real("NB-168", "s12.py", t.path, v, want="S12 stopped")
def rounds():
    N = "NB-174"; S = "gather, seal, observe, round, first, scope-install, scope-finalize, boot-node1, boot-node2, boot-node3, boot-node4 가운데 하나"; H, G = "따로 적어 둔 batch.json의 SHA-256 64자. round, first, scope가 아니면 -", "observe에서 이탈이 마감돼 빠진 자리. 없으면 -"
    v = lambda s, h="-", g="-": {PYTHON: PY, AT: COPY, S: s, H: h, G: g}; t = copied(N, "sv_round.py", v("gather"), None)
    for s, h, g, args in (("gather", "-", "-", ["gather"]), ("seal", "-", "-", ["seal"]), ("observe", "-", "-", ["observe"]), ("observe", "-", "node2", ["observe", "--without", "node2"]), ("observe", "-", "node2,node4", ["observe", "--without", "node2", "--without", "node4"]), ("round", BATCH, "-", ["round", BATCH]), ("first", BATCH, "-", ["first", BATCH]),
            ("scope-install", BATCH, "-", ["scope", "install", BATCH]), ("scope-finalize", BATCH, "-", ["scope", "finalize", BATCH]), ("boot-node3", "-", "-", ["boot", "node3"])): took(t, N, s + (" without " + g if g != "-" else ""), "ROUND_STEP_OK " + s, v(s, h, g), args, COPY)
    kept(t, N, "no such step", "빈칸과 STEP을", v("boot-node5")); kept(t, N, "a round without its batch", "BATCH를 확인", v("round")); kept(t, N, "a batch where none belongs", "BATCH를 확인", v("gather", BATCH)); kept(t, N, "a place left out of another step", "빠진 자리를 확인", v("seal", "-", "node2")); kept(t, N, "a space between the places", "빠진 자리를 확인", v("observe", "-", "node2, node4"))
    git_copy(t, N, v("gather")); failed(t, N, "the tool stops", "다음 단계로 가지 않습니다", v("gather"), never=["ROUND_STEP_OK"])
    for s, h, g in (("gather", "-", "-"), ("observe", "-", "node2,node4"), ("scope-install", BATCH, "-"), ("boot-node3", "-", "-")): real(N, "sv_round.py", t.path, v(s, h, g), s)
def records():
    N, M, I, C = "NB-215b", "승인된 PC5 관리 이미지의 sha256: ID", "승인된 노드 이미지의 sha256: ID", "준비일은 prepare, NB-152 직전은 node5의 준비일 대조값 64자"; v = {PYTHON: PY, AT: COPY, M: MANAGER, I: IMAGE, C: "prepare"}; t = copied(N, "node_record_trial.py", v, None)
    for c in ("prepare", "9" * 64): took(t, N, "prepare" if c == "prepare" else "with the noted value", [], v | {C: c}, ["--slot", "node5", "--node", IMAGE, "--manager", MANAGER, "--check", c])
    kept(t, N, "a folder without its drive", "입력과 절대 경로를", v | {AT: "deployed"}); failed(t, N, "the tool stops", "창설과 기동을 진행하지 마세요", v); real(N, "node_record_trial.py", t.path, v)
def cut():
    N, R, H, L = "NB-237e", "후보 저장소 폴더의 절대 경로", "승인한 batch.json의 SHA-256 64자", "NB-237c가 낸 한 줄"; line = f"CUT_STOP_ALLOWED node5 {NODE} {BATCH} {int(time.time())}"; v = {PYTHON: PY, R: PRODUCT, AT: COPY, H: BATCH, L: line}; t = copied(N, "cut_stop.py", v, None)
    took(t, N, "the whole line arrives as one word", [], v, ["pc5", PRODUCT, BATCH, line]); kept(t, N, "the line of another batch", "빈칸을 확인하세요", v | {L: line.replace(BATCH, "6" * 64)}); kept(t, N, "the line of node4", "빈칸을 확인하세요", v | {L: line.replace("node5", "node4")})
    failed(t, N, "the tool did not order it", "끄라고 시키지 않았습니다", v, code=4); failed(t, N, "the tool does not know", "상태 미확인", v); real(N, "cut_stop.py", t.path, v)
def resume():
    N, R, S, H = "NB-237b", "후보 저장소 폴더의 절대 경로", "install 또는 finalize", "승인한 batch.json의 SHA-256 64자"; batch = "6" * 64; repo, at = TEMP / "repo r", ROOT / "renewal-node5" / batch; t = Tool(repo / "tools/pc5_manager.py"); (repo / "deploy/lan").mkdir(parents=True)
    (repo / "tools/pc5_renewal.py").write_text("import hashlib\ndef fingerprint(files): return hashlib.sha256(b''.join(files[n] for n in sorted(files))).hexdigest()\n"); (at / "finalize").mkdir(parents=True); (at / "install").mkdir(); v = lambda s, r=repo: {PYTHON: PY, R: r, S: s, H: batch}
    base = "/var/lib/docker/volumes/sv-pc5-fixed/_data"; head = ["worker", "resume-publication", "--worker-root", base + "/worker", "--bundle", f"{base}/rounds/{batch}/inspect-install"]
    took(t, N, "install", "RESUMED install", v("install"), head, repo); kept(t, N, "no permission to close", "마감 허가 파일을 확인하지 못했습니다", v("finalize"))
    files = {"commit-receipt.json": b"{}", "first-release.json": json.dumps(dict(operation=OP)).encode(), "first-release.sig": bytes(range(64))}
    for n, c in files.items(): (at / "finalize" / n).write_bytes(c)
    key = sha(b"".join(files[n] for n in sorted(files))); i = f"{base}/rounds/{batch}/finalize/{key}"
    took(t, N, "finalize, with the names the block works out", "RESUMED finalize", v("finalize"), [*head, "--commit-receipt", i + "/commit-receipt.json", "--first-operation", OP, "--first-batch-manifest", f"{base}/rounds/{batch}/inspect-install/batch.json", "--first-release", i + "/first-release.json", "--first-release-signature", i + "/first-release.sig"], repo)
    kept(t, N, "no such step", "빈칸을 확인하세요", v("close")); failed(t, N, "the tool stops", "이어 가지 못했습니다", v("install"), never=["RESUMED"]); (at / "install/scope.json").write_text("{}"); kept(t, N, "files of a second renewal", "둘째 갱신용 자료입니다", v("install")); (at / "install/scope.json").unlink()
    for s in ("install", "finalize"): out = bad(N, "the product's own program without Docker: " + s, "이어 가지 못했습니다", v(s, PRODUCT), ["usage:", "unrecognized", "RESUMED", "SyntaxError"]); say("REAL", N, B[N]["sha256"][:8], s, "|", hide(" ".join(out.split()))[:200])
def start_five():
    N, R = "NB-152", "후보 저장소 폴더의 절대 경로"; repo = TEMP / "repo s"; t = Tool(repo / "tools/node_layout_fleet.py"); F, D, E1, E2 = "SaintVisionIssuance 아래 founding.json의 절대 경로", "창설일. 창설을 시작한 UTC 시각. 예: 2027-01-10T03:00:00Z", "발급 CA가 끝나는 시각", "승인된 종료일과 교체일 가운데 가장 이른 시각"
    f = lambda d: d.strftime("%Y-%m-%dT%H:%M:%SZ"); now = datetime.now(timezone.utc).replace(microsecond=0); founding = ROOT / "founding.json"; founding.write_bytes(b"{}"); I = "승인된 노드 이미지의 sha256: ID"
    v = {PYTHON: PY, R: repo, F: founding, "따로 적어 둔 창설 원문의 SHA-256 64자": "8" * 64, I: IMAGE, D: f(now - timedelta(hours=1)), E1: f(now + timedelta(days=900)), E2: f(now + timedelta(days=200))}; args = lambda end: ["--first", "--founding", founding, "--sha256", "8" * 64, "--image", IMAGE, "--expires", end]
    took(t, N, "the earliest end is taken", ["NODE_GRANT_UNTIL " + v[E2], "FIVE_NODES_STARTED"], v, args(v[E2]), repo); far = f(now + timedelta(days=800)); start = now - timedelta(hours=1); year = f(start.replace(year=start.year + 1)) if (start.month, start.day) != (2, 29) else f(start.replace(year=start.year + 1, day=28))
    took(t, N, "no longer than one year", ["NODE_GRANT_UNTIL " + year, "FIVE_NODES_STARTED"], v | {E2: far}, args(year), repo)
    for label, c, want in (("a day that does not exist", {E1: "2027-02-30T00:00:00Z"}, "실제로 있는 UTC 시각이 아닙니다"), ("an end that is not decided", {E2: ""}, "실제로 있는 UTC 시각이 아닙니다"), ("founded in the future", {D: f(now + timedelta(hours=1))}, "4시간이 넘었습니다"), ("founded too long ago", {D: f(now - timedelta(hours=5))}, "4시간이 넘었습니다"), ("an end in the past", {E1: f(now - timedelta(days=1))}, "이미 지난 시각입니다"), ("a name instead of the image number", {I: "node:latest"}, "빈칸을 확인하세요")): kept(t, N, label, want, v | c, never=["FIVE_NODES_STARTED"])
    failed(t, N, "the tool stops", "다섯 대가 모두 켜졌는지", v, never=["FIVE_NODES_STARTED"]); out = bad(N, "the product's own program without the site", "다섯 대가 모두 켜졌는지", v | {R: PRODUCT}, ["usage:", "unrecognized", "required:", "FIVE_NODES_STARTED"]); say("REAL", N, B[N]["sha256"][:8], "|", hide(" ".join(out.split()))[:200])
def observe():
    """NB-11b says its refusals without an error, so the window's own answer stays True; only the words tell."""
    N = "NB-11b"; git = lambda *a: sp.run(["git", "-C", str(repo), *a], check=True, capture_output=True, text=True).stdout.strip(); repo = TEMP / "candidate a"; sp.run(["git", "clone", "-q", "--no-hardlinks", str(PRODUCT), str(repo)], check=True, capture_output=True)
    K = dict(T="observe_five_nodes.py 전체 경로", P="PC5의 python.exe 전체 경로", R="PC3와 같은 관측 이름", C="후보 저장소 폴더의 절대 경로", S="최종 승인 SHA 40자", I="site 폴더", O="출력 폴더"); t = Tool(TEMP / "observer tool/observe_five_nodes.py"); site, out = TEMP / "site a", TEMP / "out a"; site.mkdir(); out.mkdir(); head = git("rev-parse", "HEAD")
    v = {K["T"]: t.path, K["P"]: PY, K["R"]: "run-1", K["C"]: str(repo) + "\\", K["S"]: head, K["I"]: str(site) + "\\", K["O"]: out}
    def no(label, want, c={}): before = len(t.calls()); good(N, "REFUSED in words: " + label, "중단: " + want, v | c); assert len(t.calls()) == before
    no("another tool", "도구가 승인본과 다릅니다"); swap(N, t.path); took(t, N, "paths with a space and a last backslash", "종료 코드 0", v, ["api", "--run", "run-1", "--candidate", repo, "--site", site, "--out", out])
    no("a blank", "Run 값을 채우세요", {K["R"]: ""}); no("capitals", "Sha는 소문자", {K["S"]: head.upper()}); no("no checkout", "Candidate가 후보 저장소 폴더가 아닙니다", {K["C"]: site}); no("another commit", "후보 폴더의 커밋이 승인 SHA와 다릅니다", {K["S"]: "0" * 40}); extra = repo / "left behind.txt"; extra.write_text("x"); no("one file more", "후보 폴더에 바뀐 파일이 있습니다"); extra.unlink()
    t.ends(3); took(t, N, "the tool's own end is shown", "종료 코드 3", v, ["api", "--run", "run-1", "--candidate", repo, "--site", site, "--out", out]); t.ends(0)
    real(N, "observe_five_nodes.py", t.path, v, code=0, want="종료 코드 "); say("SEEN", N, hide(" ".join(paste(N, v)[1].split()))[:400])
def observer():
    C, H, I = AT, "승인 기록에 적힌 채운 사전 등록 사본의 SHA-256 64자", "python.org 꾸러미 세 개가 든 폴더의 절대 경로. 관측용 Python이 이미 있으면 -"; tool, seen, end = COPY / "fieldtrial/Initialize-Observer.ps1", TEMP / "observer.json", TEMP / "observer.end"; v = {C: COPY, H: "9" * 64, I: "-"}
    tool.write_text(f"param($Registration,$Sha,$Copy,$Installer)\n[IO.File]::WriteAllText('{seen}', (ConvertTo-Json @($Registration,$Sha,$Copy,$Installer)))\n'{KO}'\nif (Test-Path -LiteralPath '{end}') {{ exit 1 }}\n", encoding="utf-8-sig"); N = "NB-201"; bad(N, "another tool", "검토된 파일과 다릅니다", v); assert not seen.exists(); swap(N, tool)
    for i in ("-", TEMP / "three parts"): good(N, "without the installers" if i == "-" else "with the installers", KO, v | {I: i}); assert json.loads(seen.read_text("utf-8")) == [str(COPY / "fieldtrial/observer-registration.md"), "9" * 64, str(COPY), None if i == "-" else str(i)], seen.read_text("utf-8")
    seen.unlink(); bad(N, "a hash in capitals", "빈칸을 확인하세요", v | {H: "A" * 64}); assert not seen.exists(); end.touch(); bad(N, "the tool stops", "준비되지 않았습니다", v); end.unlink()
    N, doc = "NB-189", COPY / "fieldtrial/observer-registration.md"; doc.write_bytes(("# 사전 등록\n| 위 값을 담은 등록 값 파일의 SHA-256 | `" + "4" * 64 + "` |\n").encode()); D, P, W, K = "check, start, after 중 하나", "NB-201이 낸 Python의 절대 경로", "after에서만. start가 알려 준 창 번호 32자", "start에서만. NB-202의 LOGIN_KEYS_CHECKED 뒤의 시각. 예: 2027-01-31T05:00:00Z"
    f = lambda m: (datetime.now(timezone.utc) - timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M:%SZ"); v = {D: "check", P: PY, C: COPY, H: sha(doc), W: "", K: ""}; t = copied(N, "observer_start.py", v, None); more = ["--pin", COPY / "fieldtrial/observer-pin.json", "--pin-sha256", "4" * 64, "--copy", COPY]
    took(t, N, "check", [], v, ["check", *more]); took(t, N, "start", [], v | {D: "start", K: f(5)}, ["start", *more]); took(t, N, "after", [], v | {D: "after", W: "3" * 32}, ["after", *more, "--window", "3" * 32])
    for label, c, want in (("the login keys were checked too long ago", {D: "start", K: f(70)}, "한 시간이 지났습니다"), ("no time for the login keys", {D: "start"}, "NB-202의 시각을"), ("after without its window", {D: "after"}, "창 번호를 확인하세요"), ("another registration", {H: "0" * 64}, "승인된 것과 다릅니다"), ("another word", {D: "stop"}, "빈칸을 확인하세요")): kept(t, N, label, want, v | c)
    failed(t, N, "the tool stops", "관측 기준이나 파일을", v); doc.write_bytes("# 사전 등록\n".encode()); kept(t, N, "no value in the registration", "등록 값 파일의 해시가 없습니다", v | {H: sha(doc)})
def handed_over():
    N, D = "NB-255/PC5", TEMP / "handed over"; D.mkdir(); me = ps("[Security.Principal.WindowsIdentity]::GetCurrent().User.Value"); K = ("접근을 제한한 인수 폴더의 절대 경로", "제품 승인 커밋 40자", "제품 승인 트리 40자", "별도 승인한 PC5 approval.json의 SHA-256", "가상 디스크, 저장 드라이브와 인수 드라이브의 여유 바이트 중 최솟값")
    t = Tool(D / "receive_images.py", f"Path({str(TEMP / 'free')!r}).write_text(os.environ['SV_DESKTOP_FREE'])\n")
    for n in ("approval.json", "node-image.tar", "pc5-manager.tar"): (D / n).write_bytes(b"{}")
    lock = lambda: sp.run(["icacls", str(D), "/inheritance:r", "/grant:r", f"*{me}:(OI)(CI)F"], check=True, capture_output=True) and [sp.run(["icacls", str(p), "/reset"], check=True, capture_output=True) for p in D.iterdir()]; v = dict(zip(K, (D, "1" * 40, "2" * 40, "3" * 64, "99999999999")))
    left = "; 'LEFT ' + (Test-Path Env:SV_DESKTOP_FREE)"; kept(t, N, "others may read the folder", "소유자 외 접근 권한이 있습니다", v); lock(); kept(t, N, "another tool", "도구가 다릅니다", v); swap(N, t.path)
    took(t, N, "five words, and the free space in the environment", "LEFT False", v, ["PC5", D, "3" * 64, "1" * 40, "2" * 40], after=left); assert (TEMP / "free").read_text() == "99999999999"
    for label, c, want in (("capitals", {K[1]: "A" * 40}, "지문은 소문자로"), ("a folder without its drive", {K[0]: "handed over"}, "경로 확인"), ("no such folder", {K[0]: TEMP / "nowhere"}, "상위 폴더 확인")): kept(t, N, label, want, v | c)
    sp.run(["icacls", str(D / "approval.json"), "/grant", "*S-1-1-0:R"], check=True, capture_output=True); kept(t, N, "others may read one file", "소유자 외 접근 권한이 있습니다", v); lock(); (D / "pc5-manager.tar").rename(TEMP / "away.tar"); kept(t, N, "a file is missing", "pc5-manager.tar", v); (TEMP / "away.tar").rename(D / "pc5-manager.tar"); lock()
    failed(t, N, "the tool stops", "중단 3", v, code=3); real(N, "receive_images.py", t.path, v)
def screen():
    at = LOCAL / "SaintVisionScreen"; at.mkdir(); t = Tool(at / "screen.py", "import time\nprint('SCREEN READY', flush=True)\ntry:\n    time.sleep(60)\nexcept KeyboardInterrupt: print('SCREEN STOPPED')\n"); N, pin = "NB-199d", "3" * 64; line = B[N]["text"]; assert line.count("''") == 2
    def fill(p): TEXT[N] = line.replace("''", "'" + PY + "'", 1).replace("''", "'" + p + "'", 1)
    fill(pin); got, out = paste(N, answers=[("SCREEN READY", "\x03")]); assert KO in out and "SCREEN STOPPED" in out and [c[1:] for c in t.calls()] == [[pin]], (got, hide(out)[-900:]); say("OK", N, B[N]["sha256"][:8], "opens, and Ctrl+C closes it; the window answers", got)
    shutil.copy(HERE / "real/portal_screen.py", at / "screen.py"); [shutil.copy(HERE / "real" / n, at) for n in ("portal_bundle.py", "portal_pc5.py")]; bad(N, "the real program without its seal", "SCREEN STOP FileNotFoundError"); (at / "screen.json").write_bytes(b"{}"); bad(N, "the real program with another seal", "SCREEN STOP ")
    N = "NB-199e"; good(N, "both ports are free", "SCREEN LOCAL CLOSED")
    for port in (18081, 18443):
        with socket.socket() as s: s.bind(("127.0.0.1", port)); s.listen(); bad(N, f"port {port} is still open", "연결이 남았습니다", never=["SCREEN LOCAL CLOSED"])
def trust():
    """NB-199a's second block. Windows asks before it trusts a root; the answer is given to that question's own window."""
    N, at = "NB-199a.2", LOCAL / "SaintVisionScreen"; at.mkdir(exist_ok=True); cer = at / "localhost.cer"; thumb = ps(f"$c=New-SelfSignedCertificate -DnsName localhost -CertStoreLocation Cert:\\CurrentUser\\My; Export-Certificate -Cert $c -FilePath '{cer}' | Out-Null; $c.Thumbprint"); user = ctypes.WinDLL("user32"); user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    there = lambda: ps(f"Test-Path Cert:\\CurrentUser\\Root\\{thumb}") == "True"; seen = []
    def press(key, over):
        kind = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def look(h, _):
            name, title = ctypes.create_unicode_buffer(64), ctypes.create_unicode_buffer(200); user.GetClassNameW(h, name, 64); user.GetWindowTextW(h, title, 200)
            if name.value == "#32770" and user.IsWindowVisible(h) and user.GetDlgItem(h, key): seen.append(title.value); user.PostMessageW(h, 0x0111, key, 0)
            return True
        while not over.wait(.5): user.EnumWindows(kind(look), 0)
    bad(N, "another certificate", "인증서 지문", {"$Leaf": "0" * 64}); assert not there()
    for label, key in (("the person says No", 7), ("the person says Yes", 6)):
        over = threading.Event(); w = threading.Thread(target=press, args=(key, over), daemon=True); w.start()
        try: got, out = paste(N, {"$Leaf": sha(cer)}, limit=90)
        finally: over.set(); say("SEEN questions", len(seen), sorted(set(seen)))
        assert seen and there() is (key == 6) and bool(got) is (key == 7), (label, got, hide(out)[-900:]); say("OK" if key == 6 else "REFUSED", N, B[N]["sha256"][:8], label)

def part(f, *a):
    """One failing block does not hide the others. Any failure fails the job."""
    t = time.monotonic()
    try: f(*a)
    except Exception as e: FAILED.append(f.__name__); say("WRONG", f.__name__, hide(str(e))[:2600], *(f"{x.lineno}" for x in traceback.extract_tb(e.__traceback__)[-4:]))
    say("DONE", f.__name__, round(time.monotonic() - t, 1))
def main():
    own_files(); os.environ.pop("PSModulePath", None); os.environ.pop("PYTHONUTF8", None); TEMP.mkdir(); COPY.mkdir(); (COPY / "fieldtrial").mkdir(); ROOT.mkdir()
    me = ps("[Security.Principal.WindowsIdentity]::GetCurrent().User.Value"); sp.run(["icacls", str(ROOT), "/inheritance:r", "/grant:r", f"*{me}:(OI)(CI)F"], check=True, capture_output=True)
    version = ps("$PSVersionTable.PSVersion.ToString()"); say("FACT PowerShell", version, "| code page 949 in the window | Python", sp.run([PY, "-V"], capture_output=True, text=True).stdout.strip(), "| product", os.environ["GITHUB_SHA"][:8]); assert version.startswith("5.1.")
    for n in ("tools", "deploy/lan", "contracts/proposed/fleet5-node-ca-r3"): shutil.copytree(PRODUCT / n, COPY / n)
    which = sys.argv[1]
    if which == "engine": e = Engine(); [part(f, e) for f in (argv, old_nodes, alive, create)]
    else: [part(f) for f in dict(renewal=(installs, rounds, cut, resume), founding=(closing, records, start_five, observe), owner=(observer, handed_over, screen, trust))[which]]
    assert not FAILED, FAILED
    say("PC5 window PASS", which)
if __name__ == "__main__": main()
