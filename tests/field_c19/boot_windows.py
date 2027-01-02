"""NB-235a and NB-235c on Windows PowerShell: the real signing tool, a real encrypted key and a stand-in for docker.exe."""
from datetime import datetime, timedelta, timezone
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from keys_windows import BLOCKS, REPO, TRUST, own_files
from screen import typed

TEMP, PHRASE = Path(os.environ["RUNNER_TEMP"]), "synthetic phrase 235"
NODE, NODE5, CID = "nod_" + "0" * 25 + "2", "nod_" + "0" * 25 + "5", "c" * 64
TENANT, EPOCH = "12345678-1234-4234-8234-123456789012", "12345678-1234-4234-8234-123456789013"
PURPOSE = "saintvision/node-host-boot/v1"


def console(args, answers=()):
    """Each answer is typed once, when its own question is on the screen."""
    import winpty
    child = winpty.PtyProcess.spawn(args, dimensions=(50, 2000))
    got, left, seen = "", list(answers), 0
    while child.isalive():
        try:
            got += child.read(4096)
        except EOFError:
            break
        if left and left[0][0] in got[seen:]:
            seen = len(got)
            child.write(left.pop(0)[1] + "\r")
    child.wait()
    assert PHRASE not in got
    return child.exitstatus, got


def paste(name, values, answers=()):
    text = BLOCKS[name]["text"]
    for old, new in values.items():
        assert text.count("'<" + old + ">'") == 1, old
        text = text.replace("'<" + old + ">'", "'" + str(new) + "'")
    code, out = typed(text, answers)
    assert PHRASE not in out
    print("PASTED", name, code, flush=True)
    return code, out


def engine():
    """docker.exe stand-in: a list of running containers, one description, and a log of what was asked."""
    root = Path(os.environ["ProgramFiles"])  # Windows sets this for every program, so the stand-in goes to the real place
    assert not (root / "Docker/Docker/resources/bin/docker.exe").exists()
    (root / "Docker/Docker/resources/bin").mkdir(parents=True, exist_ok=True)
    exe, here = root / "Docker/Docker/resources/bin/docker.exe", TEMP / "engine"
    here.mkdir()
    source = """using System; using System.IO; class P { static int Main(string[] a) { string h = @"HERE"; string w = a[1];
File.AppendAllText(Path.Combine(h,"log"), string.Join(" ", a) + "\\n");
if (File.Exists(Path.Combine(h,"down"))) return 1;
if (w == "ps") Console.Write(File.ReadAllText(Path.Combine(h,"on")));
else if (w == "inspect") Console.Write(File.ReadAllText(Path.Combine(h,"inspect")));
else if (w == "stop") File.WriteAllText(Path.Combine(h,"on"), ""); else return 2; return 0; } }""".replace("HERE", str(here))
    code = TEMP / "engine.cs"
    code.write_text(source, encoding="utf-8")
    subprocess.run(["powershell.exe", "-NoProfile", "-Command", f"Add-Type -TypeDefinition (Get-Content -Raw '{code}') -OutputAssembly '{exe}' -OutputType ConsoleApplication"], check=True)
    (here / "on").write_text("")
    return here


def clocks():
    """NB-239b with ssh.exe exchanged for a program that answers like the read-only account: one answer a call."""
    here = TEMP / "clock"
    here.mkdir()
    source = """using System; using System.IO; class P { static int Main(string[] a) { string h = @"HERE"; string at = a[a.Length-2].Split('@')[1];
if (a[a.Length-1] != "host" || !a[a.Length-2].StartsWith("sv-read@")) return 2; string f = Path.Combine(h, at); if (!File.Exists(f)) return 255;
string[] w = File.ReadAllText(f).Split(' '); Console.Write(DateTime.UtcNow.AddSeconds(double.Parse(w[0])).ToString("yyyy-MM-ddTHH:mm:ssZ") + "\\nhost\\nNTPSynchronized=" + w[1] + "\\n"); return 0; } }""".replace("HERE", str(here)).replace("\\\\", "\\")
    exe, code = here / "ssh.exe", here / "ssh.cs"
    code.write_text(source, encoding="utf-8")
    subprocess.run(["powershell.exe", "-NoProfile", "-Command", f"Add-Type -TypeDefinition (Get-Content -Raw '{code}') -OutputAssembly '{exe}' -OutputType ConsoleApplication"], check=True)
    (TRUST / "relay.json").write_text(json.dumps(dict(hosts={f"node{n}": dict(host=f"10.0.0.{n}") for n in range(1, 5)})), encoding="utf-8")
    real, BLOCKS["NB-239b"] = BLOCKS["NB-239b"], dict(BLOCKS["NB-239b"])
    path = '"$env:SystemRoot\\System32\\OpenSSH\\ssh.exe"'
    assert real["text"].count(path) == 1
    BLOCKS["NB-239b"]["text"] = real["text"].replace(path, f"'{exe}'")
    put = lambda n, text: (here / f"10.0.0.{n}").write_text(text)
    values = {"켤 자리. 여러 대면 한 칸 띄움. 예: node1 node2": "node1 node2", "조회 전용 열쇠 파일의 절대 경로": here / "key"}
    for n in (1, 2, 3):
        put(n, "0 yes")
    code, out = paste("NB-239b", values)
    assert code == 0 and "CLOCK_OK node1" in out and "CLOCK_OK node2" in out, out[-800:]
    for label, text, said in (("ahead", "8 yes", "시각이 PC3과 다릅니다"), ("behind", "-8 yes", "시각이 PC3과 다릅니다"), ("not synchronized", "0 no", "읽지 못했거나"), ("no answer", None, "읽지 못했거나")):
        (here / "10.0.0.2").unlink() if text is None else put(2, text)
        code, out = paste("NB-239b", values)
        assert code and said in out.replace("\r\n", "") and "CLOCK_OK node2" not in out, (label, out[-800:])
        print("REFUSED clock", label, flush=True)


def main():
    own_files()
    os.environ.pop("PSModulePath", None)
    subprocess.run(["powershell.exe", "-NoProfile", "-Command", r"""
      $r=Join-Path $env:USERPROFILE 'SaintVisionIssuance'; $me=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
      foreach($d in @($r,(Join-Path $r 'writer-operator'),(Join-Path $r 'handover'))){ New-Item -ItemType Directory $d | Out-Null; icacls $d /inheritance:r /grant:r "*${me}:(OI)(CI)F" | Out-Null }"""], check=True)
    ask = ("password: ", PHRASE)
    code, out = console([sys.executable, str(REPO / "tools/node_writer_evidence.py"), "keygen"], [ask, ask])
    assert code == 0 and "keygen OK" in out, out[-500:]
    from cryptography.hazmat.primitives.serialization import load_pem_public_key
    public = load_pem_public_key((TRUST / "writer-operator/operator.pub").read_bytes())
    here = engine()
    stand_in = TEMP / "stand-in"
    (stand_in / "tools").mkdir(parents=True)
    (stand_in / "tools/pc5_manager.py").write_text(f"import sys\nassert sys.argv[1:] == ['start']\nopen({str(here / 'on')!r}, 'w').write({'d' * 64!r})\n", encoding="utf-8")
    step = lambda s, **other: {"stop, check, start 가운데 하나": s, "승인된 Python의 절대 경로": sys.executable, "후보 저장소 폴더의 절대 경로": stand_in, "따로 적어 둔 node5의 노드 ID": NODE5, **other}
    on = lambda *ids: (here / "on").write_text("".join(i + "\n" for i in ids))
    about = lambda path="/inv-node", node=NODE5, policy="no": (here / "inspect").write_text(json.dumps([dict(Path=path, Args=["--node", node], HostConfig=dict(RestartPolicy=dict(Name=policy)))]))

    target = dict(tenant=TENANT, epoch=EPOCH, node=NODE, container=CID, previous=None, layout="1" * 64, host="2" * 64, policy="3" * 64, certificate="4" * 64)

    def grant(age=2, **change):
        seen = datetime.now(timezone.utc) - timedelta(seconds=age)
        doc = dict(purpose=PURPOSE, target=target, observed=seen.isoformat(), expires=(seen + timedelta(minutes=5)).isoformat())
        doc.update(change)
        return (json.dumps(doc, sort_keys=True, separators=(",", ":")) + "\n").encode()

    def turn(raw, **other):
        return {"승인된 Python의 절대 경로": sys.executable, "후보 저장소 폴더의 절대 경로": REPO, "승인된 boot_sign.py의 절대 경로": REPO / "tests/field_c19/boot_sign.py",
                "node1부터 node4 가운데 이번 한 자리": "node2", "조직 UUID": TENANT, "복구 세대 UUID": EPOCH, "따로 적어 둔 그 자리의 노드 ID": NODE, "노드 화면에서 적은 컨테이너 ID 64자": CID,
                "PC3 화면의 BOOT_GRANT 뒤의 글자 전체. 파일로 나르면 relay": base64.b64encode(raw).decode(), "PC3 화면의 BOOT_GRANT_SHA 64자": hashlib.sha256(raw).hexdigest(), **other}
    sign = ("SIGN node2", "SIGN node2")
    signatures = lambda: sorted((TRUST / "handover").glob("boot-*/grant.sig"))

    def no(label, raw, answers=(), said="", **other):
        before = signatures()
        code, out = paste("NB-235a", turn(raw, **other), answers)
        assert code and "BOOT_SIGNATURE" not in out and said in out.replace("\r\n", "") and signatures() == before, (label, code, out[-1200:])
        print("REFUSED", label, flush=True)

    # NB-235c first: the node on PC5 has to be off before anything is signed.
    on("d" * 64)
    about()
    no("the node on PC5 is on", grant(), said="켜진 컨테이너가 있거나")
    code, out = paste("NB-235c", step("check"))
    assert code and "PC5_NODE_OFF" not in out
    for label, change in (("another program", dict(path="/usr/bin/other")), ("another node", dict(node=NODE)), ("starts by itself", dict(policy="always"))):
        about(**change)
        code, out = paste("NB-235c", step("stop"))
        assert code and (here / "on").read_text(), (label, out[-600:])
    about()
    on("d" * 64, "e" * 64)
    code, out = paste("NB-235c", step("stop"))
    assert code and "아무것도 멈추지" in out and " stop " not in (here / "log").read_text(), out[-600:]
    on("d" * 64)
    code, out = paste("NB-235c", step("stop"))
    assert code == 0 and "PC5_NODE_OFF" in out and f"stop -t 60 {'d' * 64}" in (here / "log").read_text(), out[-600:]
    for s in ("stop", "check"):
        code, out = paste("NB-235c", step(s))
        assert code == 0 and "PC5_NODE_OFF" in out, out[-600:]
    (here / "down").touch()
    code, out = paste("NB-235c", step("check"))
    assert code and "PC5_NODE_OFF" not in out, out[-600:]
    no("Docker Desktop cannot be read", grant(), said="켜진 컨테이너가 있거나")
    (here / "down").unlink()

    no("another purpose", grant(purpose="saintvision/founding-first-start/v1"), said="감독 등록용이 아닙니다")
    no("another hash", grant(), said="적은 해시와 다릅니다", **{"PC3 화면의 BOOT_GRANT_SHA 64자": "0" * 64})
    no("another node", grant(target=dict(target, node="nod_" + "1" * 26)), said="다릅니다: node")
    no("another container", grant(target=dict(target, container="d" * 64)), said="다릅니다: container")
    no("another generation", grant(target=dict(target, epoch=TENANT)), said="다릅니다: epoch")
    no("one field more", grant(target=dict(target, extra="x")), said="항목이 다릅니다")
    no("another spelling", grant().replace(b'":', b'": ', 1), said="표기가 다릅니다")
    no("five minutes passed", grant(age=301), said="만료됐거나")
    no("too little time left", grant(age=250), said="만료됐거나")
    no("longer than five minutes", grant(expires=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()), said="5분이 아닙니다")
    no("from the future", grant(age=-60), said="시계를 확인")
    no("not confirmed", grant(), [("SIGN node2", "SIGN node1")], said="확인하지 않았습니다")
    no("another password", grant(), [sign, ("password: ", "another phrase")], said="암호를 확인")
    raw = grant()
    folder = TRUST / "handover" / ("boot-" + hashlib.sha256(raw).hexdigest())
    no("half of the letters", raw, said="온전하지 않습니다", **{"PC3 화면의 BOOT_GRANT 뒤의 글자 전체. 파일로 나르면 relay": base64.b64encode(raw).decode()[:-3]})
    assert not folder.exists()
    folder.mkdir()
    (folder / "grant.json").write_bytes(grant(age=1))
    no("another grant is already in that folder", raw, said="다른 확인이 이미 있습니다")
    (folder / "grant.json").unlink()
    code, out = paste("NB-235a", turn(raw), [sign, ask])  # an empty folder left by a turn that was cut
    assert code == 0 and "BOOT_SIGNED node2" in out, out[-1200:]
    (folder / "grant.sig").unlink()
    (folder / "grant.json").unlink()
    folder.rmdir()
    no("another tool", grant(), said="승인된 파일과 다릅니다", **{"승인된 boot_sign.py의 절대 경로": REPO / "README.md"})
    raw = grant()
    code, out = paste("NB-235a", turn(raw), [sign, ask])
    assert code == 0 and "BOOT_SIGNED node2" in out, out[-1200:]
    made, = signatures()
    assert made.read_bytes().hex() in out.replace("\r\n", "")
    public.verify(made.read_bytes(), PURPOSE.encode() + b"\0" + raw)
    # The other way: the window of NB-174 has put the grant there and takes the signature away.
    raw = grant()
    folder, by_relay = TRUST / "handover" / ("boot-" + hashlib.sha256(raw).hexdigest()), {"PC3 화면의 BOOT_GRANT 뒤의 글자 전체. 파일로 나르면 relay": "relay"}
    no("nothing was carried", raw, said="온 확인이 없습니다", **by_relay)
    assert not folder.exists()
    folder.mkdir()
    (folder / "grant.json").write_bytes(grant(age=1))
    no("another file was carried", raw, said="적은 해시와 다릅니다", **by_relay)
    (folder / "grant.json").write_bytes(raw)
    code, out = paste("NB-235a", turn(raw, **by_relay), [sign, ask])
    assert code == 0 and "BOOT_SIGNED node2" in out, out[-1200:]
    public.verify((folder / "grant.sig").read_bytes(), PURPOSE.encode() + b"\0" + raw)
    about(node=NODE)
    code, out = paste("NB-235c", step("start"))
    assert code and "PC5_NODE_ON" not in out and "승인된 node5 하나인지" in out.replace("\r\n", ""), out[-600:]
    on()
    about()
    code, out = paste("NB-235c", step("start"))
    assert code == 0 and "PC5_NODE_ON" in out, out[-600:]
    clocks()
    print("boot windows PASS")


if __name__ == "__main__":
    main()
