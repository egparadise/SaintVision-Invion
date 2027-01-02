"""NB-221a (an expired plan is put away), NB-42 (the product's own revocation) and NB-225a/b (the first key of a PC). Synthetic values only."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from uuid import uuid4

from terminal import Terminal, block, note, where

ROOT = Path("/etc/saintvision")
OP, PIN, BEFORE, PLACE = "앞 계획의 작업 번호", "앞 plan.json의 SHA-256 64자", "node3이면 none, node2면 PC3에서 나온 PLAN_ARCHIVED 줄 전체", "node3 또는 node2"
TENANT, EPOCH = str(uuid4()), str(uuid4())


def database():
    import psycopg
    from common import REPO
    sys.path.insert(0, str(REPO / "tests"))
    from pg_full_schema import upgrade
    admin = os.environ["INV_TEST_ADMIN_DSN"]
    with psycopg.connect(admin, autocommit=True) as c:
        c.execute("CREATE DATABASE saintvision")
    dsn = psycopg.conninfo.make_conninfo(admin, dbname="saintvision")
    upgrade(dsn, "0091_single_operator_approval")
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute((REPO / "deploy/lan/transition/ledger.sql").read_text("utf-8"))
        c.execute("INSERT INTO inv.tenants VALUES(%s,'synthetic')", (TENANT,))
    return dsn


def delivered(operation, expires, root=ROOT):
    """What NB-220a and the relay leave behind: two folders of root-only files."""
    plan = json.dumps(dict(operation=operation, tenant=TENANT, expires=expires.strftime("%Y-%m-%dT%H:%M:%SZ")), separators=(",", ":"), sort_keys=True).encode()
    (root / "handover").mkdir(mode=0o700, exist_ok=True)
    for name, files in (("history-full", {"history.json": b"{}", "history.sig": b"h"}), ("plan-full", {"plan.json": plan, "operator.sig": b"s", "owner.sig": b"o"})):
        folder = root / "handover" / name
        folder.mkdir(mode=0o700)
        for file, raw in files.items():
            (folder / file).touch(0o600)
            (folder / file).write_bytes(raw)
    return hashlib.sha256(plan).hexdigest()


def tree(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def sealed(dsn):
    """NB-241: the closure of the first certificate path, as noted, as installed and as recorded."""
    import psycopg
    from common import Site
    place, sha, slot = "조직 번호 UUID", "S5에서 적은 close-bootstrap의 ledgerSha256 64자", "node3 또는 node2"
    file = ROOT / "node-transition-approval/issuance/bootstrap" / TENANT / "closure.json"
    file.parent.mkdir(parents=True, mode=0o700)
    file.touch(0o600)
    file.write_bytes(b'{"body":{"history":[]},"signature":"synthetic"}')
    pin = hashlib.sha256(file.read_bytes()).hexdigest()
    here = ROOT / "sv-approval/slot"

    def given(s="node3", h=pin, pc=None):
        here.write_text(pc or s)
        return {slot: s, place: TENANT, sha: h}
    with Site(pc3=True) as t, psycopg.connect(dsn, autocommit=True) as c:
        t.no("nobody wrote which PC this is", "NB-241", {slot: "node2", place: TENANT, sha: pin}, "", 2)
        here.parent.mkdir(mode=0o755)
        for said, real in (("node2", "node3"), ("node3", "node2"), ("node2", "node4")):
            t.no(f"{real} was called {said}", "NB-241", given(said, pc=real), "이 PC의 자리는", 2)
        t.ok("NB-241", given("node2"), "SEALED_HISTORY_SAME node2 " + pin)
        t.no("PC3 never recorded it", "NB-241", given(), "DB의 봉인 기록이 없거나", 3)
        c.execute("INSERT INTO inv.bootstrap_closures(tenant_id,plan_sha256,ledger_sha256,closed_by) VALUES(%s,%s,%s,'synthetic')", (TENANT, "1" * 64, "2" * 64))
        t.no("another seal was recorded", "NB-241", given(), "DB의 봉인 기록이 없거나", 3)
        with c.transaction():
            c.execute("SET LOCAL session_replication_role=replica")
            c.execute("UPDATE inv.bootstrap_closures SET ledger_sha256=%s WHERE tenant_id=%s", (pin, TENANT))
        t.no("another number was noted", "NB-241", given(h="0" * 64), "S5에서 적은 값과 다릅니다", 3)
        for s in ("node3", "node2"):
            t.ok("NB-241", given(s), f"SEALED_HISTORY_SAME {s} {pin}")
        file.chmod(0o666)
        t.no("others can change the file", "NB-241", given(), "root만 바꿀 수 있는", 2)
        file.chmod(0o600)
        os.chown(file, 1000, 0)
        t.no("somebody else's file", "NB-241", given(), "root만 바꿀 수 있는 파일", 2)
        os.chown(file, 0, 0)
        os.link(file, file.with_name("second"))
        t.no("a second name for the file", "NB-241", given(), "root만 바꿀 수 있는 파일", 2)
        file.with_name("second").unlink()
        file.rename(file.with_name("moved"))
        file.symlink_to(file.with_name("moved"))
        t.no("a link in its place", "NB-241", given(), "절대 경로의 파일이 아닙니다", 2)
        file.unlink()
        file.with_name("moved").rename(file)
        folder = file.parent
        folder.chmod(0o777)
        t.no("a folder others can write", "NB-241", given(), "root만 바꿀 수 있는 폴더", 2)
        folder.chmod(0o700)
        folder.rename(folder.with_name("elsewhere"))
        folder.symlink_to(folder.with_name("elsewhere"))
        t.no("a linked folder", "NB-241", given(), "root만 바꿀 수 있는 폴더", 2)
        folder.unlink()
        folder.with_name("elsewhere").rename(folder)
        t.no("no number at all", "NB-241", given(h="abc"), "고치세요", 2)
        t.paste("docker() { return 1; }")
        t.no("the database does not answer", "NB-241", given(), "봉인 기록을 읽지 못했습니다", 2)
        t.paste("unset -f docker")
        t.ok("NB-241", given(), "SEALED_HISTORY_SAME node3 " + pin)
        file.write_bytes(file.read_bytes() + b" ")
        for s in ("node3", "node2"):
            t.no("the file changed on " + s, "NB-241", given(s), "S5에서 적은 값과 다릅니다", 3)
    shutil.rmtree(ROOT / "node-transition-approval/issuance/bootstrap")
    shutil.rmtree(here.parent)
    note("sealed PASS")


def archive(dsn):
    import psycopg
    from common import Site
    ROOT.mkdir(mode=0o700, exist_ok=True)
    past, later = (datetime.now(timezone.utc) + timedelta(hours=h) for h in (-1, 1))
    live, old = str(uuid4()), str(uuid4())
    source = ROOT / "handover"
    with Site(pc3=True) as t:
        sha = delivered(live, later)
        given = lambda op, pin, slot="node3", before="none": {PLACE: slot, OP: op, PIN: pin, BEFORE: before}
        t.no("a plan that is still good", "NB-221a", given(live, sha), "아직 쓸 수 있는 계획", 1)
        shutil.rmtree(source)
        sha = delivered(old, past)
        kept, before = ROOT / "founding-plans" / old, tree(source)
        t.no("another hash", "NB-221a", given(old, "0" * 64), "앞 계획과 다릅니다", 1)
        t.no("another operation", "NB-221a", given(live, sha), "앞 계획과 다릅니다", 1)
        t.no("PC2 before PC3", "NB-221a", given(old, sha, "node2"), "PC3부터 합니다", 2)
        (source / "bundles").mkdir(mode=0o700)
        t.no("after enrolment", "NB-221a", given(old, sha), "노드 묶음이 있습니다", 1)
        (source / "bundles").rmdir()
        (ROOT / "sv-approval").mkdir(mode=0o700)
        (ROOT / "sv-approval/scope.json").write_bytes(b"{}")
        t.no("sealed for renewals", "NB-221a", given(old, sha), "갱신 전용으로 봉인", 1)
        shutil.rmtree(ROOT / "sv-approval")
        source.chmod(0o755)
        t.no("a folder others can read", "NB-221a", given(old, sha), "root만 쓰는", 1)
        source.chmod(0o700)
        with psycopg.connect(dsn, autocommit=True) as c:
            c.execute("INSERT INTO sv_transition.operations(operation,scope,batch,plan_digest,digest,phase) VALUES(%s,%s,%s,%s,%s,'prepared')", (old, TENANT + "/synthetic", "1" * 64, "2" * 64, "3" * 64))
            t.no("the founding has begun", "NB-221a", given(old, sha), "DB에 창설 기록이 있습니다", 1)
            c.execute("DELETE FROM sv_transition.operations")
        holder = subprocess.Popen(["flock", "/run/sv-round.lock", "sleep", "300"])
        try:
            for _ in range(100):
                if subprocess.run(["flock", "-n", "/run/sv-round.lock", "true"]).returncode:
                    break
            t.no("files are being carried", "NB-221a", given(old, sha), "나르는 명령이 돌고 있습니다", 2)
        finally:
            subprocess.run(["pkill", "-P", str(holder.pid)])
            holder.kill()
            holder.wait()
        assert tree(source) == before and not kept.exists()
        t.cut("NB-221a", given(old, sha), at=1)
        assert tree(source) == before
        t.cut("NB-221a", given(old, sha), at=2)
        assert tree(source) == before and (kept / "handover.sha256").exists()
        t.cut("NB-221a", given(old, sha), at=2)
        assert {p.name for p in source.iterdir()} == {"plan-full"} and {p.name for p in (kept / "handover").iterdir()} == {"history-full"}
        plan = source / "plan-full/owner.sig"
        plan.write_bytes(b"x")
        t.no("a file changed in between", "NB-221a", given(old, sha), "적어 둔 해시와 다릅니다", 1)
        plan.write_bytes(b"o")
        line = f"PLAN_ARCHIVED {old} {sha} node3"
        for _ in range(2):  # and once more, after it is done
            t.ok("NB-221a", given(old, sha), line)
            assert tree(kept / "handover") == before and not list(source.iterdir())
        delivered(live, later)
        t.no("a new plan is there already", "NB-221a", given(old, sha), "함께 있습니다", 1)
        assert tree(kept / "handover") == before
        # PC2 is another PC: no database, its own folders.
        shutil.rmtree(ROOT)
        ROOT.mkdir(mode=0o700)
        assert delivered(old, past) == sha
        t.no("another PC's line", "NB-221a", given(old, sha, "node2", line.replace(old, live)), "PC3부터 합니다", 2)
        t.ok("NB-221a", given(old, sha, "node2", line), f"PLAN_ARCHIVED {old} {sha} node2")
        assert tree(kept / "handover") == before
    shutil.rmtree(ROOT)
    note("archive PASS")


def revoke(dsn):
    """Real migrations and the product's own command; the certificates and the state are only as deep as this command reads them."""
    import psycopg
    from common import PRIVATE, REPO, Site, run
    nodes = ["nod_" + "0" * 25 + str(i) for i in range(1, 6)]
    state, bundle = PRIVATE / "state", PRIVATE / "bundle"
    for folder in (state, bundle):
        folder.mkdir(mode=0o700)
    secret = psycopg.conninfo.conninfo_to_dict(dsn)["password"]
    (state / "private-state.json").write_text(json.dumps(dict(tenantId=TENANT, adminDSN=dsn, serverIP="10.99.0.1", nodes=[dict(nodeId=n, nodeIP=f"10.99.0.{i}", provisioned=True) for i, n in enumerate(nodes, 11)])))
    cert = b"-----BEGIN CERTIFICATE-----\nc3ludGhldGlj\n-----END CERTIFICATE-----\n"
    (state / "control-cert.pem").write_bytes(cert)
    with psycopg.connect(dsn, autocommit=True) as c:
        for i, node in enumerate(nodes):
            c.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch,clock_skew_seconds) VALUES(%s,%s,'online',%s,0)", (TENANT, node, EPOCH))
            c.execute("INSERT INTO inv.node_channels(tenant_id,node_id,recovery_epoch,version,endpoint,certificate_sha256,certificate_not_after,enabled) VALUES(%s,%s,%s,1,%s,%s,now()+interval '1 day',true)",
                      (TENANT, node, EPOCH, f"https://10.99.0.{11 + i}:18443", str(i) * 64))
            c.execute("INSERT INTO inv.node_channel_audit(tenant_id,node_id,version,action,certificate_sha256) VALUES(%s,%s,1,'provision',%s)", (TENANT, node, str(i) * 64))

    def volumes(tag, pem=cert, inside=nodes):
        for part, name, config in (("api", "api.json", dict(identity=dict(tenant_id=TENANT), workspace=dict(nodeId=inside[0], destinations=[dict(nodeId=n) for n in inside[1:]], tls=dict(certificate_file="/run/saintvision/api-cert.pem")))),
                                   ("worker", "worker.json", dict(tls=dict(certificate_file="/run/saintvision-worker/worker-cert.pem")))):
            box = PRIVATE / (tag + "-" + part)
            box.mkdir(mode=0o755)
            (box / name).write_text(json.dumps(config))
            (box / (part + "-cert.pem")).write_bytes(pem)
            run("docker", "volume", "create", box.name)
            run("docker", "run", "--rm", "--network", "none", "--entrypoint", "sh", "-v", f"{box}:/from:ro", "-v", f"{box.name}:/to", "postgres:16", "-c", "cp /from/* /to/ && chown -R 65532:65532 /to && chmod 700 /to && chmod 600 /to/*")
    volumes("now")
    volumes("other", b"another server\n")
    volumes("short", inside=nodes[:4])

    def phase(name, staged=(), version=1):
        raw = json.dumps(dict(nodes=[dict(nodeId=n, currentChannelVersion=version if n not in staged else 99, targetChannelVersion=version if n in staged else version + 1) for n in nodes])).encode()
        (bundle / "batch.json").write_bytes(raw)
        (state / "leaf-rotation-batch.json").write_text(json.dumps(dict(phase=name, bundlePath=str(bundle), stagedNodeIds=list(staged), batchDigest=hashlib.sha256(raw).hexdigest())))
    channels = lambda: psycopg.connect(dsn).execute("SELECT node_id,version,enabled FROM inv.node_channels ORDER BY node_id").fetchall()
    first, target, second = channels(), nodes[1], nodes[2]

    def given(node=target, reason="cessation-of-operation", api="now-api", worker="now-worker"):
        return {"회수할 노드 ID": node, "사유 다섯 가지 중 하나": reason, "지금 서버 인증서가 든 API 설정 볼륨 이름. 키가 새어 급하면 none": api, "그 볼륨과 함께 만든 worker 설정 볼륨 이름. 키가 새어 급하면 none": worker}
    with Site(pc3=True, hide=[secret]) as t:
        t.helper("NB-T2", {"대조한 정기갱신 패키지 폴더": REPO, "state 폴더": state, "이번 묶음 폴더": bundle})
        no = lambda label, words, **kw: t.no(label, "NB-42", given(**kw), words)
        no("a volume that is not there", "적은 볼륨이 없습니다", api="absent")
        no("a server certificate that is not the present one", "지금 것이 아닙니다", api="other-api", worker="other-worker")
        no("only the worker is another one", "지금 것이 아닙니다", worker="other-worker")
        no("a volume with four nodes", "지금의 등록과 다릅니다", api="short-api", worker="short-worker")
        no("a node of nobody", "등록된 노드가 아닙니다", node="nod_" + "0" * 26)
        no("unchecked without a leaked key", "키가 새었을 때", api="none", worker="none")
        phase("unknown")
        no("an unknown step", "갱신 단계를 알 수 없습니다")
        phase("staged", nodes[:2], version=7)
        no("other channel numbers", "갱신 단계와 다릅니다")
        phase("staged", nodes[:2])
        (bundle / "batch.json").write_bytes(b"{}")
        no("another bundle", "갱신 묶음과 진행 기록이 다릅니다")
        phase("switched", nodes)
        no("after the switch with the old volume", "NB-154(renewed)", api="other-api", worker="other-worker")
        t.no("the wrong number", "NB-42", given(), "실행하지 않았습니다", answer=lambda n: target + " 0000" if n != "0000" else target + " 1111")
        t.no("another node typed", "NB-42", given(), "실행하지 않았습니다", target=second)
        assert channels() == first and "credentialRevoked" not in (state / "private-state.json").read_text()
        phase("staged", nodes[:2])
        out = t.ok("NB-42", given(), '"channel": "revoked"', target=target)
        assert "REVOKE_VOLUME_READY staged 5" in out and [r for r in channels() if r != (target, 2, False)] == [r for r in first if r[0] != target]
        out = t.ok("NB-42", given(), '"channel": "already-revoked"', target=target)
        t.no("another reason the second time", "NB-42", given(reason="superseded"), "", target=target)
        no("the next node with that volume", "지금의 등록과 다릅니다", node=second)
        out = t.ok("NB-42", given(second, "key-compromise", "none", "none"), '"channel": "revoked"', target=second)
        assert "다음에 할 일" in out and [r[2] for r in channels()] == [True, False, False, True, True]
    note("revoke PASS")


def key(folder):
    """As an ordinary account at the PC itself, with the PC's real SSH server."""
    home, folder = Path.home(), Path(folder)
    assert os.geteuid()
    call = lambda *a, **kw: subprocess.run([str(x) for x in a], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60, **kw)
    for name in ("mine", "other", "other2"):
        assert not call("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "synthetic", "-f", folder / name).returncode
    finger = lambda path: call("ssh-keygen", "-lf", path).stdout.split()[1]
    host = finger("/etc/ssh/ssh_host_ed25519_key.pub")
    known = folder / "known"
    known.write_text("127.0.0.1 " + Path("/etc/ssh/ssh_host_ed25519_key.pub").read_text())
    keys = home / ".ssh/authorized_keys"
    secret = (folder / "mine.pub").read_text().split()[1]

    def given(step="add", **change):
        row = dict(file=folder / "mine.pub", fp=finger(folder / "mine.pub"), host=host, where="127.0.0.1")
        row.update(change)
        return {"add 또는 remove": step, "PC5 공개키 파일의 절대 경로": row["file"], "PC5 화면에서 적어 온 공개키 지문. SHA256:으로 시작": row["fp"],
                "보관해 둔 PC1 호스트 키 지문. SHA256:으로 시작": row["host"], "PC5의 내부망 IPv4 주소": row["where"]}

    def enters():
        return call("ssh", "-F", "none", "-i", folder / "mine", "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", f"UserKnownHostsFile={known}", "-o", "GlobalKnownHostsFile=none", "-o", "StrictHostKeyChecking=yes", "127.0.0.1", "true").returncode == 0
    with Terminal(cwd=str(home)) as t:
        def turn(label, good, words, values, **kw):
            code, out, _ = t.paste(block("NB-225a", values), **kw)
            if (code == 0) != good or words not in out:
                note("FAIL", "NB-225a", label, code, out[-700:])
                raise AssertionError(label)
            note("OK" if good else "REFUSED", "NB-225a", label, code)
        yes = dict(paper=lambda word: word)
        turn("another fingerprint", False, "적어 온 지문과 다릅니다", given(fp=finger(folder / "other.pub")))
        turn("another PC", False, "PC1이 맞는지", given(host=finger(folder / "other.pub")))
        turn("a private key", False, "공개키 파일은", given(file=folder / "mine"))
        t.paste("export SSH_CONNECTION=synthetic")
        turn("an SSH window", False, "SSH 창입니다", given())
        t.paste("unset SSH_CONNECTION")
        turn("not confirmed", False, "확인하지 않았습니다", given(), paper=lambda word: "no")
        assert not keys.exists() and not enters()
        keys.parent.mkdir(mode=0o700, exist_ok=True)
        keys.write_text((folder / "other.pub").read_text().rstrip("\n"))  # someone else's key, without a last newline
        keys.chmod(0o666)
        turn("a file others can write", False, "다른 사람이 쓸 수 있습니다", given())
        keys.chmod(0o600)
        turn("add", True, "PC1_KEY_READY", given(), **yes)
        assert enters() and keys.read_text().startswith((folder / "other.pub").read_text()) and keys.read_text().count(secret) == 1
        turn("add again", True, "이미 등록되어", given())
        turn("another address the second time", False, "다른 조건으로", given(where="10.99.0.5"))
        turn("remove", True, "PC1_KEY_REMOVED", given("remove"), **yes)
        turn("remove again", True, "등록된 열쇠가 없습니다", given("remove"))
        assert not enters() and keys.read_text() == (folder / "other.pub").read_text()
        turn("add for another address", True, "PC1_KEY_READY", given(where="10.99.0.5"), **yes)
        assert not enters()
        turn("remove that one", True, "PC1_KEY_REMOVED", given("remove", where="10.99.0.5"), **yes)
        turn("add for the reading", True, "PC1_KEY_READY", given(), **yes)
    # NB-225b in PowerShell, with Windows' ssh.exe paths leading to this machine's ssh. Linux PowerShell, so not the field's 5.1.
    windows = folder / "windows"
    (windows / "System32/OpenSSH").mkdir(parents=True)
    for name in ("ssh", "ssh-keygen"):
        (windows / "System32/OpenSSH" / (name + ".exe")).symlink_to(shutil.which(name))
    before = tree_of(home)

    def read(label, good, words, **change):
        row = {"PC1의 내부망 IPv4 주소": "127.0.0.1", "NB-225a 화면의 계정": os.environ["USER"], "PC5 접속 열쇠(개인키) 파일의 절대 경로": folder / "mine", "PC1의 호스트 키를 보관한 known_hosts의 절대 경로": known,
               "보관해 둔 PC1 호스트 키 지문. SHA256:으로 시작": host, "PC1 노드와 탐색에 쓸 포트. 쉼표로 나눔": "18443,18447"}
        row.update(change)
        script = folder / "b.ps1"
        script.write_text(block("NB-225b", row), encoding="utf-8")
        done = call("pwsh", "-NoProfile", "-File", script, env=dict(os.environ, HOME=str(folder), SystemRoot=str(windows), LOCALAPPDATA=str(folder / "local")))
        out = done.stdout + done.stderr
        if (done.returncode == 0) != good or words not in out:
            note("FAIL", "NB-225b", label, done.returncode, out[-900:])
            raise AssertionError(label)
        note("OK" if good else "REFUSED", "NB-225b", label, done.returncode)
        return out
    read("another host key", False, "접속하지 않았습니다", **{"보관해 둔 PC1 호스트 키 지문. SHA256:으로 시작": finger(folder / "other.pub")})
    read("a key that is not registered", False, "PC1을 읽지 못했습니다", **{"PC5 접속 열쇠(개인키) 파일의 절대 경로": folder / "other2"})
    out = read("read", True, "PC1_FIRST_READ_DONE")
    assert all(f"{n}번 " in out for n in range(11, 23)), out
    assert "16번 맞음" in out and "12번 읽지 못함" in out and "18번 읽지 못함" in out and "22번 다름 또는 읽지 못함" in out, out
    out = read("a port in use", True, "PC1_FIRST_READ_DONE", **{"PC1 노드와 탐색에 쓸 포트. 쉼표로 나눔": "18443,22"})
    assert "16번 다름" in out, out
    assert tree_of(home) == before
    note("key PASS")


def gate():
    """NB-242 and NB-243 at the PC itself: real ufw, nft and iptables rules. The account needs no password here."""
    assert os.geteuid()
    with Terminal(cwd=str(Path.home())) as t:
        def turn(name, label, good, words, values=(), code=None):
            got, out, _ = t.paste(block(name, values))
            if (got == 0) != good or words not in out or (code is not None and got != code):
                note("FAIL", name, label, got, out[-700:])
                raise AssertionError(label)
            note("OK" if good else "REFUSED", name, label, got)
            return out
        rules = lambda pin="read", ports="18443,18447", pc="127.0.0.3": {"PC3의 내부망 IPv4 주소": pc, "NB-225b에 적은 포트. 쉼표로 나눔": ports, "read 또는 관리자가 승인한 64자": pin}
        t.paste("export SSH_CONNECTION=synthetic")
        turn("NB-242", "an SSH window", False, "SSH 창입니다", rules(), 2)
        t.paste("unset SSH_CONNECTION")
        out = turn("NB-242", "read is not a pass", False, "아직 통과가 아닙니다", rules(), 3)
        pin = re.search(r"RULES_SHA256 ([0-9a-f]{64})", out)[1]
        assert "== nft" in out and "PC1_FIREWALL_OK" not in out
        turn("NB-242", "approved", True, "PC1_FIREWALL_OK " + pin, rules(pin))
        turn("NB-242", "other ports than approved", False, "승인한 값과 다릅니다", rules(pin, ports="18443"), 2)
        turn("NB-242", "another PC3 than approved", False, "승인한 값과 다릅니다", rules(pin, pc="127.0.0.4"), 2)
        rule = ["-p", "tcp", "--dport", "18443", "-j", "DROP"]
        subprocess.run(["sudo", "-n", "iptables", "-I", "INPUT", *rule], check=True)
        turn("NB-242", "a rule that came later", False, "승인한 값과 다릅니다", rules(pin), 2)
        subprocess.run(["sudo", "-n", "iptables", "-D", "INPUT", *rule], check=True)
        turn("NB-242", "the approved rules again", True, "PC1_FIREWALL_OK", rules(pin))
        note("FACT compose", subprocess.run(["docker", "compose", "version", "--short"], capture_output=True, text=True).stdout.strip())
        turn("NB-243", "age is not installed", False, "아직 없는 프로그램: age age-keygen", code=2)
        subprocess.run(["sudo", "-n", "apt-get", "install", "-qq", "-y", "age"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        turn("NB-243", "installed", True, "PC1_TOOLS_READY")
    note("gate PASS")


def tree_of(folder):
    return {str(p): (p.stat().st_mtime_ns, p.stat().st_size) for p in folder.rglob("*") if p.is_file()}


if __name__ == "__main__":
    with where():
        if sys.argv[1] == "key":
            key(sys.argv[2])
        elif sys.argv[1] == "gate":
            gate()
        else:
            assert os.environ["GITHUB_ACTIONS"] == "true" and os.geteuid() == 0
            dsn = database()
            sealed(dsn)
            archive(dsn)
            revoke(dsn)
