"""The blocks no other rehearsal pastes: the tool folder (NB-252), unfinished keys (NB-218a, c), an unfinished seal (NB-217), the check before an install (NB-236a)."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import signal
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import BLOCKS, PY, REPO, SHA, Site, note, run  # noqa: E402
from terminal import where  # noqa: E402

ETC, HERE, CARDS = Path("/etc/saintvision"), REPO / "tests/field_c19", Path("/root/cards")
TOOLS, EXCLUDE = REPO / "fieldtrial", REPO / ".git/info/exclude"
NAMES = ["s12.py", "s14.py", "renewal_step.py", "cut_stop.py", "node_record_trial.py"]
FOUNDING = REPO / "tools/founding_prepare.py"
MARK = "S3-UNUSED-NO-PLAN-NO-PUBLICATION"


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def put(path, data, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    path.chmod(mode)
    return path


def paste(t, label, name, values, wanted, code=0):
    """These blocks have empty quotes instead of named blanks; only those are filled."""
    text = BLOCKS[name]["text"]
    for key, value in values.items():
        assert text.count(key + "=''") == 1 and "'" not in str(value), (name, key)
        text = text.replace(key + "=''", f"{key}='{value}'")
    assert "=''" not in text, name
    got, out, _ = t.paste(text)
    if (got != 0 if code is None else got == code) and wanted in out:
        note("OK" if got == 0 else "REFUSED", name, label, got)
        return out
    note("FAIL", name, label, got, re.sub(r"[0-9a-f]{40,}", "<hex>", out)[-900:])
    raise AssertionError((name, label))


@contextmanager
def changed(path, data=None, mode=None):
    """One file differs while the block is pasted, then it is exactly as before."""
    old, had = path.read_bytes(), path.stat().st_mode & 0o7777
    if data is not None:
        path.write_bytes(data)
    if mode is not None:
        path.chmod(mode)
    yield
    path.write_bytes(old)
    path.chmod(had)


def place(pc3):
    TOOLS.mkdir(mode=0o755, exist_ok=True)
    for name in NAMES + (["departure_note.py"] if pc3 else []):
        put(TOOLS / name, (HERE / name).read_bytes(), 0o644)


def folder():
    pc, commit = "PC1, PC2, PC3, PC4 중 이 PC", "최종 승인 SHA 40자"
    a, b = "NB-252a", "NB-252b"
    one, two = ({*BLOCKS[n]["text"].split("MINE=")[0].splitlines()} for n in (a, b))
    assert one == two
    note("OK both blocks compare the folder with the same lines")
    first, said = EXCLUDE.read_bytes(), {pc: "PC3", commit: SHA}
    status = lambda *more: run("git", "-C", str(REPO), *more, "status", "--porcelain", "--untracked-files=all")  # noqa: E731
    with Site() as t:
        t.no("no tool folder", a, said, "도구 폴더나", 2)
        place(True)
        assert "fieldtrial/s12.py" in status()
        note("FACT the repository is not clean for git while the tools lie in it")
        t.no("before the line is there", b, said, "제외 목록이", 2)
        for block, mine in ((a, False), (b, True)):
            if mine:
                t.cut(a, said, at=1)
                assert EXCLUDE.read_bytes() == first
                t.ok(a, said, "FIELD_TOOLS_HIDDEN PC3")
                assert EXCLUDE.read_bytes() == first + b"\n/fieldtrial/\n" and EXCLUDE.stat().st_mode & 0o777 == 0o644 and not status()
                t.ok(a, said, "FIELD_TOOLS_HIDDEN PC3")
                assert EXCLUDE.read_bytes() == first + b"\n/fieldtrial/\n"
                out = t.ok(b, said, "FIELD_TOOLS_OK PC3")
                kept, number = re.search(r"FIELD_TOOLS_RECORD (\S+) ([0-9a-f]{64})", out).groups()
                assert sha(kept) == number and Path(kept).stat().st_mode & 0o777 == 0o600 and "/fieldtrial/" in Path(kept).read_text()
            before = EXCLUDE.read_bytes()
            records = lambda: sorted((ETC / "field-tools").glob("*"))  # noqa: E731
            had = records()
            t.no("five tools where PC3 needs six", block, {**said, pc: "PC2"}, "승인되지 않은 것", 2)
            assert "> f 0 1 departure_note.py" in t.no("PC1 with the note tool of PC3", block, {**said, pc: "PC1"}, "승인되지 않은 것", 2)
            t.no("no such PC", block, {**said, pc: "PC5"}, "빈칸", 2)
            t.no("another commit", block, {**said, commit: "0" * 40}, "승인한 커밋", 2)
            extra = put(TOOLS / "more.py", "x")
            t.no("one more file", block, said, "승인되지 않은 것", 2)
            extra.unlink()
            put(TOOLS / ".hidden", "x")
            t.no("one more hidden file", block, said, "승인되지 않은 것", 2)
            (TOOLS / ".hidden").unlink()
            (TOOLS / "__pycache__").mkdir()
            t.no("a folder inside", block, said, "승인되지 않은 것", 2)
            (TOOLS / "__pycache__").rmdir()
            tool = TOOLS / "cut_stop.py"
            away = Path("/root/cut_stop.away")
            shutil.move(tool, away)
            t.no("a tool is missing", block, said, "승인되지 않은 것", 2)
            tool.symlink_to(away)
            t.no("a link in place of a tool", block, said, "승인되지 않은 것", 2)
            tool.unlink()
            shutil.move(away, tool)
            os.link(tool, "/root/second-name")
            t.no("a tool with a second name", block, said, "승인되지 않은 것", 2)
            os.unlink("/root/second-name")
            os.chown(tool, 65534, 65534)
            t.no("a tool of another account", block, said, "승인되지 않은 것", 2)
            os.chown(tool, 0, 0)
            with changed(tool, tool.read_bytes() + b"#"):
                t.no("a changed tool", block, said, "내용이 다릅니다", 2)
            with changed(tool, mode=0o664):
                t.no("a tool others can change", block, said, "고칠 수 있는 도구", 2)
            TOOLS.chmod(0o777)
            t.no("a folder others can change", block, said, "root만 바꿀 수", 2)
            TOOLS.chmod(0o755)
            with changed(EXCLUDE, before + b"/notes/\n"):
                t.no("a line someone added", block, said, "제외 목록", 2)
            with changed(EXCLUDE, mode=0o666):
                t.no("a list others can change", block, said, "root만 바꿀 수", 2)
            new = put(REPO / "new.txt", "x")
            t.no("a new file outside the folder", block, said, "더해진 파일", 2)
            put(Path("/root/ignore"), "new.txt\n")
            run("git", "config", "--global", "core.excludesFile", "/root/ignore")
            assert "new.txt" not in status()
            t.no("a new file that a setting of this PC hides", block, said, "더해진 파일", 2)
            run("git", "config", "--global", "--unset", "core.excludesFile")
            new.unlink()
            with changed(FOUNDING, FOUNDING.read_bytes() + b"#"):
                t.no("a changed product file", block, said, "파일이 있습니다", 2)
            assert EXCLUDE.read_bytes() == before and records() == had
        t.ok(b, said, "FIELD_TOOLS_OK PC3")
        (TOOLS / "departure_note.py").unlink()
        t.no("PC3 without its note tool", b, said, "승인되지 않은 것", 2)
        t.ok(b, {**said, pc: "PC1"}, "FIELD_TOOLS_OK PC1")
        place(True)
        assert not status()
    note("folder PASS")


def killed(script, needle, *args, data=None):
    got = subprocess.run([PY, "-IB", __file__, "trace", str(script), needle, *map(str, args)], input=data, stdin=None if data else subprocess.DEVNULL, capture_output=True, timeout=90)
    assert got.returncode == -signal.SIGKILL, (script, got.returncode, got.stderr[-300:])


def unused():
    """A key command dies in the middle; its folder is kept under another name and the same step is done again."""
    for name in ("archive-unused.py", "seal-status.py"):
        put(CARDS / name, (HERE / name).read_bytes(), 0o644)
    trust = ETC / "node-transition-approval"
    trust.mkdir(mode=0o700, parents=True, exist_ok=True)
    exe = trust / "executables/cp"
    exe.parent.mkdir(mode=0o700)
    shutil.copyfile("/usr/bin/true", exe)
    exe.chmod(0o700)
    ip = run("hostname", "-I").split()[0]
    server, node = ETC / "founding-server", ETC / "founding-node"
    killed(FOUNDING, 'append(state / "signer.pub"', "server", "--ip", ip, "--executable", exe, "--out", server)
    old = (server / "control-key.pem").read_bytes()
    line, given = EXCLUDE.read_bytes(), dict(ROLE="server", DIR=server, CHECK=MARK, CARDS=CARDS)
    a, c = "NB-218a", "NB-218c"
    with Site(pc3=True) as t:
        with changed(EXCLUDE, line.replace(b"/fieldtrial/\n", b"")):
            paste(t, "the tool folder is not hidden", a, given, "", 1)
        new = put(REPO / "new.txt", "x")
        paste(t, "a new file in the repository", a, given, "", 1)
        new.unlink()
        paste(t, "the key was used", a, {**given, "CHECK": "USED"}, "STOP", 1)
        paste(t, "the root key", a, {**given, "ROLE": "root"}, "STOP", 1)
        paste(t, "another folder", a, {**given, "DIR": trust}, "STOP", 1)
        put(ETC / "plan.json", "{}")
        paste(t, "a plan exists", a, given, "STOP", 1)
        (ETC / "plan.json").unlink()
        with changed(CARDS / "archive-unused.py", b"#"):
            paste(t, "another tool", a, given, "", 1)
        assert (server / "control-key.pem").read_bytes() == old and not list(ETC.glob("*.unused-*"))
        out = paste(t, "server", a, given, "UNUSED_ARCHIVED server")
        kept, = ETC.glob("founding-server.unused-*")
        assert str(kept) in out and (kept / "control-key.pem").read_bytes() == old and not server.exists()
        paste(t, "nothing left to keep", a, given, "STOP", 1)

        made = {}
        for label, revision in (("good", SHA), ("other", "0" * 40)):
            made[label] = run("docker", "image", "inspect", "-f", "{{.Id}}", subprocess.run(["docker", "build", "-q", "-"], input=f"FROM scratch\nLABEL org.opencontainers.image.revision={revision}\n".encode(), capture_output=True, check=True).stdout.decode().strip())
        again = dict(CP_ID=made["good"], CP_SHA=sha(exe), CP_IP=ip, ARCHIVE=kept)
        paste(t, "an image of another commit", c, {**again, "CP_ID": made["other"]}, "", 1)
        paste(t, "another executable", c, {**again, "CP_SHA": "0" * 64}, "", 1)
        paste(t, "no kept folder", c, {**again, "ARCHIVE": str(kept)[:-1] + ("0" if str(kept)[-1] != "0" else "1")}, "", 1)
        with changed(EXCLUDE, line.replace(b"/fieldtrial/\n", b"")):
            paste(t, "the tool folder is not hidden", c, again, "", 1)
        assert not server.exists()
        paste(t, "server again", c, again, "FOUNDING_INPUT_OK server")
        assert (server / "control-key.pem").read_bytes() != old and (server / "public/CP.csr").is_file()
        fresh = sha(server / "control-key.pem")
        paste(t, "a second time", c, again, "", None)
        paste(t, "a finished server key", a, given, "STOP", 1)
        assert sha(server / "control-key.pem") == fresh

        layout = put(ETC / "layout", json.dumps(["--client-ca", "/config/client-ca.pem", "--tls-cert", "/config/node-cert.pem", "--tls-key", "/config/node-key.pem", "--peer-policy", "/state/peer-policy.json"]))
        words = ["node", "--slot", "node1", "--port", "4444", "--layout", layout, "--ip", ip, "--executable", exe, "--out", node]
        killed(FOUNDING, "csr = x509.CertificateSigningRequestBuilder", *words)
        old = (node / "node-key.pem").read_bytes()
        given = dict(ROLE="node1", DIR=node, CHECK=MARK, CARDS=CARDS)
        paste(t, "another seat", a, {**given, "ROLE": "node2"}, "STOP", 1)
        paste(t, "node1", a, given, "UNUSED_ARCHIVED node1")
        kept, = ETC.glob("founding-node.unused-*")
        assert (kept / "node-key.pem").read_bytes() == old
        run(PY, "-B", str(FOUNDING), *map(str, words))
        assert (node / "node-key.pem").read_bytes() != old
        paste(t, "a finished node key", a, given, "STOP", 1)
    note("unused PASS")


def seals():
    """Four machines one after another on this one. The seal stops at three different places."""
    os.umask(0o077)
    sys.path[:0] = [str(HERE), str(REPO / "tools"), str(REPO / "deploy/lan"), str(REPO / "src"), str(REPO / "services/control-plane/src")]
    from base64 import b64encode
    from seal_fixture import CHAIN, EPOCH, ID, OWNER, TENANT, r, ser
    scope = dict(tenant=TENANT, epoch=EPOCH, nodes=ID)
    body = dict(scope=scope, ca=r.digest(CHAIN))
    sig = r.sign(b"saintvision/renewal-scope/v1\0", body, OWNER)
    data = r.canonical(dict(scope=scope, ca=b64encode(CHAIN).decode(), signature=sig))
    home, policy, tool = ETC / "sv-approval", Path("/etc/sudoers.d/sv-relay"), HERE / "sv-round"
    put(Path("/usr/local/share/sv-access/sudoers-sv-relay-renewal"), (HERE / "sudoers-sv-relay-renewal").read_bytes(), 0o440)
    places = (home, policy, policy.with_name(".sv-relay.new"))

    def seal(raw, code=0):
        got = subprocess.run([PY, "-IB", str(tool), "seal"], input=raw, capture_output=True, timeout=90)
        assert got.returncode == code, (got.returncode, got.stderr[-300:])

    def switch(slot, save):
        for path in places:
            store = Path("/root") / (slot + "-" + path.name)
            a, b = (path, store) if save else (store, path)
            if a.exists():
                a.rename(b)

    def facts():
        return [(p, p.stat().st_ino, p.stat().st_mtime_ns, sha(p)) for p in (policy, home / "ca.pem", home / "scope.json") if p.exists()]
    states = ["SEALED", "CA_ONLY", "SIGNED", "OPEN"]
    with Site() as t:
        def look(slot, state):
            had = facts()
            given = dict(SLOT=slot, CA_PIN=body["ca"], BODY_PIN=r.digest(r.canonical(body)), SIGNATURE=sig, CARDS=CARDS)
            paste(t, slot, "NB-217", given, f"SEAL_STATUS {slot} {state}")
            if state == "SEALED":
                paste(t, "another document", "NB-217", {**given, "BODY_PIN": "0" * 64}, "", None)
                paste(t, "another authority", "NB-217", {**given, "CA_PIN": "0" * 64}, "", None)
                paste(t, "another seat", "NB-217", {**given, "SLOT": "node4" if slot != "node4" else "node1"}, "", None)
                with changed(CARDS / "seal-status.py", b"#"):
                    paste(t, "another tool", "NB-217", given, "", 1)
            assert facts() == had
        for i in range(1, 5):
            slot = f"node{i}"
            put(home / "slot", slot)
            put(home / "issuance/bootstrap.pub", OWNER.public_key().public_bytes(ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo))
            put(home / "issuance/bootstrap.spki-sha256", r.pin(OWNER.public_key()))
            put(Path("/srv/saintvision-node") / slot / "worker/fixed-host.json", r.canonical(dict(node=ID[slot], tenant=TENANT, epoch=EPOCH)))
            put(policy, (HERE / ("sudoers-sv-relay-control" if i == 3 else "sudoers-sv-relay")).read_bytes(), 0o440)
            if i == 1:
                seal(data)
            if i in (2, 3):
                killed(tool, 'put(HOME / "scope.json"' if i == 2 else "os.replace(fresh, SUDOERS)", "seal", data=data)
            look(slot, states[i - 1])
            switch(slot, True)
        for i in range(1, 5):
            slot = f"node{i}"
            switch(slot, False)
            had = facts()
            seal(data.replace(sig.encode(), b"invalid"), 64)
            assert facts() == had
            seal(data)
            assert i != 1 or facts() == had
            look(slot, "SEALED")
            switch(slot, True)
    note("seals PASS")


def window():
    """The check before an install on a real systemd. Lid and power supply cannot be changed here."""
    hours, box = "4 또는 6", "창설 때 적은 이 노드의 컨테이너 ID 64자"
    image = run("python3", "tools/ci_images.py", "--ref", "python:3.12-slim", cwd=REPO).splitlines()[-1]
    cid = run("docker", "run", "-d", image, "sleep", "3600")
    timers = ["apt-daily.timer", "apt-daily-upgrade.timer"]
    run("systemctl", "stop", *timers)
    for _ in range(60):
        if subprocess.run(["pgrep", "-x", "apt|apt-get|dpkg|unattended-upgr|snap-confine"], stdout=subprocess.DEVNULL).returncode:
            break
        time.sleep(2)
    nb, four, six = "NB-236a", {hours: 4, box: cid}, {hours: 6, box: cid}
    with Site() as t:
        out = t.ok(nb, four, "INSTALL_WINDOW_OK")
        assert f"NODE_BEFORE {cid} running " in out
        t.no("five hours", nb, {**four, hours: 5}, "빈칸", 2)
        t.no("a container that does not exist", nb, {**four, box: "0" * 64}, "컨테이너가 켜져", 3)
        run("shutdown", "-h", "+600")
        t.no("a planned shutdown", nb, four, "예약된 종료", 3)
        run("shutdown", "-c")
        t.ok(nb, six, "INSTALL_WINDOW_OK")
        for timer in timers:
            at = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() + 5 * 3600)) + " UTC"
            put(Path(f"/etc/systemd/system/{timer}.d/trial.conf"), f"[Timer]\nOnCalendar=\nOnCalendar={at}\nRandomizedDelaySec=0\nPersistent=false\n", 0o644)
            run("systemctl", "daemon-reload")
            run("systemctl", "start", timer)
            t.ok(nb, four, "INSTALL_WINDOW_OK")
            t.no(timer + " in five hours", nb, six, f"자동 업데이트({timer})", 3)
            run("systemctl", "stop", timer)
        auto = put(Path("/etc/apt/apt.conf.d/99trial"), 'Unattended-Upgrade::Automatic-Reboot "true";\n', 0o644)
        t.ok(nb, four, "INSTALL_WINDOW_OK")
        flag = put(Path("/run/reboot-required"), "x", 0o644)
        t.no("a restart after an update is waiting", nb, four, "자동 재시작이", 3)
        auto.unlink()
        flag.unlink()
        for name in ("apt-get", "dpkg", "unattended-upgr"):
            fake = Path("/root/fake") / name
            fake.parent.mkdir(exist_ok=True)
            shutil.copy2("/usr/bin/sleep", fake)
            p = subprocess.Popen([str(fake), "300"], stdin=subprocess.DEVNULL)
            time.sleep(0.3)
            t.no(name + " is running", nb, four, "설치나 업데이트가", 3)
            p.kill()
            p.wait()
        job = put(Path("/etc/cron.d/trial"), "0 3 * * * root /sbin/reboot\n", 0o644)
        t.no("a restart in the scheduled jobs", nb, four, "예약 작업에", 3)
        put(job, "# 0 3 * * * root /sbin/reboot\n", 0o644)
        t.ok(nb, four, "INSTALL_WINDOW_OK")
        job.unlink()
        idle = put(Path("/etc/systemd/logind.conf.d/trial.conf"), "[Login]\nIdleAction=lock\nIdleActionSec=30min\n", 0o644)
        run("systemctl", "restart", "systemd-logind")
        t.no("an idle action", nb, four, "오래 쓰지", 3)
        idle.unlink()
        run("systemctl", "restart", "systemd-logind")
        put(Path("/etc/systemd/system/display-manager.service"), "[Service]\nExecStart=/usr/bin/sleep 3000\n", 0o644)
        run("systemctl", "daemon-reload")
        run("systemctl", "start", "display-manager.service")
        t.no("a PC with a screen", nb, four, "자동 절전", 3)
        sleeps = ["sleep.target", "suspend.target", "hibernate.target"]
        run("systemctl", "mask", *sleeps)
        t.ok(nb, four, "INSTALL_WINDOW_OK")
        run("systemctl", "unmask", *sleeps)
        t.no("the same PC after unmask", nb, four, "자동 절전", 3)
        run("systemctl", "stop", "display-manager.service")
        run("docker", "stop", "-t", "1", cid)
        t.no("a stopped container", nb, four, "컨테이너가 켜져", 3)
    note("FACT not measured here: the lid and the power supply")
    note("window PASS")


def trace(src, needle, *args):
    """Kill this process at the named line, before it runs."""
    lines = [i for i, line in enumerate(Path(src).read_text().splitlines(), 1) if line.strip().startswith(needle)]
    at, = lines

    def step(frame, event, _):
        if event == "line" and frame.f_code.co_filename == src and frame.f_lineno == at:
            os.kill(os.getpid(), signal.SIGKILL)
        return step
    sys.path[:0] = [str(REPO / "tools"), str(REPO / "deploy/lan"), str(REPO / "src"), str(REPO / "services/control-plane/src")]
    sys.argv = [src, *args]
    sys.settrace(step)
    runpy.run_path(src, run_name="__main__")


if __name__ == "__main__":
    if sys.argv[1] == "trace":
        sys.exit(trace(*sys.argv[2:]))
    os.umask(0o022)
    with where():
        ETC.mkdir(mode=0o755, exist_ok=True)
        for part in dict(tools=[folder, unused, seals], window=[window])[sys.argv[1]]:
            part()
