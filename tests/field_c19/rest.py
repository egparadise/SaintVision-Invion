"""The blocks no other rehearsal pastes: the tool folder (NB-252), unfinished keys (NB-218a, c), an unfinished seal (NB-217), the check before an install (NB-236a), the old store (NB-253)."""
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
from terminal import block, where  # noqa: E402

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


@contextmanager
def broken(t, tool, when):
    """One command of this shell fails for the named words, as on a damaged disk."""
    shim = put(Path("/root/broken-bin") / tool, f'#!/bin/bash\ncase "$*" in {when}) exit 1;; esac\nexec {shutil.which(tool)} "$@"\n', 0o700)
    t.paste("PATH=/root/broken-bin:$PATH; hash -r")
    yield
    t.paste("PATH=${PATH#/root/broken-bin:}; hash -r")
    shim.unlink()


@contextmanager
def half(t, when, answer=""):
    """Docker gives its answer, or another one, and then fails or not: what was printed is no proof that the reading succeeded."""
    last = f"echo {answer}; exit 0" if answer else f'{shutil.which("docker")} "$@"; exit 1'
    shim = put(Path("/root/broken-bin/docker"), f'#!/bin/bash\ncase "$*" in {when}) {last};; esac\nexec {shutil.which("docker")} "$@"\n', 0o700)
    t.paste("PATH=/root/broken-bin:$PATH; hash -r")
    yield
    t.paste("PATH=${PATH#/root/broken-bin:}; hash -r")
    shim.unlink()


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
            with changed(EXCLUDE, before + b"\0"):
                t.no("a list that is not text", block, said, "글 파일이", 2)
            with broken(t, "git", "*ls-files*"):
                t.no("the list of product files cannot be read", block, said, "읽지 못했습니다", 2)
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
        with broken(t, "sha256sum", '""'):
            out = t.no("the number of the record cannot be made", b, said, "해시를 내지", 2)
            assert "FIELD_TOOLS_OK" not in out and "FIELD_TOOLS_RECORD" not in out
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


def kept():
    """What the keeper on PC4 checks: real age, a synthetic receipt package."""
    store, identity = Path("/root/keep-store"), Path("/root/keep-age/identity")
    for p in (store, identity.parent):
        p.mkdir(mode=0o700)
    run("age-keygen", "-o", str(identity))
    sealed = store / "release.tar.age"
    subprocess.run(["age", "-r", run("age-keygen", "-y", str(identity)), "-o", str(sealed)], input=b"synthetic" * 9999, check=True)
    sealed.chmod(0o600)
    name, said = "NB-193/PC4", {"이번 PC4 보관 폴더": store, "PC4 복구 신원 경로": identity, "COPY_TO_CUSTODIAN의 암호문 해시": sha(sealed)}
    store_, identity_, pin = said
    with Site() as t:
        assert sha(sealed) in t.ok(name, said).splitlines()[-2]
        t.no("another number than PC3 shows", name, {**said, pin: "0" * 64}, "FAILED", 1)
        run("age-keygen", "-o", "/root/keep-age/other")
        t.no("another identity", name, {**said, identity_: "/root/keep-age/other"}, "", 1)
        with changed(sealed, sealed.read_bytes()[:-20]):
            t.no("a cut file", name, said, "FAILED", 1)
            t.no("a cut file with its own number", name, {**said, pin: sha(sealed)}, "", 1)
        with changed(sealed, mode=0o644):
            t.no("a file others can read", name, said, "", 1)
        store.chmod(0o755)
        t.no("a folder others can open", name, said, "", 1)
        store.chmod(0o700)
        assert [p.name for p in store.iterdir()] == ["release.tar.age"]
    note("kept PASS")


def address():
    """The runner's own LAN address; never printed."""
    return run("hostname", "-I").split()[0]


def ref(name):
    return run("python3", "tools/ci_images.py", "--ref", name, cwd=REPO).splitlines()[-1]


def old_store():
    """The store made by the product's own script, then read, stopped and started again on PC4; who uses it is read on PC3."""
    name, home, said = "saintvision-intranet-minio", Path("/root/old-store"), Path("/var/lib/sv-old-store")
    step, pin, used = "look, stop, back 가운데 하나", "look이 낸 OLD_STORE_PIN의 64자. stop이 아니면 none", "stop이면 no 또는 old-stopped. 아니면 none"
    look, back = {step: "look", pin: "none", used: "none"}, {step: "back", pin: "none", used: "none"}
    lan, word, nb = address(), hashlib.sha256(os.urandom(9)).hexdigest()[:20], "NB-253a"
    for who, a, b in (("minio-root", "MINIO_ROOT_USER", "MINIO_ROOT_PASSWORD"), ("minio-service-user", "SVC_KEY", "SVC_SECRET"), ("pitr-service-user", "PITR_KEY", "PITR_SECRET")):
        put(home / "config" / (who + ".env"), f"{a}={who}\n{b}={word}\n")
    for policy in ("product", "pitr"):
        put(home / "config" / (policy + "-policy.json"), (REPO / f"deploy/intranet/storage/{policy}-policy.json").read_bytes())

    def made(bind, *more):
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)
        run("sh", str(REPO / "deploy/intranet/storage/provision-minio.sh"), env={**os.environ, "SV_STORAGE_CONFIG_DIR": str(home / "config"), "SV_STORAGE_DATA_DIR": str(home / "data"), "SV_STORAGE_BIND_ADDRESS": bind})

    def state():
        # Docker gives the mounts in no fixed order.
        head, mounts = run("docker", "inspect", "-f", "{{.Id}} {{.State.Running}} {{.HostConfig.RestartPolicy.Name}} |{{json .Mounts}}", name).split("|", 1)
        return head + json.dumps(sorted(json.loads(mounts), key=lambda m: m["Destination"]))

    def health():
        import urllib.request
        return urllib.request.urlopen(f"http://{lan}:9000/minio/health/live", timeout=5).status
    host = run("hostname")
    with Site(hide=[word]) as t:
        t.ok(nb, look, "OLD_STORE_NONE")
        t.no("nothing to stop", nb, {**look, step: "stop", pin: "0" * 64, used: "no"}, "하나가 아닙니다", 3)
        t.no("nothing to start", nb, back, "하나가 아닙니다", 3)
        other = run("docker", "create", "--name", name + "-card151-rollback", "--entrypoint", "true", "docker.io/coollabsio/minio@sha256:72b4794d7faa001823364f8ee239717141327fc450a3264414f573a6abf3c629") if not subprocess.run(["docker", "pull", "-q", "docker.io/coollabsio/minio@sha256:72b4794d7faa001823364f8ee239717141327fc450a3264414f573a6abf3c629"], capture_output=True).returncode else ""
        assert other
        t.no("a container of a similar name", nb, look, "하나가 아닙니다", 3)
        run("docker", "rm", other)
        made("127.0.0.1")
        t.ok(nb, look, "OLD_STORE_LOCAL")
        t.no("a store only this PC reaches", nb, {**look, step: "stop", pin: "0" * 64, used: "no"}, "사내망에 열린 채", 3)
        made(lan)
        first = state()
        orders = [run("docker", "inspect", "-f", "{{json .Mounts}}", name) for _ in range(200)]
        note("FACT the same store, read 200 times, shows its mounts in", len(set(orders)), "orders; the rarer one", 200 - max(map(orders.count, set(orders))), "times")
        out = t.ok(nb, look, "OLD_STORE_OPEN", limit=200)
        number = re.search(r"OLD_STORE_PIN ([0-9a-f]{64})", out)[1]
        assert f"9000/tcp {lan} 9000" in out and "unless-stopped:0" in out
        stop = {step: "stop", pin: number, used: "no"}
        for label, values in (("no answer about its use", {**stop, used: "none"}), ("an unknown use", {**stop, used: "unknown"}), ("no number", {**stop, pin: "none"}), ("look with a number", {**look, pin: number}), ("another step", {**stop, step: "remove"})):
            t.no(label, nb, values, "빈칸", 2)
        arrived = []
        t.no("a visit while the question waits", nb, stop, "지켜본 뒤에", 3, answer=lambda code: (arrived.append(health()), f"{host} {code}")[1], limit=200)
        assert arrived == [200] and state() == first and not (said / "record").exists()
        time.sleep(65)  # the end of that visit stays visible for a minute
        t.no("started again while the question waits", nb, stop, "지켜본 뒤에", 3, answer=lambda code: (run("docker", "restart", name), f"{host} {code}")[1], limit=200)
        assert state() == first and not (said / "record").exists()
        for _ in range(60):
            try:
                health()
                break
            except OSError:
                time.sleep(1)
        time.sleep(65)
        t.no("another number", nb, {**stop, pin: "0" * 64}, "look 뒤에", 3)
        with broken(t, "nsenter", "*"):
            t.no("the connections cannot be read", nb, look, "연결을 읽지 못했습니다", 3)
            t.no("the connections cannot be read before the stop", nb, stop, "연결을 읽지 못했습니다", 3)
        late = put(Path("/root/broken-bin/nsenter"), f'#!/bin/bash\nn=$(cat /root/seen 2>/dev/null || echo 0); echo $((n+1)) >/root/seen; [ "$n" -lt 3 ] || exit 1\nexec {shutil.which("nsenter")} "$@"\n', 0o700)
        t.paste("PATH=/root/broken-bin:$PATH; hash -r")
        t.no("the connections stop being readable", nb, stop, "연결을 읽지 못했습니다", 3, limit=200)
        t.paste("PATH=${PATH#/root/broken-bin:}; hash -r")
        late.unlink()
        with half(t, "*'network inspect'*"):
            t.no("the kind of network is shown but the reading failed", nb, look, "알 수 없습니다", 3)
        for answer in ("", "0", "12x"):
            with half(t, "*State.Pid*", answer):
                t.no("the process number is shown but the reading failed" if not answer else "no process number: " + answer, nb, look, "연결을 읽지 못했습니다", 3)
        with half(t, "*StartedAt*"):
            t.no("the start is shown but the reading failed", nb, stop, "연결을 읽지 못했습니다", 3)
        with half(t, "*StartedAt*", "unknown"):
            t.no("a start that is no time", nb, stop, "연결을 읽지 못했습니다", 3)
        assert state() == first and not (said / "record").exists()
        import http.client
        line = http.client.HTTPConnection(lan, 9000, timeout=300)
        line.request("GET", "/minio/health/live")
        line.getresponse().read()
        assert lan in t.ok(nb, look, "OLD_STORE_OPEN", limit=200).split("상대")[1]
        t.no("someone is connected", nb, stop, "쓰는 곳이 있습니다", 3, limit=200)
        line.close()
        import threading
        late = threading.Timer(20, health)
        late.start()
        assert "새로 맺은 연결 1번" in t.ok(nb, look, "OLD_STORE_OPEN", limit=200)
        late.join()
        late = threading.Timer(20, health)
        late.start()
        t.no("someone came and went between two looks", nb, stop, "쓰는 곳이 있습니다", 3, limit=200)
        late.join()
        time.sleep(65)  # the store closed that visit itself, so its end stays visible for a minute
        assert "없음" in t.ok(nb, look, "OLD_STORE_OPEN", limit=200).split("상대")[1]
        t.no("a wrong answer", nb, stop, "대상이나 번호가", 2, answer=lambda code: "yes", limit=200)
        assert state() == first and not (said / "record").exists()
        t.cut(nb, stop, at=1, target=host, limit=200)
        assert not (said / "record").exists(), "a record after the cut"
        now = state()
        assert now == first, ("the store changed", now[64:110], first[64:110])
        run("docker", "update", "--restart", "always", name)
        t.no("another restart setting than look saw", nb, stop, "look 뒤에", 3)
        run("docker", "update", "--restart", "unless-stopped", name)
        t.ok(nb, stop, "OLD_STORE_STOPPED", target=host, limit=200)
        off = first.replace(" true unless-stopped ", " false no ")
        assert state() == off != first and (said / "record").stat().st_mode & 0o777 == 0o600
        kept_ = (said / "record").read_bytes()
        t.ok(nb, look, "OLD_STORE_STOPPED")
        t.no("another use than first said", nb, {**stop, used: "old-stopped"}, "처음 멈출 때", 3)
        run("systemctl", "restart", "docker")
        assert state() == off
        note("FACT it stays off after Docker starts again")
        run("docker", "update", "--restart", "unless-stopped", name)
        run("docker", "start", name)
        t.no("look while a half finished stop is on", nb, look, "멈춘 상태가", 3)
        line = None
        for _ in range(60):
            try:
                line = http.client.HTTPConnection(lan, 9000, timeout=300)
                line.request("GET", "/minio/health/live")
                line.getresponse().read()
                break
            except OSError:
                time.sleep(1)
        t.no("a stop that broke off while someone is connected", nb, stop, "쓰는 곳이 있습니다", 3, limit=200)
        line.close()
        assert state() == first and (said / "record").read_bytes() == kept_
        time.sleep(65)
        with half(t, "*'network inspect'*", "macvlan"):
            t.no("a stop that broke off and another kind of network now", nb, stop, "알 수 없습니다", 3)
        assert state() == first and (said / "record").read_bytes() == kept_
        began = time.monotonic()
        t.ok(nb, stop, "OLD_STORE_STOPPED", limit=200)
        assert time.monotonic() - began > 55 and state() == off
        note("OK a stop that broke off watches for a minute again and is finished without another question")
        run("docker", "update", "--restart", "unless-stopped", name)
        began = time.monotonic()
        t.ok(nb, stop, "OLD_STORE_STOPPED")
        assert time.monotonic() - began < 50 and state() == off
        note("OK only the restart setting was left to turn off")
        busy = subprocess.Popen(["python3", "-c", f"import socket,time; s=socket.create_server(('{lan}',9000)); time.sleep(300)"], stdin=subprocess.DEVNULL)
        time.sleep(1)
        t.no("its port is taken", nb, back, "", None, target=host)
        assert (said / "record").read_bytes() == kept_
        busy.kill()
        busy.wait()
        t.ok(nb, back, "OLD_STORE_RESTORED", target=host)
        assert state() == first and health() == 200 and not (said / "record").exists()
        t.no("start without a stop", nb, back, "절대 경로", 2)
        time.sleep(65)
        t.ok(nb, {**stop, used: "old-stopped"}, "OLD_STORE_STOPPED", target=host, limit=200)
        t.ok(nb, back, "OLD_STORE_RESTORED", target=host)
        run("docker", "rm", "-f", name)
        run("docker", "run", "-d", "--name", name, "--network", "host", "--entrypoint", "sleep", "docker.io/coollabsio/minio@sha256:72b4794d7faa001823364f8ee239717141327fc450a3264414f573a6abf3c629", "600")
        t.no("a store on the network of the PC itself", nb, look, "알 수 없습니다", 3)
        image = "docker.io/coollabsio/minio@sha256:72b4794d7faa001823364f8ee239717141327fc450a3264414f573a6abf3c629"
        run("docker", "rm", "-f", name)
        run("docker", "create", "--name", name, image)
        t.no("a store without any bound port", nb, look, "알 수 없습니다", 3)
        run("docker", "rm", "-f", name)
        run("docker", "network", "create", "-d", "macvlan", "old-lan")
        run("docker", "create", "--name", name, "--network", "old-lan", "-p", "127.0.0.1:9000:9000", image)
        t.no("a store with its own address on the LAN", nb, look, "알 수 없습니다", 3)
        run("docker", "rm", "-f", name)
        # Made without any restart setting: Docker shows an empty name for it.
        run("docker", "run", "-d", "--name", name, "-p", f"{lan}:9000:9000", "--entrypoint", "python3", ref("python:3.12-slim"), "-m", "http.server", "9000")
        time.sleep(3)
        number = re.search(r"OLD_STORE_PIN ([0-9a-f]{64})", t.ok(nb, look, "OLD_STORE_OPEN", limit=200))[1]
        t.ok(nb, {**stop, pin: number}, "OLD_STORE_STOPPED", target=host, limit=200)
        t.ok(nb, back, "OLD_STORE_RESTORED", target=host)
        run("docker", "rm", "-f", name)
    note("old store PASS")


def old_use():
    """PC3: whether anything that runs names the old store. Synthetic containers and a real PostgreSQL 16."""
    far, nb = "192.0.2." + "10", "NB-253b"
    python, base = ref("python:3.12-slim"), ref("postgres:16-alpine")
    db = run("docker", "run", "-d", "--name", "old-db", "-e", "POSTGRES_PASSWORD=synthetic", base, "-c", "archive_mode=on")  # with archiving off PostgreSQL itself shows (disabled)
    for _ in range(60):
        if not subprocess.run(["docker", "exec", db, "pg_isready", "-h", "127.0.0.1", "-U", "postgres"], capture_output=True).returncode:
            break
        time.sleep(1)
    for net in ("old-net", "other-net"):
        run("docker", "network", "create", net)
    run("docker", "network", "connect", "--alias", "records", "old-net", db)
    files = Path("/root/old-api")
    conf = put(files / "app/settings.json", "{}")
    said = {"예전 저장소가 있는 PC의 사내망 주소": far, "NB-253a가 보여 준 사내망 포트": 9000, "옛 DB의 전체 번호 64자": db, "옛 DB 이름": "postgres", "옛 DB 관리자 이름": "postgres"}

    def api(*more):
        subprocess.run(["docker", "rm", "-f", "old-api"], capture_output=True)
        return run("docker", "run", "-d", "--name", "old-api", "-v", f"{files}:/config:ro", *more, python, "sleep", "3600")

    def sql(text):
        run("docker", "exec", db, "psql", "-U", "postgres", "-v", "ON_ERROR_STOP=1", "-c", text)
        run("docker", "exec", db, "psql", "-U", "postgres", "-c", "SELECT pg_reload_conf()")
        time.sleep(1)
    units = [p for p in Path("/etc/systemd/system").rglob("*") if p.is_symlink()]
    note("FACT", len(units), "links among the services of an ordinary Ubuntu;", sum(not p.exists() for p in units), "lead nowhere,", sum(p.is_dir() for p in units), "lead to folders")
    with Site(hide=[far, "synthetic-key"]) as t:
        def use(label, word, who=""):
            code, out, _ = t.paste(block(nb, said))
            assert code == (3 if word == "unknown" else 0) and f"STORE_USE {word}" in out.splitlines() and who in out, (label, code, out[-900:])
            assert word != "no" or "예:" not in out
            note("OK", nb, label, word)
        api("-e", "KEY=synthetic-key", "-e", "INV_OBJECT_STORE_ENDPOINT=http://127.0.0.1:9000", "-e", "OTHER=http://old-db:9000", "-e", "MORE=http://records:9000", "--network", "old-net")
        use("the store of this PC and another container", "no")
        api("-e", f"INV_OBJECT_STORE_ENDPOINT=http://{far}:9000", "-e", "KEY=synthetic-key")
        use("the address in a setting", "yes", "예: old-api")
        api("-e", f"NODE=https://{far}:8443", "-e", "PORT=:9000")
        use("another port of that PC", "no")
        api("-e", f"X=http://{far}:90001/")
        use("a longer port", "no")
        api("-e", "INV_OBJECT_STORE_ENDPOINT=https://store.invalid")
        use("a name nobody knows", "unknown", "모름: old-api")
        api("--add-host", f"vault:{far}", "-e", "INV_OBJECT_STORE_ENDPOINT=https://vault")
        use("a name only the container knows", "yes", "예: old-api")
        api("--add-host", "vault:host-gateway", "-e", "INV_OBJECT_STORE_ENDPOINT=https://vault")
        use("a name that stands for this PC's gateway", "unknown", "모름: old-api")
        run("docker", "run", "-d", "--name", "old-side", "--network", "other-net", "--network-alias", "depot", "--add-host", "vault:192.0.2.77", python, "sleep", "3600")
        api("-e", "S3=http://depot:9000", "--network", "old-net")
        use("a name only another network has", "unknown", "모름: old-api")
        api("-e", "S3=http://vault:9000", "--network", "old-net")
        use("a name only another container was given", "unknown", "모름: old-api")
        api("-e", "S3=http://records:9000", "--network", "old-net", "--dns", "192.0.2.53")
        use("a container with its own name server", "unknown", "모름: old-api")
        api()
        p = subprocess.Popen(["/usr/bin/sleep", "600"], stdin=subprocess.DEVNULL, env=dict(STORE="http://depot:9000"))
        use("a container's name used outside the containers", "unknown", "모름: 컨테이너 밖의 프로그램 sleep")
        p.kill()
        p.wait()
        run("docker", "rm", "-f", "old-side")
        hosts = Path("/etc/hosts").read_text()
        Path("/etc/hosts").write_text(hosts + f"{far} far.test\n")
        api("-e", "S3=http://far.test:9000")
        use("a name of that PC", "yes", "예: old-api")
        Path("/etc/hosts").write_text(hosts + "192.0.2.77 far.test\n")
        use("a name this PC and the container may see differently", "unknown", "모름: old-api")
        Path("/etc/hosts").write_text(hosts)
        api("-e", 'SETTINGS={"objectStore":{"endpoint":"","bucket":"b"}}')
        use("nothing at all", "no")
        put(conf, json.dumps(dict(configurationReadiness=dict(objectStore=dict(endpoint=f"https://{far}", bucket="b")))))
        use("a settings file that is mounted", "yes", "예: old-api")
        real = put(files / "real/store.json", conf.read_bytes())
        conf.unlink()
        conf.symlink_to("../real/store.json")
        use("a settings file behind a link", "yes", "예: old-api")
        put(real, "{}")
        use("a link that says nothing", "no")
        real.unlink()
        use("a link to nowhere", "unknown", "읽지 못한 링크")
        conf.unlink()
        conf.symlink_to("settings.json")
        use("a link that goes round", "unknown", "읽지 못한 링크")
        conf.unlink()
        put(conf, "{}")
        moved = files.rename("/root/old-api-moved")
        use("a mounted folder that is gone", "unknown", "없어진")
        moved.rename(files)
        unit = put(Path("/root/old-copy.service"), f"[Service]\nExecStart=/usr/bin/mc mirror /x http://{far}:9000/b\n", 0o644)
        link = Path("/etc/systemd/system/old-copy.service")
        link.symlink_to(unit)
        use("a service linked from elsewhere", "yes", "예: 예약 작업이나 서비스 /etc/systemd/system")
        link.unlink()
        link.symlink_to("/root/not-there.service")
        use("a service link to nowhere: nothing can start", "no")
        link.unlink()
        link.symlink_to(link)
        use("a service link that goes round", "unknown", "읽지 못한 링크")
        link.unlink()
        ended = subprocess.Popen(["/usr/bin/true"], stdin=subprocess.DEVNULL, env=dict(STORE=f"{far}:9000"))
        time.sleep(1)
        use("a program that ended and was not collected yet", "no")
        ended.wait()
        folder = Path("/root/old-units")
        folder.mkdir()
        put(folder / "copy.conf", unit.read_text(), 0o644)
        link = Path("/etc/systemd/system/old-copy.service.d")
        link.symlink_to(folder)
        use("a linked folder of a service", "yes", "예: 예약 작업이나 서비스 /etc/systemd/system")
        link.unlink()
        job = put(Path("/etc/cron.d/old-copy"), f"0 3 * * * root mc mirror /x http://{far}:9000/b\n", 0o644)
        use("a scheduled job", "yes", "예: 예약 작업이나 서비스 /etc/cron.d")
        job.unlink()
        p = subprocess.Popen(["/usr/bin/sleep", "600"], stdin=subprocess.DEVNULL, env=dict(STORE=f"{far}:9000"))
        use("a program outside the containers", "yes", "예: 컨테이너 밖의 프로그램 sleep")
        p.kill()
        p.wait()
        sql(f"ALTER SYSTEM SET archive_command = 'mc cp %p http://{far}:9000/wal/%f'")
        use("the archive setting of the old database", "yes", "예: old-db")
        sql("ALTER SYSTEM RESET archive_command")
        use("nothing again", "no")
        plain = t.paste(block(nb, {**said, "예전 저장소가 있는 PC의 사내망 주소": "store"}))
        assert plain[0] == 2 and "형식" in plain[1]
        note("REFUSED", nb, "a name in place of an address", 2)
        for label, more in (("an address that cannot be", {"예전 저장소가 있는 PC의 사내망 주소": "999.999.999.999"}), ("a port that cannot be", {"NB-253a가 보여 준 사내망 포트": 90000})):
            plain = t.paste(block(nb, {**said, **more}))
            assert plain[0] == 2 and "주소나 포트" in plain[1] and "STORE_USE" not in plain[1]
            note("REFUSED", nb, label, 2)
        sql("CREATE ROLE reader LOGIN")
        plain = t.paste(block(nb, {**said, "옛 DB 관리자 이름": "reader"}))
        assert plain[0] == 2 and "모두 읽지 못했습니다" in plain[1] and "STORE_USE" not in plain[1]
        note("REFUSED", nb, "an account that cannot see every setting", 2)
        shim = put(Path("/root/few-bin/docker"), f'#!/bin/bash\n[ "$1" != inspect ] || set -- "${{@:1:$#-1}}"\nexec {shutil.which("docker")} "$@"\n', 0o700)
        t.paste("PATH=/root/few-bin:$PATH; hash -r")
        plain = t.paste(block(nb, said))
        t.paste("PATH=${PATH#/root/few-bin:}; hash -r")
        shim.unlink()
        assert plain[0] == 2 and "모두 읽지 못했습니다" in plain[1]
        note("REFUSED", nb, "Docker described fewer containers than it listed", 2)
        run("docker", "stop", "-t", "1", db)
        plain = t.paste(block(nb, said))
        assert plain[0] == 2 and "모두 읽지 못했습니다" in plain[1]
        note("REFUSED", nb, "the old database is off", 2)
    note("old use PASS")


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
        for part in dict(tools=[folder, unused, seals, kept], window=[window], store=[old_store], use=[old_use])[sys.argv[1]]:
            part()
