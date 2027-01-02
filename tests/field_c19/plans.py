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
import time
from secrets import token_hex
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
        public = ROOT / "founding-public-full"  # what NB-283 and NB-282 left for the plan that has expired
        public.mkdir(mode=0o700)
        for name, data in (("chain.pem", b"c"), ("plan.json", (source / "plan-full/plan.json").read_bytes()), ("node1.json", b"n")):
            (public / name).write_bytes(data)
            (public / name).chmod(0o600)
        kept, before, shown = ROOT / "founding-plans" / old, tree(source), tree(public)
        (public / "plan.json").write_bytes(b"{}")
        t.no("another plan in the public folder", "NB-221a", given(old, sha), "다른 계획이 있습니다", 1)
        (public / "plan.json").write_bytes((source / "plan-full/plan.json").read_bytes())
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
        (public / "chain.pem").chmod(0o666)
        t.no("a public file others can write", "NB-221a", given(old, sha), "root만 쓰는", 1)
        (public / "chain.pem").chmod(0o600)
        t.cut("NB-221a", given(old, sha), at=2)
        assert tree(source) == before and (kept / "handover.sha256").exists()
        t.cut("NB-221a", given(old, sha), at=2)
        assert tree(source) == before and not public.exists() and tree(kept / "handover/founding-public-full") == shown
        t.cut("NB-221a", given(old, sha), at=2)
        assert {p.name for p in source.iterdir()} == {"plan-full"} and {p.name for p in (kept / "handover").iterdir()} == {"history-full", "founding-public-full"}
        plan = source / "plan-full/owner.sig"
        plan.write_bytes(b"x")
        t.no("a file changed in between", "NB-221a", given(old, sha), "적어 둔 해시와 다릅니다", 1)
        plan.write_bytes(b"o")
        def all_kept():
            moved = kept / "handover/founding-public-full"
            there = tree(moved) == shown
            moved.rename(ROOT / "aside")
            try:
                return there and tree(kept / "handover") == before
            finally:
                (ROOT / "aside").rename(moved)
        line = f"PLAN_ARCHIVED {old} {sha} node3"
        for _ in range(2):  # and once more, after it is done
            t.ok("NB-221a", given(old, sha), line)
            assert all_kept() and not public.exists() and not list(source.iterdir())
        public.mkdir(mode=0o700)
        t.no("a new public folder is there already", "NB-221a", given(old, sha), "함께 있습니다", 1)
        public.rmdir()
        delivered(live, later)
        t.no("a new plan is there already", "NB-221a", given(old, sha), "함께 있습니다", 1)
        assert all_kept()
        # PC2 is another PC: no database, its own folders.
        shutil.rmtree(ROOT)
        ROOT.mkdir(mode=0o700)
        assert delivered(old, past) == sha
        public.mkdir(mode=0o700)  # only PC3's folder is put away
        t.no("another PC's line", "NB-221a", given(old, sha, "node2", line.replace(old, live)), "PC3부터 합니다", 2)
        t.ok("NB-221a", given(old, sha, "node2", line), f"PLAN_ARCHIVED {old} {sha} node2")
        assert public.is_dir() and not list(public.iterdir())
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
    CHECK = "first 또는 again. 준비일은 first, 준비일 도구를 놓은 뒤의 재점검은 again"

    def read(label, good, words, **change):
        row = {"PC1의 내부망 IPv4 주소": "127.0.0.1", "NB-225a 화면의 계정": os.environ["USER"], "PC5 접속 열쇠(개인키) 파일의 절대 경로": folder / "mine", "PC1의 호스트 키를 보관한 known_hosts의 절대 경로": known,
               "보관해 둔 PC1 호스트 키 지문. SHA256:으로 시작": host, "PC1 노드와 탐색에 쓸 포트. 쉼표로 나눔": "18443,18447", CHECK: "first"}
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
    read("neither the first nor the second reading", False, "빈칸을 확인하세요", **{CHECK: "later"})
    # This machine already has the product's folder, as PC1 has it on the second reading.
    seen = {p: call("stat", "-c", "%U %G %a", p).stdout.strip() for p in ("/opt", "/srv", "/etc", "/opt/saintvision")}
    clean = all(seen[p].split()[::2] in (["root", "755"], ["root", "711"], ["root", "750"]) for p in ("/opt", "/srv", "/etc")) and not any(Path(p).exists() for p in ("/srv/saintvision-node", "/etc/saintvision"))
    note("FACT the parents are root's alone and only the product's folder is there:", clean, seen["/opt/saintvision"])
    assert seen["/opt/saintvision"] and "19번 다름" in out, out
    out = read("the second reading", True, "PC1_FIRST_READ_DONE", **{CHECK: "again"})
    assert ("19번 PC1 앞에서 NB-254로 대조" if clean and seen["/opt/saintvision"] == "root root 755" else "19번 다름") in out, out
    assert tree_of(home) == before
    note("key PASS")


CANCEL = """import os, sys
from inv.containment import ContainmentReconciler
from inv.db import Database
import psycopg
dsn, tenant = sys.argv[1:]
with psycopg.connect(dsn) as c:
    epoch = c.execute("SELECT epoch::text FROM inv.control_epoch").fetchone()
    if epoch is None:
        epoch = c.execute("INSERT INTO inv.control_epoch(epoch) VALUES(gen_random_uuid()) RETURNING epoch::text").fetchone()
one = ContainmentReconciler(Database(dsn, recovery_epoch=epoch[0]))
for _ in range(int(os.environ.get("CANCEL_TIMES", "8"))):
    one.once(tenant)
"""


def old_runs():
    """NB-158: the owner reads the four old runs on the screen, they are kept, and the same four are found again later."""
    import psycopg
    from pg_full_schema import upgrade
    admin = os.environ["INV_TEST_ADMIN_DSN"]
    with psycopg.connect(admin, autocommit=True) as c:
        c.execute("CREATE DATABASE old_site")
    dsn = psycopg.conninfo.make_conninfo(admin, dbname="old_site")
    upgrade(dsn, "0067_audit_reader_revoke")  # the nearest the product has to the old site
    tenant, project, secret, late = str(uuid4()), "prj_" + "0" * 26, "synthetic words of the owner", "run_" + "0" * 25 + "7"
    ids = ["run_" + "0" * 25 + str(i) for i in range(5)]
    def put(c, run_id, state):
        c.execute("INSERT INTO inv.runs(tenant_id,project_id,run_id,state) VALUES(%s,%s,%s,%s)", (tenant, project, run_id, state))
        c.execute("UPDATE inv.runs SET event_sequence=1 WHERE run_id=%s", (run_id,))
    with psycopg.connect(dsn) as c:
        c.execute("INSERT INTO inv.tenants VALUES(%s,'a')", (tenant,))
        c.execute("INSERT INTO inv.projects(tenant_id,project_id) VALUES(%s,%s)", (tenant, project))
        c.execute("SET session_replication_role=replica")
        for run_id, state in zip(ids, ["draft"] * 3 + ["awaiting_approval", "succeeded"]):
            put(c, run_id, state)
            c.execute("INSERT INTO inv.outbox(tenant_id,run_id,event_id,event_type,payload,sequence) VALUES(%s,%s,%s,'inv.synthetic',%s,1)",
                      (tenant, run_id, str(uuid4()), json.dumps({"goal": f"{secret} {run_id[-1]} \u009b31m \u202e"})))
        c.execute("INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,can_request) VALUES(%s,%s,'asker',true)", (tenant, project))
        c.execute("""INSERT INTO inv.approval_requests(tenant_id,project_id,run_id,approval_id,requester_id,action_digest,policy_decision_id,
            policy_version,recovery_epoch,bound_run_version,required_approvals,status,created_at,expires_at)
            VALUES(%s,%s,%s,%s,'asker',%s,'d','v',%s,1,2,'pending',now()-interval '2 days',now()-interval '1 day')""",
                  (tenant, project, ids[3], "apr_" + "0" * 26, "1" * 64, str(uuid4())))
    home = Path("/var/lib/saintvision-old-runs")
    assert not home.exists()
    def given(step, when="none"):
        return {"show, save, check 중 하나": step, "check면 old, stop, worker, after 중 하나. 나머지는 none": when,
                "지금 읽을 DB의 컨테이너 이름": "saintvision-postgres", "그 DB의 이름": "old_site"}
    def turn(t, label, step, when, code, words, say=()):
        got, out, _ = t.paste(block("NB-158", given(step, when)), say=say)
        if got != code or words not in out:
            note("FAIL", "NB-158", label, got, out.replace(secret, "<words>")[-900:])
            raise AssertionError(label)
        note("OK" if code == 0 else "REFUSED", "NB-158", label, got)
        return out
    def reads(answer):
        keys = iter([" ", "q"])  # four runs do not fit on one screen: a page down, then the end
        return [("다 보셨으면 q", lambda: next(keys)), ("HOLD 를 적으세요: ", answer + "\r")]
    def change(words, *args):
        with psycopg.connect(dsn) as c:
            c.execute("SET session_replication_role=replica")
            c.execute(words, args)
    with Terminal() as owner, Terminal(hide=[secret]) as t:
        for one in (owner, t):
            one.helper("NB-T0")
        turn(t, "check before anything", "check", "old", 3, "확인 기록과 보관본이 없습니다")
        turn(t, "kept before the owner saw them", "save", "none", 3, "동의한 기록이 없습니다")
        turn(t, "a wrong pair", "show", "old", 2, "STEP과 WHEN")
        out = turn(owner, "the owner is not sure", "show", "none", 3, "OLD_RUNS_ANSWER HOLD", reads("HOLD"))
        assert all(f"{secret} {n}" in out for n in range(4)) and f"{secret} 4" not in out and "승인 대기" in out and "\u202e" not in out
        full = owner.raw.decode("utf-8", "replace")
        assert full.index("\x1b[?1049h") < full.index(secret) and full.rindex(secret) < full.rindex("\x1b[?1049l"), "the words stay on the screen"
        with Terminal(env=dict(TERM="linux")) as console:  # the PC's text console has no second screen to go back from
            console.helper("NB-T0")
            turn(console, "the text console, not sure", "show", "none", 3, "OLD_RUNS_ANSWER HOLD", reads("HOLD"))
            full = console.raw.decode("utf-8", "replace")
            assert "\x1b[?1049h" not in full and full.count(secret) >= 4 and full.rindex(secret) < full.index("\x1b[H\x1b[2J\x1b[3J"), "the words stay on the console"
        turn(t, "kept after HOLD", "save", "none", 3, "동의한 기록이 없습니다")
        turn(owner, "another word", "show", "none", 2, "답을 적지 않았습니다", reads("yes"))
        turn(owner, "the owner agrees", "show", "none", 0, "OLD_RUNS_ANSWER CANCEL_OK", reads("CANCEL_OK"))
        turn(t, "nothing kept yet", "check", "old", 3, "보관본이 없거나")
        # What the product would also let go of when it cancels: seen in the kept rows, each time, and then nothing goes on.
        of = lambda out: re.findall(r"^  ((?:inv|public)\.[a-z_]+ \d+)\r?$", out, re.M)
        held = (("inv.resource_leases", """INSERT INTO inv.resource_leases(tenant_id,project_id,run_id,resource_id,lease_id,amount,expires_at,recovery_epoch)
                    VALUES(%s,%s,%s,'r','lse_00000000000000000000000000',1,now()+interval '1 hour',gen_random_uuid())"""),
                ("public.workspace_edit_locks", """INSERT INTO public.workspace_edit_locks(tenant_id,project_id,run_id,workspace_id,lock_id,checkout_id,held_by_subject_id,content_sha256,input_size_bytes,recovery_epoch,bound_run_version)
                    VALUES(%s,%s,%s,'wsp_00000000000000000000000000',gen_random_uuid(),gen_random_uuid(),'asker',repeat('0',64),1,gen_random_uuid(),1)"""))
        for table, words in held:
            change(words, tenant, project, ids[3])
            first = of(turn(t, "held when it is kept: " + table, "save", "none", 3, "편집 잠금의 기록이 있습니다: " + table))
            files = {p.name: p.read_bytes() for p in home.iterdir()}
            change(f"DELETE FROM {table}")
            again = of(turn(t, "held, and pasted again: " + table, "save", "none", 3, "편집 잠금의 기록이 있습니다: " + table))
            assert table + " 1" in first and first == again and files == {p.name: p.read_bytes() for p in home.iterdir()}, (first, again)
            turn(t, "held, and checked all the same: " + table, "check", "old", 3, "편집 잠금의 기록이 있습니다: " + table)
            for path in home.glob("archive-*"):  # only here: on the site these stay and the work does not begin
                path.unlink()
        # The power goes after the rows are down and before their record.
        (home / "archive-0001.jsonl").write_text("{}\n")
        out = turn(t, "kept", "save", "none", 0, "OLD_RUNS_SAVED")
        kept = Path(re.search(r"(/\S+archive-0002\.jsonl)", out)[1])
        rows = [json.loads(x) for x in kept.read_text("utf-8").splitlines()]
        assert {x["row"]["run_id"] for x in rows if x["table"] == "inv.runs"} == set(ids[:4]) and kept.read_text("utf-8").count(secret) == 4
        before = sorted(p.name for p in home.iterdir())
        again = turn(t, "kept twice is one", "save", "none", 0, "OLD_RUNS_SAVED")
        assert of(out) == of(again) == sorted(f"{n} {c}" for n, c in __import__("collections").Counter(x["table"] for x in rows).items()) and len(of(out)) >= 3, (of(out), of(again))
        assert before == sorted(p.name for p in home.iterdir()) and home.stat().st_mode & 0o777 == 0o700
        assert all(p.stat().st_mode & 0o777 == 0o600 and p.stat().st_uid == 0 for p in home.iterdir() if p.name != "archive-0001.jsonl")
        assert not any(secret in p.read_text("utf-8") for p in home.glob("*.json"))
        turn(t, "before the old servers stop", "check", "old", 0, "OLD_RUNS_SAME old")
        good = kept.read_bytes()
        kept.write_bytes(good + b"\n")
        turn(t, "the kept file changed", "check", "stop", 3, "보관본이 없거나")
        kept.write_bytes(good)
        home.chmod(0o755)
        turn(t, "others may read the folder", "check", "old", 2, "root만 바꿀 수 있는 폴더가 아닙니다")
        home.chmod(0o700)
        for name in ("sshd", "tmux"):  # a window that is not the PC's own screen
            shell = Path("/root/windows") / name
            shell.parent.mkdir(exist_ok=True)
            shutil.copy2("/bin/bash", shell)
            owner.paste(f"{shell} --noprofile --norc -i")
            owner.helper("NB-T0")
            out = turn(owner, "inside " + name, "show", "none", 2, "PC3 본체 화면")
            assert secret not in out
            owner.paste("exit")
        upgrade(dsn, "0074_device_withdrawal")
        turn(t, "the same four after 0074", "check", "stop", 0, "OLD_RUNS_SAME stop")
        upgrade(dsn, "0091_single_operator_approval")
        out = turn(t, "the same four after 0091", "check", "stop", 0, "OLD_RUNS_SAME stop")
        assert "배정 차단: 꺼짐" in out
        change("INSERT INTO inv.tenant_controls(tenant_id,kill_switch) VALUES(%s,true) ON CONFLICT (tenant_id) DO UPDATE SET kill_switch=true", tenant)
        change("UPDATE inv.tenant_controls SET kill_switch=false")
        turn(t, "the stop did not reach the database", "check", "worker", 3, "켜져 있지 않습니다")
        change("UPDATE inv.tenant_controls SET kill_switch=true")
        for name in ("saintvision-worker", "saintvision-observer"):
            subprocess.run(["docker", "run", "-d", "--name", name, "--entrypoint", "sleep", "postgres:16", "600"], check=True, capture_output=True)
            turn(t, name + " runs already", "check", "worker", 3, "이미 돌고 있습니다: " + name)
            subprocess.run(["docker", "rm", "-f", name], check=True, capture_output=True)
        change("UPDATE inv.runs SET version=version+1 WHERE run_id=%s", ids[1])
        turn(t, "one was edited meanwhile", "check", "worker", 3, "지금의 네 건이 다릅니다")
        change("UPDATE inv.runs SET version=version-1 WHERE run_id=%s", ids[1])
        mark = home / "s7-started"
        assert not mark.exists() and not list(home.glob("before-*"))
        for when in ("worker", "after"):
            turn(t, "no recovery epoch to bind to, " + when, "check", when, 2, "복구 세대를 읽지 못했습니다")
        assert not mark.exists()
        change("INSERT INTO inv.control_epoch(epoch) VALUES(gen_random_uuid())")
        turn(t, "not cancelled yet", "check", "after", 3, "모두 취소되고")
        assert not mark.exists() and not list(home.glob("before-*"))
        marks = []
        for _ in range(2):  # the step begins again: the mark stays as it is
            out = turn(t, "before the worker", "check", "worker", 0, "OLD_RUNS_SAME worker")
            assert "배정 차단: 켜짐" in out
            marks.append((mark.stat().st_mode & 0o777, mark.stat().st_mtime_ns))
        assert marks[0] == marks[1] and marks[0][0] == 0o600
        assert len(list(home.glob("before-*"))) == 2 and not any(secret in p.read_text("utf-8") for p in home.glob("before-*"))
        bound = json.loads(mark.read_bytes())
        assert set(bound) == {"archive", "system", "oid", "epoch"} and bound["archive"] == hashlib.sha256(kept.read_bytes()).hexdigest() and all(isinstance(v, str) and v for v in bound.values())
        right = mark.read_bytes()
        mark.write_text(json.dumps(dict(bound, oid="1"), sort_keys=True) + "\n")
        turn(t, "a mark of another database", "check", "worker", 3, "이 DB의 것이 아닙니다")
        mark.write_bytes(right)
        runtime = token_hex(24)  # the product refuses an administrator: the worker has an ordinary login
        with psycopg.connect(admin, autocommit=True) as c:
            c.execute(f"CREATE ROLE old_site_worker LOGIN PASSWORD '{runtime}' NOSUPERUSER NOBYPASSRLS IN ROLE inv_kernel")
        worker = psycopg.conninfo.make_conninfo(dsn, user="old_site_worker", password=runtime)
        def cancel():  # the product's own worker step, as on the site: one unfinished run a call
            done = subprocess.run([sys.executable, "-B", "-c", CANCEL, worker, tenant], capture_output=True, text=True, timeout=120)
            if done.returncode:
                note("FAIL", "the product's cancelling", done.stderr.strip().splitlines()[-1][:300].replace(runtime, "<secret>"))
                raise AssertionError("cancel")
        with psycopg.connect(dsn) as c:
            c.execute("SET session_replication_role=replica")
            put(c, late, "draft")
        turn(t, "another four of the same kinds", "check", "worker", 3, "초안 3건과 승인 대기 1건이 아닙니다")
        change("DELETE FROM inv.runs WHERE run_id=%s", late)
        os.environ["CANCEL_TIMES"] = "1"
        cancel()
        turn(t, "one was cancelled meanwhile", "check", "worker", 3, "초안 3건과 승인 대기 1건이 아닙니다")
        turn(t, "only one cancelled", "check", "after", 3, "모두 취소되고")
        os.environ["CANCEL_TIMES"] = "8"
        cancel()
        assert not (home / "s7-checked").exists()
        turn(t, "the worker cancelled them", "check", "after", 0, "OLD_RUNS_CANCELLED 4")
        assert (home / "s7-checked").stat().st_mode & 0o777 == 0o600 and (home / "s7-checked").read_bytes() == right
        subprocess.run(["docker", "run", "-d", "--name", "saintvision-observer", "--entrypoint", "sleep", "postgres:16", "600"], check=True, capture_output=True)
        turn(t, "the observer came too early", "check", "after", 3, "observer가 먼저")
        subprocess.run(["docker", "rm", "-f", "saintvision-observer"], check=True, capture_output=True)
        wrong = []
        def moves(label, words, do, undo, *args):  # each is put back, so all are seen in one run
            change(do, *args)
            try:
                turn(t, label, "check", "after", 3, words)
            except AssertionError:
                wrong.append(label)
            change(undo, *args)
        moves("another value moved as well", "다른 값이 바뀌었습니다: inv.runs.attempt", "UPDATE inv.runs SET attempt=attempt+1 WHERE run_id=%s", "UPDATE inv.runs SET attempt=attempt-1 WHERE run_id=%s", ids[2])
        moves("the approval moved", "다른 값이 바뀌었습니다: inv.approval_requests.requester_id", "UPDATE inv.approval_requests SET requester_id='other'", "UPDATE inv.approval_requests SET requester_id='asker'")
        moves("another run moved", "다른 자료가 바뀌었습니다: inv.runs", "UPDATE inv.runs SET version=version+1 WHERE run_id=%s", "UPDATE inv.runs SET version=version-1 WHERE run_id=%s", ids[4])
        moves("another table moved", "다른 자료가 바뀌었습니다: inv.project_grants", "UPDATE inv.project_grants SET can_request=false", "UPDATE inv.project_grants SET can_request=true")
        moves("an old row moved", "옛 증거나 전달 행이", "UPDATE inv.outbox SET event_type='inv.other' WHERE run_id=%s AND sequence=1", "UPDATE inv.outbox SET event_type='inv.synthetic' WHERE run_id=%s AND sequence=1", ids[1])
        moves("one record too many", "순서나 개수와", "UPDATE inv.runs SET event_sequence=event_sequence+1 WHERE run_id=%s", "UPDATE inv.runs SET event_sequence=event_sequence-1 WHERE run_id=%s", ids[1])
        moves("the records in another order", "순서나 개수와", "UPDATE inv.outbox SET event_type='inv.other' WHERE run_id=%s AND sequence=3", "UPDATE inv.outbox SET event_type='inv.containment.run_cancelled' WHERE run_id=%s AND sequence=3", ids[1])
        moves("one ended another way", "모두 취소되고", "UPDATE inv.runs SET state='failed' WHERE run_id=%s", "UPDATE inv.runs SET state='cancelled' WHERE run_id=%s", ids[2])
        turn(t, "the same again", "check", "after", 0, "OLD_RUNS_CANCELLED 4")
        assert not wrong, wrong
    note("old runs PASS")


def login_tls():
    """NB-245 against a real TLS server: a root with and without its key usage, another root, another name."""
    import datetime
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization as ser
    from cryptography.hazmat.primitives.asymmetric import ec
    here = Path("/root/login-tls")
    here.mkdir(mode=0o700)
    now, one = datetime.datetime.now(datetime.timezone.utc), datetime.timedelta(days=1)
    def made(tag, usage):
        root, leaf = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
        name = lambda n: x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, n)])
        kind = x509.KeyUsage(False, False, False, False, False, True, True, False, False)
        def sign(subject, key, ca):
            b = (x509.CertificateBuilder().subject_name(name(subject)).issuer_name(name("login root " + tag)).public_key(key.public_key()).serial_number(x509.random_serial_number())
                 .not_valid_before(now - one).not_valid_after(now + one).add_extension(x509.BasicConstraints(ca, None), True)
                 .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False))
            if ca and usage:
                b = b.add_extension(kind, True)
            if not ca:
                b = (b.add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), False).add_extension(x509.ExtendedKeyUsage([x509.ExtendedKeyUsageOID.SERVER_AUTH]), False)
                     .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(root.public_key()), False))
            return b.sign(root, hashes.SHA256()).public_bytes(ser.Encoding.PEM)
        for file, raw in (("root.pem", sign("login root " + tag, root, True)), ("leaf.pem", sign("localhost", leaf, False)), ("key.pem", leaf.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()))):
            (here / f"{tag}-{file}").write_bytes(raw)
    made("good", True)
    made("bare", False)
    with Terminal() as t:
        t.helper("NB-T0")
        def turn(label, root, host, code, words):
            got, out, _ = t.paste(block("NB-245", {"서버 설정의 identity.issuer와 글자까지 같은 주소": f"https://{host}:28443/realms/a", "로그인 서버의 TLS를 확인할 루트 공개 인증서 파일의 절대 경로": here / f"{root}-root.pem"}))
            assert got == code and words in out, (label, got, out[-700:])
            note("OK" if code == 0 else "REFUSED", "NB-245", label, got)
        turn("nobody answers", "good", "localhost", 3, "통과하지 못했거나")
        for tag, code, words in (("good", 0, "LOGIN_TLS_STRICT_OK localhost:28443"), ("bare", 3, "통과하지 못했거나")):
            server = subprocess.Popen(["openssl", "s_server", "-accept", "28443", "-cert", here / f"{tag}-leaf.pem", "-key", here / f"{tag}-key.pem", "-quiet"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(1)
            try:
                turn("the root with its key usage" if code == 0 else "the root without its key usage", tag, "localhost", code, words)
                if code == 0:
                    turn("another root", "bare", "localhost", 3, "통과하지 못했거나")
                    turn("another name", "good", "127.0.0.1", 3, "통과하지 못했거나")
            finally:
                server.kill()
                server.wait()
    note("login tls PASS")


def revocations():
    """NB-246 as root: the first empty list, the same again, then another list, a loose mode and a link are left alone."""
    here, file = Path("/etc/saintvision"), Path("/etc/saintvision/revocations.json")
    here.mkdir(mode=0o755, exist_ok=True)
    here.chmod(0o755)
    assert not file.exists()
    with Terminal() as t:
        t.helper("NB-T0")
        def turn(label, code, words):
            got, out, _ = t.paste(block("NB-246", {}))
            assert got == code and words in out, (label, got, out[-700:])
            assert not list(here.glob(".revocations.*")), label
            note("OK" if code == 0 else "REFUSED", "NB-246", label, got)
        for label in ("the first list", "the same list again"):
            turn(label, 0, "REVOCATIONS_READY 0 /etc/saintvision/revocations.json")
            info = file.lstat()
            assert file.read_bytes() == b"[]\n" and (info.st_uid, info.st_mode & 0o7777, info.st_nlink) == (0, 0o600, 1), label
        rows = b'[{"certificateSHA256": "' + b"a" * 64 + b'", "serialNumber": "1", "reason": "superseded", "revokedAt": "2027-01-01T00:00:00Z"}]\n'
        file.write_bytes(rows)
        turn("a list with a certificate in it", 3, "이미 다른 내용이 있습니다")
        assert file.read_bytes() == rows
        file.write_bytes(b"[]\n")
        file.chmod(0o644)
        turn("a list others can read", 2, "root 소유 0600")
        assert file.stat().st_mode & 0o777 == 0o644
        file.chmod(0o600)
        os.link(file, here / "second-name")
        turn("a list with another name", 2, "다른 이름이 없는")
        (here / "second-name").unlink()
        file.unlink()
        file.symlink_to("/etc/hostname")
        turn("a link in its place", 2, "root 소유 0600")
        assert file.is_symlink()
        file.unlink()
        here.chmod(0o777)
        turn("a folder others can change", 2, "root만 바꿀 수 있는 폴더")
        assert not file.exists()
        here.chmod(0o755)
    note("revocations PASS")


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
        for way in ("-I", "-D"):
            subprocess.run(["sudo", "-n", "iptables", way, "INPUT", "-p", "tcp", "--dport", "18443", "-j", "DROP"], check=True)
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
            failed = []
            for part in (old_runs, login_tls, revocations):  # none needs another: one that stops does not hide the next
                try:
                    with where():
                        part()
                except Exception:
                    failed.append(part.__name__)
            assert not failed, failed
