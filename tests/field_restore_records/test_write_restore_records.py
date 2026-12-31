"""일회용 GitHub Ubuntu 작업 전용. 실제 pc3_restore, 실제 age, 실제 root 경로로 끝까지 돌린다.

후보 10(21d1c2a3)의 시험용 노드 묶음(pg_withdrawal_command.Renewed)을 쓴다. 바꿔 끼운 것은 그 묶음이 이미
바꿔 끼우는 것(lan_pilot의 묶음 읽기, 이탈 원장 읽기, 장비 증명 확인)뿐이다. 경로 소유자 검사,
암호, 백업, 복원, 서명 검증은 후보의 코드 그대로다.
"""
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb
import pytest

import node_departure_receipt as receipt
import node_requester_identity as requester
import node_withdrawal_command as command
import pg_withdrawal_command as fixture
from five_fleet_containment import change_gate
from inv.ids import new_id
from lan_pki import ca_pair, fingerprint, issue, pem
from node_departure_receipt import canonical, digest
from node_transition_approval import TRUST, secure
from withdrawal_departure_fixture import departure_guard
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import write_restore_records as tool

HERE, REPO = Path(__file__).resolve().parent, Path(os.environ["GITHUB_WORKSPACE"])
LEDGER = "withdrawal_ledger"
database = fixture.database
pytestmark = pytest.mark.skipif(os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted", reason="일회용 작업 전용")


def documented(name, **values):
    """README에 적힌 명령을 그대로 실행한다."""
    text = (HERE/"README.md").read_text("utf-8")
    block, = re.findall(rf"<!-- run:{name} -->\n```bash\n(.*?)```", text, re.S)
    return subprocess.run(["bash", "-c", block], check=True, capture_output=True, text=True,
                          env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", **{k: str(v) for k, v in values.items()}}).stdout


def restore_tool(*args):
    done = subprocess.run([sys.executable, REPO/"tools/pc3_restore.py", *map(str, args)], capture_output=True)
    assert done.returncode == 0, done.stderr.decode()
    return done.stdout


def replica(dsn, *statements):
    """시험 준비에서만 불변 규칙을 비켜 간다."""
    with psycopg.connect(dsn, autocommit=True) as db:
        db.execute("SET session_replication_role=replica")
        for statement, values in statements:
            db.execute(statement, values)


class Site(fixture.Renewed):
    """남은 노드는 실제 인증서와 실제 모양의 정책을 가진 채 묶음과 마감에 들어간다."""

    def issue(self, nodes, **options):
        import peer_policy_phase as phase
        ca, self.certificates, self.policies = ca_pair(), {}, {}
        for node in nodes:
            if node == self.node:
                continue
            cert = issue(*ca, Ed25519PrivateKey.generate().public_key(), f"spiffe://fixture/{node}", address="127.0.0.1")
            self.certificates[node], self.versions[node] = pem(cert), (2, fingerprint(cert))
            self.policies[node] = canonical(dict(
                version=8, tenantId=self.tenant, nodeId=node, recoveryEpoch=self.epoch,
                expiresAt=(self.now+timedelta(days=5)).isoformat(), clientFingerprints=["d"*64]))
            replica(self.dsn, ("UPDATE inv.node_channels SET certificate_sha256=%s WHERE node_id=%s", (fingerprint(cert), node)))
        plain = phase.canonical

        def with_policy(value):
            if isinstance(value, dict) and value.get("nodeId") in self.policies and "finalPeerPolicySHA256" in value:
                value["finalPeerPolicySHA256"] = digest(self.policies[value["nodeId"]])
            return plain(value)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(phase, "canonical", with_policy)
            return super().issue(nodes, **options)


class Field:
    def __init__(self, base, dsn, epoch, monkeypatch):
        for module in (receipt, requester):
            monkeypatch.setattr(module, "TRUST", base/"trust", raising=False)
        self.base, self.dsn = base, dsn
        self.site = site = Site(base, dsn, epoch, monkeypatch)
        self.nodes = sorted(row["nodeId"] for row in site.stored["remaining"])
        with psycopg.connect(dsn, autocommit=True) as db:
            departure_guard(db, enabled=True)
        self.key = base/"recovery-key"
        subprocess.run(["age-keygen", "-o", self.key], check=True, stderr=subprocess.DEVNULL)
        self.key.chmod(0o600)
        self.recipient = subprocess.check_output(["age-keygen", "-y", self.key], text=True).strip()
        self.inbox = base/"inbox"
        self.inbox.mkdir()
        for node in self.nodes:
            self.back_up_node(node)
        self.snapshot = base/"snapshot"
        options = ("--ledger-owner", LEDGER, "--expect-renewal", "extended")
        pin = json.loads(restore_tool("backup", "--directory", self.snapshot, "--revision", "0090_renewal_survivors",
                                      *options))["transferSha256"]
        self.result = base/"restore-result.json"
        self.result.write_bytes(restore_tool("restore", "--directory", self.snapshot, "--manifest-sha256", pin,
                                             "--image", os.environ["RESTORE_IMAGE"], *options))
        self.backups = base/"backups"
        documented("server", KEY=self.key, SNAPSHOT=self.snapshot, INBOX=self.inbox, BACKUPS=self.backups)

    def back_up_node(self, node):
        root = self.base/("worker-"+node)
        config, state = root/"config", root/"config/state"
        (state/"journal").mkdir(parents=True)
        (config/"node-cert.pem").write_bytes(self.site.certificates[node])
        (config/"node-key.pem").write_text("PLAINTEXT-FIXTURE-KEY")
        (state/"journal/allocation.json").write_text("{}")
        (state/"peer-policy.json").write_bytes(self.site.policies[node])
        (root/"fixed-host.json").write_text(json.dumps(dict(node=node, configSource=str(config), stateSource=str(state))))
        documented("node", WORKER_ROOT=root, RECIPIENT=self.recipient, OUT=root/"out")
        for item in (root/"out").iterdir():
            shutil.copy2(item, self.inbox/item.name)

    def write(self, output, **changes):
        values = {"state": self.site.root, "commits": self.site.commits, "backups": self.backups,
                  "recovery-identity": self.key, "manifest": self.snapshot/"manifest.json",
                  "restore-result": self.result, "output": output} | changes
        argv = [str(item) for name, value in values.items() for item in ("--"+name.replace("_", "-"), value)]
        return tool.run(self.site.pilot(), tool.parser().parse_args(argv))

    def releases(self):
        with psycopg.connect(self.dsn) as db:
            return db.execute("SELECT count(*) FROM sv_transition.withdrawal_releases").fetchone()[0]


@pytest.fixture(scope="module")
def field(tmp_path_factory, database):
    base = tmp_path_factory.mktemp("field")
    secure(base)  # 진짜 경로 검사가 통과하는 곳에서만 시험한다.
    with pytest.MonkeyPatch.context() as monkeypatch:
        yield Field(base, *database, monkeypatch)


def refused(field, match, **changes):
    output = field.base/"refused"
    with pytest.raises(ValueError, match=match):
        field.write(output, **changes)
    assert not output.exists() and not list(field.base.glob(".records-*"))
    assert field.releases() == 0 and not (field.site.root/"leaf-rotation.lock").exists()


@pytest.fixture
def copy(field, tmp_path):
    target = tmp_path/"backups"
    shutil.copytree(field.backups, target)  # copy2라 시각과 권한이 그대로다.
    target.chmod(0o700)
    return target


def encrypt(field, path, raw, *, recipient=None):
    path.write_bytes(subprocess.run(["age", "-r", recipient or field.recipient], input=raw, capture_output=True,
                                    check=True).stdout)
    path.chmod(0o600)


def test_copy_alone_is_accepted(field, copy, tmp_path):
    """거절 시험의 출발점이 그 자체로는 통과한다."""
    assert len(field.write(tmp_path/"records", backups=copy)["members"]) == 4


def test_missing_and_extra_files(field, copy):
    path = copy/(field.nodes[1]+"-state.tar.age")
    raw = path.read_bytes()
    path.unlink()
    refused(field, "백업이 빠졌습니다: "+path.name, backups=copy)
    encrypt(field, path, b"")
    (copy/(new_id("nod")+"-state.tar.age")).write_bytes(raw)
    refused(field, "다른 파일이 있습니다", backups=copy)


def test_archive_of_another_node_or_before_renewal(field, copy):
    first, second = (copy/(node+"-config.tar.age") for node in field.nodes[:2])
    shutil.copy2(first, second)
    refused(field, "현재 인증서를 담고 있지 않습니다", backups=copy)


def test_unusable_node_archives(field, copy, tmp_path):
    config, state = (copy/(field.nodes[0]+role) for role in ("-config.tar.age", "-state.tar.age"))
    original = config.read_bytes()
    shutil.copy2(state, config)
    refused(field, "node-cert.pem이 없습니다", backups=copy)
    config.write_bytes(original)
    kept = state.read_bytes()
    state.write_bytes(original)
    refused(field, "노드 상태가 없습니다", backups=copy)
    encrypt(field, state, b"not a tar "*400)
    refused(field, "온전한 tar가 아닙니다", backups=copy)
    other = tmp_path/"other-key"
    subprocess.run(["age-keygen", "-o", other], check=True, stderr=subprocess.DEVNULL)
    stranger = subprocess.check_output(["age-keygen", "-y", other], text=True).strip()
    encrypt(field, state, b"x"*2000, recipient=stranger)
    refused(field, "암호를 복구 키로 풀 수 없습니다", backups=copy)
    state.write_bytes(kept[:-1]+bytes([kept[-1] ^ 1]))  # 마지막 조각만 상한 파일
    refused(field, "암호를 복구 키로 풀 수 없습니다", backups=copy)


def test_state_archives_of_two_nodes_swapped(field, copy):
    first, second = (copy/(node+"-state.tar.age") for node in field.nodes[:2])
    kept = first.read_bytes()
    first.write_bytes(second.read_bytes())
    second.write_bytes(kept)
    refused(field, first.name+"이 이 노드의 상태가 아닙니다", backups=copy)


@pytest.mark.parametrize("change,match", [
    (dict(tenantId=str(uuid4())), "이 노드의 상태가 아닙니다"),
    (dict(recoveryEpoch=str(uuid4())), "이 노드의 상태가 아닙니다"),
    (dict(version=7), "마지막 갱신의 마감과 다릅니다"),
    (None, "이 노드의 상태가 아닙니다"),
])
def test_state_of_another_scope_or_before_the_last_close(field, copy, change, match):
    node = field.nodes[0]
    raw = b"{}" if change is None else canonical(json.loads(field.site.policies[node]) | change)
    encrypt(field, copy/(node+"-state.tar.age"), archive({"journal/a.json": b"{}", "peer-policy.json": raw}))
    refused(field, match, backups=copy)


def archive(files):
    with io.BytesIO() as out:
        with tarfile.open(fileobj=out, mode="w") as tar:
            for name, data in files.items():
                entry = tarfile.TarInfo(name)
                entry.size = len(data)
                tar.addfile(entry, io.BytesIO(data))
        return out.getvalue()


def test_truncated_node_archives(field, copy, tmp_path):
    """tar가 도중에 죽어도 age는 받은 만큼을 온전한 암호 파일로 만든다."""
    node = field.nodes[0]
    path = copy/(node+"-state.tar.age")
    policy = field.site.policies[node]
    blocks = 512+512*-(-len(policy)//512)
    files = {"peer-policy.json": policy, "journal/a.json": b"{}", "journal/zeros": bytes(2048), "journal/b.json": b"{}"}
    whole = archive(files)
    encrypt(field, path, whole)
    field.write(tmp_path/"whole", backups=copy)  # 자르지 않은 것은 받는다.
    third = blocks+1024+512+2048
    # 두 번째 파일 뒤, 0으로 끝나는 세 번째 파일 뒤, 다음 머리글 중간, 마지막 파일 뒤, 끝 표시 중간
    for cut in (blocks+1024, third, third+200, third+1024, third+1024+512, third+1024+700):
        encrypt(field, path, whole[:cut])
        refused(field, "온전한 tar가 아닙니다", backups=copy)


def test_live_channel_must_come_from_the_last_batch(field):
    members = [dict(nodeId=node, certificate=field.site.versions[node][1], channelVersion=2) for node in field.nodes]
    assert tool.policies(field.site.bundles, members) == {
        node: digest(field.site.policies[node]) for node in field.nodes}
    for change in (dict(channelVersion=3), dict(certificate="e"*64), dict(nodeId=new_id("nod"))):
        with pytest.raises(ValueError, match="마지막 묶음과 다릅니다"):
            tool.policies(field.site.bundles, [members[0] | change])


def test_encrypted_database_is_not_the_restored_one(field, copy):
    encrypt(field, copy/"control-db.dump.age", b"another dump")
    refused(field, "복원으로 확인한 백업과 다릅니다", backups=copy)


def test_files_older_than_the_withdrawal_and_open_files(field, copy):
    path = copy/"control-db.dump.age"
    old = (datetime.now(timezone.utc)-timedelta(days=1)).timestamp()
    os.utime(path, (old, old))
    refused(field, "퇴역보다 먼저 만들어졌습니다", backups=copy)
    os.utime(path)
    path.chmod(0o644)
    refused(field, "unsafe retained backup", backups=copy)
    path.chmod(0o600)
    copy.chmod(0o755)
    refused(field, "private backup directory", backups=copy)


@pytest.mark.parametrize("part,change,match", [
    ("manifest", lambda m: m.update(sourceOid=m["sourceOid"]+1), "another database"),
    ("manifest", lambda m: m["operational"].update(systemIdentifier="1"), "another database"),
    ("manifest", lambda m: m.update(revision="0089_project_authority"), "did not verify"),
    ("manifest", lambda m: m["inventory"].update(tables=[
        [s, n, c-(n == "membership_withdrawals")] for s, n, c in m["inventory"]["tables"]]), "predates the withdrawal"),
    ("manifest", lambda m: m["inventory"].update(tables=[
        [s, n, c-(n == "closed_node_steps")] for s, n, c in m["inventory"]["tables"]]), "새로 백업하세요"),
    ("result", lambda r: r.update(contentMatched=False), "did not verify"),
    ("result", lambda r: r.update(removed=False), "did not verify"),
    ("result", lambda r: r.update(manifestSha256="7"*64), "did not verify"),
    ("result", lambda r: r.update(restoredAt="2020-01-01T00:00:00+00:00"), "restore time"),
    ("result", lambda r: r.update(restoredAt="2999-01-01T00:00:00+00:00"), "restore time"),
    ("result", lambda r: r.pop("restoredAt"), "형식이 다릅니다"),
])
def test_wrong_restore_result(field, tmp_path, part, change, match):
    """목록을 바꾼 경우에는 결과도 그 목록을 가리키게 맞춰, 해시가 아니라 내용으로 거절하는지 본다."""
    manifest = json.loads((field.snapshot/"manifest.json").read_bytes())
    result = json.loads(field.result.read_bytes())
    if part == "manifest":
        change(manifest)
    raw = canonical(manifest)
    result["manifestSha256"] = digest(raw)
    if part == "result":
        change(result)
    (tmp_path/"manifest").write_bytes(raw)
    (tmp_path/"result").write_bytes(canonical(result))
    refused(field, match, manifest=tmp_path/"manifest", restore_result=tmp_path/"result")


def test_unverified_manifest(field, tmp_path):
    (tmp_path/"manifest").write_bytes((field.snapshot/"manifest.json").read_bytes()+b"\n")
    refused(field, "did not verify", manifest=tmp_path/"manifest")


def test_live_database_differs_from_the_withdrawal(field):
    tenant, node = field.site.tenant, field.nodes[0]
    operation = field.site.operation
    cases = (
        ("배정이 닫혀 있지 않습니다", ("UPDATE inv.tenant_controls SET kill_switch={} WHERE tenant_id=%s", tenant), ("false", "true")),
        ("열린 통로와 퇴역 기록", ("UPDATE inv.node_channels SET enabled={} WHERE node_id=%s", node), ("false", "true")),
        ("열린 통로와 퇴역 기록", ("UPDATE inv.node_channels SET enabled={} WHERE node_id=%s", field.site.stored["removedNodeId"]), ("true", "false")),
        ("완료된 마감이 없습니다", ("UPDATE inv.node_channels SET version=version{}1 WHERE node_id=%s", node), ("+", "-")),
        ("완료된 마감이 없습니다", ("UPDATE sv_transition.operations SET phase='{}' WHERE operation=%s", operation), ("switched", "complete")),
    )
    for match, (statement, value), (broken, repaired) in cases:
        replica(field.dsn, (statement.format(broken), (value,)))
        try:
            refused(field, match)
        finally:
            replica(field.dsn, (statement.format(repaired), (value,)))


def test_close_recorded_after_the_backup(field):
    late = str(uuid4())
    replica(field.dsn, ("INSERT INTO sv_transition.closed_node_steps VALUES(%s,%s,%s,9,%s)",
                        (late, field.nodes[0], "b"*64, "c"*64)))
    try:
        refused(field, "새로 백업하세요")
    finally:
        replica(field.dsn, ("DELETE FROM sv_transition.closed_node_steps WHERE operation=%s", (late,)))


def test_registered_replacement_is_not_supported(field):
    grant = str(uuid4())
    replica(field.dsn, ("""INSERT INTO sv_transition.replacement_enrollments
        SELECT authorization_id,%s,%s,%s,%s,'{}','{}',0,'{}','{}',now() FROM sv_transition.membership_withdrawals
        WHERE tenant=%s""", (grant, "d"*64, new_id("nod"), "e"*64, field.site.tenant)))
    try:
        refused(field, "교체 등록이 있는 구성")
    finally:
        replica(field.dsn, ("DELETE FROM sv_transition.replacement_enrollments WHERE grant_id=%s", (grant,)))


def test_two_survivors(field):
    with psycopg.connect(field.dsn) as db, pytest.raises(ValueError, match="세 대보다 적어"):
        tool.survivors(db, field.site.tenant, field.site.epoch, dict(remaining=field.site.stored["remaining"][:2]))


def test_existing_output_is_kept(field, tmp_path):
    output = tmp_path/"records"
    output.mkdir()
    with pytest.raises(ValueError, match="이미 있습니다"):
        field.write(output)
    assert not list(output.iterdir())


def test_failed_write_leaves_nothing(field, tmp_path, monkeypatch):
    monkeypatch.setattr(tool.os, "rename", lambda *a: (_ for _ in ()).throw(OSError("disk")))
    with pytest.raises(OSError):
        field.write(tmp_path/"records")
    assert not list(tmp_path.iterdir())


@pytest.fixture(scope="module")
def package(tmp_path_factory):
    """현장에서 record-restore를 실행하는 조립된 패키지"""
    folder = tmp_path_factory.mktemp("package")
    subprocess.run([sys.executable, REPO/"tools/package_normal_renewal.py", "--repository", REPO,
                    "--output", folder/"package.tar"], check=True, env=os.environ | {"GIT_CONFIG_COUNT": "1",
                   "GIT_CONFIG_KEY_0": "safe.directory", "GIT_CONFIG_VALUE_0": "*"})
    subprocess.run(["tar", "--no-same-owner", "-C", folder, "-xf", folder/"package.tar"], check=True)
    shutil.copy(HERE/"write_restore_records.py", folder)
    return folder


def cli(package, field, output, **changes):
    paths = [package/"deploy/lan", package/"tools", REPO, REPO/"src", REPO/"services/control-plane/src"]
    values = {"state": field.site.root, "commits": field.site.commits, "backups": field.backups,
              "recovery-identity": field.key, "manifest": field.snapshot/"manifest.json",
              "restore-result": field.result, "output": output} | changes
    return subprocess.run([sys.executable, "-B", package/"write_restore_records.py",
                           *(str(item) for name, value in values.items() for item in ("--"+name, value))],
                          capture_output=True, text=True, env={"PATH": os.environ["PATH"], "PYTHONUTF8": "1",
                          "PYTHONPATH": ":".join(map(str, paths))})


def test_command_line_uses_the_reviewed_package(field, package, tmp_path):
    """명령 줄이 조립된 패키지의 실제 lan_pilot으로 상태를 읽는 데까지 간다."""
    state = tmp_path/"state"
    state.mkdir()
    (state/"private-state.json").write_text(json.dumps(dict(
        adminDSN=field.dsn, tenantId=field.site.tenant, epoch=field.site.epoch,
        nodes=[dict(nodeId=node, nodeIP=f"10.0.0.{i}", nodePort=9000) for i, node in enumerate(field.nodes, 1)])))
    done = cli(package, field, tmp_path/"records", state=state)
    assert (done.returncode, done.stdout) == (1, "")
    assert done.stderr.strip() == "만들지 않았습니다: a committed batch is required."
    secret = done.stderr+done.stdout
    assert "fixture@" not in secret and "AGE-SECRET" not in secret
    changed = tmp_path/"package"
    shutil.copytree(package, changed)
    for name, reason in (("tools/lan_pilot.py", "lan_pilot.py가 후보가 요구하는 것과 다릅니다"),
                         ("deploy/lan/node_fixed_backup.py", "node_fixed_backup.py가 검토한 후보와 다릅니다")):
        with (changed/name).open("a") as stream:
            stream.write("\n")
        done = cli(changed, field, tmp_path/"records", state=state)
        assert done.returncode == 1 and reason in done.stderr and not (tmp_path/"records").exists()


def sign_and_record(field, records):
    argv = ["record-restore", "--state", field.site.root, "--commits", field.site.commits, "--backups", field.backups,
            "--recovery-identity", field.key, "--manifest", field.snapshot/"manifest.json", "--restore-result", field.result]
    for name in ("backup", "restore"):
        folder = TRUST/("withdrawal-"+name)
        key = field.base/(name+"-signer.pem")
        if not key.exists():
            folder.mkdir(parents=True)
            private = Ed25519PrivateKey.generate()
            key.write_bytes(private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                  serialization.NoEncryption()))
            (folder/"operator.pub").write_bytes(private.public_key().public_bytes(*fixture.PEM))
            (folder/"operator.spki-sha256").write_text(digest(private.public_key().public_bytes(*fixture.SPKI)))
        documented("sign", SIGNING_KEY=key, RECORD=records/name)
        assert (records/(name+".sig")).stat().st_size == 64
        argv += ["--"+name, records/(name+".json"), "--"+name+"-signature", records/(name+".sig")]
    return command.run(field.site.pilot(), command.parser().parse_args(list(map(str, argv))))


def test_zz_record_restore_accepts_the_documents_and_assignment_reopens(field, tmp_path):
    """맨 뒤에서 돈다. 만든 문서를 서명만 해서 후보의 실제 record-restore와 clear에 넣는다."""
    output, before = tmp_path/"records", field.releases()
    shown = field.write(output)
    assert before == field.releases() == 0  # 도구는 DB에 아무것도 남기지 않는다.
    assert {item.name for item in output.iterdir()} == {"backup.json", "restore.json", "backup.to-sign", "restore.to-sign"}
    assert output.stat().st_mode & 0o777 == 0o700
    assert all(item.stat().st_mode & 0o777 == 0o600 for item in output.iterdir())
    assert shown["sha256"] == {item.name: digest(item.read_bytes()) for item in output.iterdir()}
    everything = json.dumps(shown)+"".join(item.read_bytes().decode("latin-1") for item in output.iterdir())
    for secret in (field.dsn, "fixture@", field.key.read_text().splitlines()[-1], "PLAINTEXT-FIXTURE-KEY"):
        assert secret not in everything
    tenant = field.site.tenant
    stored = sign_and_record(field, output)
    assert (stored["receiptSha256"], stored["gateVersion"], stored["expires"]) == (
        shown["receiptSha256"], shown["gateVersion"], shown["expires"]) and field.releases() == 1
    with psycopg.connect(field.dsn, autocommit=True) as db:
        assert db.execute("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s", (tenant,)).fetchone() == (True,)
        for index, part in enumerate(("requester", "one", "two")):
            db.execute("INSERT INTO inv.operator_grants(tenant_id,subject_id,person_id,can_contain,can_resume,can_approve) "
                       "VALUES(%s,%s,%s,%s,%s,%s)", (tenant, "fixture-gate-"+part, uuid4(), index == 0, index == 0, index > 0))
        for node in field.nodes:
            db.execute("UPDATE inv.nodes SET status='online',clock_skew_seconds=0,heartbeat_at=clock_timestamp() WHERE node_id=%s", (node,))
            db.execute("INSERT INTO inv.node_resource_snapshots SELECT tenant_id,node_id,recovery_epoch,version,"
                       "clock_timestamp(),'{}' FROM inv.node_channels WHERE node_id=%s", (node,))
    change_gate(field.dsn, tenant, field.site.epoch, "clear")
    with psycopg.connect(field.dsn) as db:
        assert db.execute("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s", (tenant,)).fetchone() == (False,)
        assert db.execute("SELECT count(*) FROM sv_transition.withdrawal_releases WHERE used_by IS NOT NULL").fetchone() == (1,)
    with pytest.raises(ValueError, match="배정이 닫혀 있지 않습니다"):
        field.write(tmp_path/"again")
