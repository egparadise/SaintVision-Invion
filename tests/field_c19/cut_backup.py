"""The backup before the first renewal, cut in thirteen places and carried on with NB-210 to NB-212. The founding, the nodes, age,
the dump and the product's programs are real. One machine stands in for five, so three sources read their own settings in a mount
namespace; PowerShell runs on Linux and only what Windows provides is answered here."""
from base64 import b64decode
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import time

from psycopg.conninfo import conninfo_to_dict

from common import PY, REPO, Site, note, run
from field_lines import LOGIN
from first_start import WORK, flat
from founding_linux import TRUST, canonical, digest
from node_founding_backup import names as names_of
from terminal import block

HOME = Path("/root/cut-backup")
ISSUE = HOME / "user/SaintVisionIssuance"
ENTRY, HERE = "/opt/saintvision/founding-backup-endpoint", TRUST / "founding-backup.json"
CUT, REACHED, CALLS = HOME / "cut", HOME / "reached", HOME / "calls"

PC5 = '''#!{py} -B
import builtins, json, sys
from pathlib import Path
assert sys.argv[1:3] == ["-B", "tools/node_founding_backup_relay.py"], sys.argv
sys.argv = sys.argv[2:]
open("{home}/calls", "a").write(sys.argv[1] + "\\n")
sys.path[:0] = ["{repo}/tools", "{repo}/deploy/lan"]
import node_bootstrap_windows as windows, node_writer_evidence as evidence, node_founding_backup_relay as relay
from cryptography.hazmat.primitives.serialization import load_pem_private_key
windows.TRUST, windows.secure = Path("{issue}"), lambda path, **_: Path(path).resolve(strict=True)
relay.commands = lambda cfg: json.loads(Path("{home}/routes.json").read_text())
evidence.operator_key = lambda: load_pem_private_key(Path("/root/field-nodes/operator.pem").read_bytes(), None)
shown = []
plain = builtins.print
def seen(*words, **kw):
    if words[:1] == ("Inventory SHA256",): shown.append(words[1])
    plain(*words, **kw)
builtins.print = seen
builtins.input = lambda text: (plain(text, shown[-1]), shown[-1])[1]
try: relay.main()
except Exception as exc: sys.exit("Backup not confirmed: " + type(exc).__name__)
'''

# What the relay calls for PC4. It stops the answer where the test says, as a lost connection would.
PC4 = '''#!/bin/sh
at="$(cat {home}/cut 2>/dev/null)"
case "$at:$1" in
  store:*) exec {py} -EsB {repo}/tests/field_c19/store_cut.py "$at" "$@";;
  draft-before:draft) touch {home}/reached; exec sleep 900;;
  draft-after:draft|finish-after:finish) {login} {entry} "$@" >/dev/null || exit 1; touch {home}/reached; exec sleep 900;;
esac
exec {login} {entry} "$@"
'''
SOURCE = '''#!/bin/sh
if [ "$(cat {home}/cut 2>/dev/null):$4" = sending:db ]; then {own} "$@" | head -c 5000; touch {home}/reached; exec sleep 900; fi
exec {own} "$@"
'''
WIN32 = '''function Get-CimInstance { Get-ChildItem /proc | Where-Object Name -match '^[0-9]+$' | ForEach-Object {
  try { [pscustomobject]@{ CommandLine = [IO.File]::ReadAllText("/proc/$($_.Name)/cmdline").Replace([string][char]0, ' ') } } catch {} } }
'''


def program(path, text):
    path.write_text(text)
    path.chmod(0o700)


def start(name, values):
    """The block text in PowerShell, in its own session."""
    script = HOME / (name + ".ps1")
    script.write_text(WIN32 + block(name, values), encoding="utf-8")
    out = (HOME / (name + ".out")).open("wb")
    return subprocess.Popen(["pwsh", "-NoProfile", "-NonInteractive", "-File", str(script)], stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True,
                            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root", "USERPROFILE": str(HOME / "user"), "NO_COLOR": "1", "POWERSHELL_TELEMETRY_OPTOUT": "1"})


def pwsh(name, values):
    child = start(name, values)
    code = child.wait(timeout=600)
    return code, (HOME / (name + ".out")).read_text(errors="replace")


def last(out, word):
    found = re.findall(r"(?m)^(" + word + r" .*?)\r?$", out)
    assert len(found) == 1, (word, out[-800:])
    return found[0]


def cut_backup(self, doc):
    sources = setup(self, doc)
    sha, op = digest(canonical(doc)), doc["operation"]
    founding = ISSUE / "node5/founding.json"
    at = {"승인된 founding.json의 절대 경로": founding, "따로 적어 둔 창설 원문의 SHA-256 64자": sha}
    given = {**at, "승인된 Python의 절대 경로": HOME / "pc5-python", "후보 저장소 폴더의 절대 경로": REPO}
    first, pinned = HOME / "custody/first", TRUST / "first-release-inventories" / (op + ".sha256")

    def look(word):
        code, out = pwsh("NB-210", at)
        assert code == 0, out[-800:]
        note("OK NB-210", word)
        return last(out, word)

    def go(said, work, copy="none"):
        return {**given, "PC5 백업 작업 폴더의 절대 경로": ISSUE / work, "앞 블록의 마지막 줄 전체": said, "COPY 뒤의 글자. 없으면 none": copy}

    def stop_at(place, name, values, t=None, wanted=0):
        """Start the block, wait for the place, and end PC5's side at once."""
        CUT.write_text(place)
        REACHED.unlink(missing_ok=True)
        child = start(name, values)
        end = time.monotonic() + 300
        while not REACHED.exists():
            assert child.poll() is None and time.monotonic() < end, (HOME / (name + ".out")).read_text(errors="replace")[-900:]
            time.sleep(0.2)
        if t:  # PC4 is still receiving: neither side may go on
            code, out = pwsh("NB-210", at)
            assert code and flat("백업 명령이 아직 돌고 있습니다") in flat(out), out[-500:]
            note("REFUSED NB-210 while the backup runs")
            before = HERE.read_bytes()
            t.no("while PC4 receives", "NB-211", pc4("PC5_BACKUP_NOT_COMPLETE " + op), "아직 돌고 있습니다", 1)
            assert HERE.read_bytes() == before
        os.killpg(child.pid, signal.SIGKILL)
        child.wait()
        CUT.unlink()
        end = time.monotonic() + 60
        while subprocess.run(["pgrep", "-f", "node_founding_backup.py|founding-backup-endpoint"], stdout=subprocess.DEVNULL).returncode == 0:
            assert time.monotonic() < end, "a program of the backup stayed"
            time.sleep(0.5)
        note("FACT cut at", place, "files on PC4", len(list(Path(json.loads(HERE.read_bytes())["folder"]).iterdir())), "pinned", pinned.exists())

    def killed(place, values, files, pin=False):
        """PC4's program itself is killed at this place of store(). What stays is checked by name."""
        CUT.write_text(place)
        REACHED.unlink(missing_ok=True)
        code, out = pwsh("NB-212", values)
        CUT.unlink()
        assert code and "Backup not confirmed" in out and REACHED.exists(), out[-900:]
        folder = Path(json.loads(HERE.read_bytes())["folder"])
        assert ({p.name for p in folder.iterdir()} - names_of(doc), pinned.exists()) == (set(files), pin), (place, sorted(p.name for p in folder.iterdir()), pinned.exists())
        note("CUT", place, "left on PC4:", *(files or ["neither list nor signature"]), "pin" if pin else "no pin")
        return folder

    def pc4(said, pin=sha):
        return {"따로 적어 둔 창설 원문의 SHA-256 64자": pin, "NB-210의 마지막 줄 전체": said}

    def turned(t, old):
        """NB-211 gave a new folder: what was there is kept whole, and only the folder changed."""
        was, held = HERE.read_bytes(), {p.name: digest(p.read_bytes()) for p in old.iterdir()}
        kept = set(TRUST.glob("founding-backup.json.stopped-*"))
        out = t.ok("NB-211", pc4(look("PC5_BACKUP_NOT_COMPLETE")), "PC4_BACKUP_FOLDER_READY")
        now = json.loads(HERE.read_bytes())
        new = Path(now["folder"])
        assert {**now, "folder": 0} == {**json.loads(was), "folder": 0} and new != old and not any(new.iterdir()) and new.stat().st_mode & 0o777 == 0o700
        copy, = set(TRUST.glob("founding-backup.json.stopped-*")) - kept
        aside = old.with_name(old.name + ".stopped-" + copy.name.rsplit("-", 1)[1])
        assert copy.read_bytes() == was and not old.exists() and {p.name: digest(p.read_bytes()) for p in aside.iterdir()} == held
        assert HERE.stat().st_mode & 0o777 == 0o600 and HERE.stat().st_uid == 0 and not pinned.exists()
        return last(out, "PC4_BACKUP_FOLDER_READY"), new, aside

    with Site() as t:
        # 1. Cut while the database is on its way to PC4. The folder is the one NB-192 made.
        end = json.loads(HERE.read_bytes())["expires"]
        stop_at("sending", "NB-212", go("PC4_BACKUP_FOLDER_READY " + op + " " + end, "work-1"), t)
        names = {p.name for p in first.iterdir()}
        assert "control-db.dump" in names and "backup.json" not in names and len(names) < 11 and not any((ISSUE / "work-1").iterdir())
        code, out = pwsh("NB-212", go("PC4_BACKUP_FOLDER_READY " + op + " " + end, "work-same"))
        assert code and "Backup not confirmed" in out and not (ISSUE / "work-same/backup.json").exists()
        note("FACT the same PC4 folder again: refused by the product, as reported")
        refusals(t, pc4, first, pinned, op, doc)
        said, second, aside = turned(t, first)
        # The same paste once more, and after a stop between the new setting and the old folder's name.
        os.rename(aside, first)
        for name in ("part", "new"):  # PC4 lost power while it wrote either copy
            (TRUST / f"founding-backup.json.{name}-20260101T000000Z").touch(mode=0o600)
        assert last(t.ok("NB-211", pc4("PC5_BACKUP_NOT_COMPLETE " + op), "보관: " + str(aside)), "PC4_BACKUP_FOLDER_READY") == said
        assert json.loads(HERE.read_bytes())["folder"] == str(second) and aside.exists() and not first.exists()
        note("OK NB-211 again changes nothing and finishes the name")
        code, out = pwsh("NB-212", go(said, "work-1"))
        assert code and flat("작업 폴더가 이미 있습니다") in flat(out)
        # 2. All eleven are on PC4, nothing is complete.
        stop_at("draft-before", "NB-212", go(said, "work-2"))
        assert len(list(second.iterdir())) == 11
        (ISSUE / "work-2/backup.json").write_bytes(b'{"backups":{')  # PC5 lost power while it wrote the list
        (second / "backup.json").write_bytes(b"")  # and PC4 too
        (second / "backup.json").chmod(0o600)
        said, third, _ = turned(t, second)
        # 3. PC4 dies while it stores the list, just before its name and just after it. PC5 never got it.
        said = turned(t, killed("store:backup.json:write", go(said, "work-3a"), []))[0]
        said = turned(t, killed("store:backup.json:before", go(said, "work-3b"), []))[0]
        third = killed("store:backup.json:after", go(said, "work-3c"), ["backup.json"])
        made = (third / "backup.json").read_bytes()
        before = HERE.read_bytes(), sorted(p.name for p in third.parent.iterdir())
        out = t.ok("NB-211", pc4(look("PC5_BACKUP_NOT_COMPLETE")), "PC4_BACKUP_COMPLETE " + digest(made) + " " + op)
        assert (HERE.read_bytes(), sorted(p.name for p in third.parent.iterdir())) == before
        copy, said = last(out, "COPY").split(" ")[1], last(out, "PC4_BACKUP_COMPLETE")
        assert b64decode(copy) == made
        code, out = pwsh("NB-212", go(said, "work-bad", copy[:-8] + "AAAAAAA="))
        assert code and not (ISSUE / "work-bad").exists()
        note("REFUSED NB-212 a changed copy")
        # The same list again on PC4, its answer lost.
        stop_at("draft-after", "NB-212", go(said, "work-4", copy))
        # The signature and the pin, each at the three places. Every try goes on with the same list.
        listed, sig = ["backup.json"], ["backup.json", "backup.sig"]
        said = look("PC5_BACKUP_COMPLETE")
        again = go(said, "work-4")

        def stuck(path, word):
            """A cut file is never replaced, by the fixed product either. NB-211 does not take it over."""
            held = path.read_bytes()
            for _ in range(2):
                code, out = pwsh("NB-212", again)
                assert code and "Backup not confirmed" in out and path.read_bytes() == held
            t.no("a list PC5 holds whole", "NB-211", pc4(look("PC5_BACKUP_COMPLETE")), "완성된 것이 있으면", 2)
            note("REFUSED NB-212 twice,", word, len(held), "bytes stay as they were")
            path.unlink()  # only this test does this, to go on
        killed("store:old:backup.sig:write", again, sig)
        stuck(third / "backup.sig", "before the fix: the cut signature")
        for place in ("write", "before"):
            killed("store:backup.sig:" + place, again, listed)
        killed("store:backup.sig:after", again, sig)
        signed = (third / "backup.sig").stat().st_ino
        killed("store:old:pin:write", again, sig, True)
        stuck(pinned, "before the fix: the cut pin")
        for place in ("write", "before"):
            killed("store:pin:" + place, again, sig)
        killed("store:pin:after", again, sig, True)
        assert (third / "backup.sig").stat().st_ino == signed
        # 4. Signed and pinned on PC4, the answer lost.
        stop_at("finish-after", "NB-212", again)
        assert pinned.read_text() == digest(made)
        whole = {p.name: (digest(p.read_bytes()), p.stat().st_ino) for p in third.iterdir()}
        said = look("PC5_BACKUP_COMPLETE")
        assert said == "PC5_BACKUP_COMPLETE " + digest(made) + " " + op
        t.no("PC5 has the whole list", "NB-211", pc4(said), "완성된 것이 있으면", 2)
        code, out = pwsh("NB-212", go(said, "work-4"))
        assert code == 0 and "Verified and pinned " + digest(made) in out and "FOUNDING_BACKUP_PINNED " + op in out, out[-900:]
        note("OK NB-212")
        assert {p.name: (digest(p.read_bytes()), p.stat().st_ino) for p in third.iterdir()} == whole and len(whole) == 13 and pinned.read_text() == digest(made)
        for path in (third / "backup.json", third / "backup.sig", pinned):
            info = path.lstat()
            assert (stat.S_IMODE(info.st_mode), info.st_uid, info.st_nlink) == (0o600, 0, 1)
    assert CALLS.read_text().split() == ["collect"] * 6 + ["resume"] * 15
    check = """import json, sys
from pathlib import Path
sys.path[:0] = sys.argv[1:3]
from node_fixed_backup import CONFIRM, check_cutover
from node_finalization_release import age_authenticator
from node_founding_backup import scope
from node_transition_approval import TRUST
home, folder = Path(sys.argv[3]), Path(sys.argv[4])
print(check_cutover(confirmation=CONFIRM, raw=(folder / "backup.json").read_bytes(), signature=(folder / "backup.sig").read_bytes(), directory=folder,
                    trust=TRUST, authenticate=age_authenticator(home / "age/identity"), **scope(json.loads(Path("/etc/saintvision/founding-approved/founding.json").read_bytes()))))"""
    got = subprocess.run([PY, "-I", "-B", "-c", check, str(REPO / "tools"), str(REPO / "deploy/lan"), str(HOME), str(third)], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    assert got.returncode == 0 and got.stdout.strip() == digest(made), got.stderr[-800:]
    note("OK the backup cut in thirteen places is complete, signed, pinned and accepted by the first renewal's check")


def refusals(t, pc4, folder, pinned, op, doc):
    """Each one leaves the setting and the folder as they were."""
    def state():
        return HERE.read_bytes(), sorted(p.name for p in TRUST.iterdir()), sorted(p.name for p in folder.parent.iterdir()), sorted(p.name for p in folder.iterdir())
    said, other = "PC5_BACKUP_NOT_COMPLETE " + op, folder.parent / "other"
    before = state()
    t.no("another founding digest", "NB-211", pc4(said, "0" * 64), "다른 창설 작업", 1)
    t.no("another operation", "NB-211", pc4("PC5_BACKUP_NOT_COMPLETE 00000000-0000-4000-8000-000000000000"), "다른 창설 작업", 1)
    for label, path, data, wanted in (("a pin without a list", pinned, b"0" * 64, "확정 핀이 있습니다"), ("a signature without a list", folder / "backup.sig", b"0" * 64, "서명이 있습니다"),
                                      ("an unknown file", folder / "note.txt", b"x", "모르는 파일"),
                                      ("a list that does not fit", folder / "backup.json", canonical(dict(operation=op, backups={})), "확인하지 못했습니다")):
        path.write_bytes(data)
        path.chmod(0o600)
        t.no(label, "NB-211", pc4(said), wanted, 1)
        path.unlink()
    other.mkdir(mode=0o700)
    (other / "backup.json").write_bytes(canonical(dict(purpose="saintvision/node-fixed-first-finalization/v4", operation=op)))
    t.no("a whole list in another folder", "NB-211", pc4(said), "다른 폴더에 완성된 목록", 1)
    (other / "backup.json").unlink()
    other.rmdir()
    plain = HERE.read_bytes()
    HERE.write_bytes(json.dumps({**json.loads(plain), "expires": "2026-01-01T00:00:00Z"}).encode())
    t.no("an ended time", "NB-211", pc4(said), "기한이 지났습니다", 1)
    HERE.write_bytes(plain)
    assert state() == before


def received(self, doc, raw, sha, out):
    """NB-260: the founding file leaves PC3 inside the bundle that carry already takes. Here the bundles are copied by hand."""
    import io
    import tarfile
    made, waiting = self.field["work"] / "bundles", Path("/etc/saintvision/handover/bundles")
    waiting.mkdir(mode=0o700, parents=True)
    given = lambda slot, pin=sha, tar=None: {"node1, node2, node4 가운데 이 PC의 자리": slot, "NB-149 화면에서 적은 이 자리 묶음의 SHA-256 64자": tar or digest((waiting / (slot + ".tar")).read_bytes()),
                                             "PC3 승인 화면에서 적은 창설 원문의 SHA-256 64자": pin}
    with Site() as t:
        t.no("nothing has come", "NB-260", given("node1", tar="1" * 64), "carry로 온 묶음이 없습니다", 1)
        for slot in ("node1", "node2", "node4"):
            data = (made / (slot + ".tar")).read_bytes()
            assert len(data) <= 65536 and b"PRIVATE KEY" not in data.upper(), "carry would refuse it"
            self.r.put(waiting / (slot + ".tar"), data)
        t.no("PC3", "NB-260", given("node3", tar="1" * 64), "세 칸을 확인하세요", 2)
        t.no("another bundle hash", "NB-260", given("node1", tar="1" * 64), "적은 해시와 다릅니다", 1)
        t.no("another founding hash", "NB-260", given("node1", "1" * 64), "승인 해시와 다릅니다", 1)
        first = waiting / "node1.tar"
        whole = first.read_bytes()

        def changed(change):
            """The same bundle with another founding file, or without it. Its hash is typed as it is."""
            new = io.BytesIO()
            with tarfile.open(fileobj=io.BytesIO(whole)) as old, tarfile.open(fileobj=new, mode="w") as tar:
                for m in old.getmembers():
                    body = old.extractfile(m).read() if m.isreg() else None
                    if m.name.endswith("/founding.json"):
                        m, body = change(m, body)
                        if m is None:
                            continue
                        m.size = len(body or b"")
                    tar.addfile(m, None if body is None else io.BytesIO(body))
            first.write_bytes(new.getvalue())

        def link(m, body):
            m.type, m.linkname = tarfile.SYMTYPE, "/etc/passwd"
            return m, None
        for label, change, said in (("a bundle of the old NB-149", lambda m, b: (None, None), "묶음에 창설 원문이 없습니다"), ("a link instead of the file", link, "묶음에 창설 원문이 없습니다"),
                                    ("another founding file", lambda m, b: (m, b + b" "), "승인 해시와 다릅니다")):
            changed(change)
            t.no(label, "NB-260", given("node1"), said, 1)
        first.write_bytes(whole)
        first.chmod(0o644)
        t.no("a bundle others can read", "NB-260", given("node1"), "root만 여는 것이 아닙니다", 1)
        first.chmod(0o600)
        assert not out.parent.exists()
        t.cut("NB-260", given("node1"))
        assert not out.exists() and len(list(out.parent.iterdir())) == 1
        t.ok("NB-260", given("node1"), "FOUNDING_APPROVED node1 " + str(out) + " " + sha)
        info = out.stat()
        assert out.read_bytes() == raw and (info.st_uid, info.st_mode & 0o7777, info.st_nlink) == (0, 0o600, 1)
        for slot in ("node1", "node2", "node4"):  # one machine stands in for three, so the later ones find the same file
            t.ok("NB-260", given(slot), "FOUNDING_APPROVED " + slot)
        assert out.stat().st_ino == info.st_ino
        for label, other in (("another file is there", raw + b" "), ("a cut file is there", raw[:40])):
            out.write_bytes(other)
            t.no(label, "NB-260", given("node1"), "내용이 다른 파일이 이미 있습니다", 1)
            assert out.read_bytes() == other
        out.write_bytes(raw)
        target = out.with_name("elsewhere")
        out.rename(target)
        out.symlink_to(target)
        t.no("a link is there", "NB-260", given("node1"), "바른 경로가 아닙니다", 1)
        out.unlink()
        target.rename(out)
    note("FACT bundle bytes", *((made / f"node{n}.tar").stat().st_size for n in range(1, 6)))


def setup(self, doc):
    import pc5_manager
    for folder in (HOME, HOME / "age", HOME / "custody", HOME / "user", ISSUE, ISSUE / "node5", HOME / "in"):
        folder.mkdir(mode=0o700)
    raw = canonical(doc)
    sha, identity, approval = digest(raw), HOME / "age/identity", Path("/etc/saintvision/founding-approved/founding.json")
    received(self, doc, raw, sha, approval)
    self.r.put(ISSUE / "node5/founding.json", raw)
    self.r.put(ISSUE / "relay.json", canonical(dict(nodes=self.ids)))
    self.r.put(ISSUE / "operator-node5/operator.spki-sha256", (TRUST / "operator.spki-sha256").read_bytes())
    from node_writer_evidence import OPERATOR
    self.r.put(ISSUE / OPERATOR / "operator.spki-sha256", (TRUST / "operator.spki-sha256").read_bytes())
    run("age-keygen", "-o", str(identity))
    identity.chmod(0o600)
    public = run("age-keygen", "-y", str(identity))
    db = conninfo_to_dict(os.environ["INV_TEST_ADMIN_DSN"])
    place, default = Path("/root/sv-backup-db"), Path("/root/.pg_service.conf")
    assert not place.exists() and not default.exists()
    place.mkdir(mode=0o700)
    default.write_text("[cut-backup]\nhost=127.0.0.1\nport=1\n")  # the default file leads nowhere: only the two fixed files may be used
    (place / "service.conf").write_text("[cut-backup]\n" + "".join(f"{k}={db[k]}\n" for k in ("host", "port", "user")) + "dbname=" + conninfo_to_dict(self.r.owner)["dbname"] + "\n")
    (place / "pass").write_text(f"*:*:*:{db['user']}:{db['password']}\n")
    for path in (place / "service.conf", place / "pass", default):
        path.chmod(0o600)
    times = [doc["renewal"]["controlExpiry"], *doc["renewal"]["nodeExpiries"].values()]
    end = min([datetime.now(timezone.utc) + timedelta(hours=3), *(datetime.fromisoformat(x.replace("Z", "+00:00")) for x in times)]).strftime("%Y-%m-%dT%H:%M:%SZ")
    names = ("node1~node4", "최종 원문 절대 경로", "원문 SHA-256", "PC4 공개 수신자", "PC3 NB-191 서비스명 또는 none", "PC4 개인 키 절대 경로 또는 none", "PC4 새 보관 폴더 절대 경로 또는 none", "PC4 UTC 초 Z 또는 none")
    routes, login = {}, " ".join(LOGIN)
    with Site() as t:
        for slot in ("node1", "node2", "node3", "node4"):  # NB-192 itself; the first three settings then move aside, one machine having one place
            more = ("none", identity, HOME / "custody/first", end) if slot == "node4" else ("cut-backup" if slot == "node3" else "none", "none", "none", "none")
            given = dict(zip(names, (slot, TRUST / "founding" / doc["operation"] / "founding.json" if slot == "node3" else approval, sha, public, *more)))
            if slot in ("node1", "node4"):  # the power goes while the setting is written
                old = set(TRUST.glob("founding-backup.json.part-*"))
                t.cut("NB-192", given)
                left, = set(TRUST.glob("founding-backup.json.part-*")) - old
                assert not HERE.exists() and json.loads(left.read_bytes())["slot"] == slot
                left.write_bytes(left.read_bytes()[:20])
            t.ok("NB-192", given, "BACKUP_CONFIG_READY " + slot)
            if slot in ("node1", "node4"):
                before = HERE.read_bytes(), HERE.stat().st_ino, HERE.stat().st_nlink
                t.no("the same setting is there", "NB-192", given, "지금 적은 값과 같습니다", 1)
                HERE.write_bytes(before[0][:30])
                t.no("another setting is there", "NB-192", given, "지금 적은 값과 다릅니다", 1)
                HERE.write_bytes(before[0])
                assert (HERE.read_bytes(), HERE.stat().st_ino, HERE.stat().st_nlink) == before and before[2] == 1
            if slot != "node4":
                os.rename(HERE, HOME / (slot + ".json"))
                own = HOME / (slot + "-own")
                program(own, f"#!/bin/sh\nexec unshare -m sh -c 'mount --bind {HOME}/{slot}.json {HERE} && exec {ENTRY} \"$@\"' sh \"$@\"\n")
                program(HOME / slot, SOURCE.format(home=HOME, own=own))
                routes[slot] = [str(HOME / slot)]
    program(HOME / "node4", PC4.format(py=PY, repo=REPO, home=HOME, login=login, entry=ENTRY))
    routes["node4"] = [str(HOME / "node4")]
    self.r.put(Path("/etc/saintvision/backup-node5/founding.json"), raw)
    got = subprocess.run([PY, "-B", str(REPO / "tools/pc5_manager.py"), "backup-setup", "--sha256", sha, "--recipient", public], capture_output=True, stdin=subprocess.DEVNULL,
                         env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(REPO / "deploy/lan")})
    assert got.returncode == 0, got.stderr[-600:]
    routes["node5"] = [*pc5_manager.manager(self.manager), ENTRY]
    (HOME / "routes.json").write_text(json.dumps(routes))
    program(HOME / "pc5-python", PC5.format(py=PY, repo=REPO, home=HOME, issue=ISSUE))
    return routes
