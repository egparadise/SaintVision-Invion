#!/usr/bin/env python3
"""영구 퇴역 뒤 배정 재개에 필요한 백업 문서와 복원 문서의 서명할 원문을 만든다.

    python write_restore_records.py --state <폴더> --commits <폴더> --backups <폴더> \\
        --recovery-identity <파일> --manifest <파일> --restore-result <파일> --output <새 폴더>

문서의 값은 모두 DB의 서명된 퇴역 기록과 독립 복원 도구의 결과, 암호화된 백업 파일에서 읽는다.
사람이 넣는 값은 경로뿐이다. 하나라도 맞지 않으면 아무 파일도 만들지 않는다.
서명하지 않고, 서명 키를 읽지 않으며, DB에 아무것도 남기지 않는다.
"""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile

#: 검토한 후보의 검증 코드만 부른다. 후보에서 하나라도 바뀌면 이 도구를 다시 검토한다.
CANDIDATE = {
    "node_withdrawal_command": "7c37f9be7a61f611ce51a2aee605a90d704be5bad68b22b4bbb782b09ea2caca",
    "node_withdrawal_release": "ad6a1d8d07df80c0a19a7cf75032b8820cfb8914a00220e3126f1ff783eccab1",
    "node_departure_receipt": "578499f3998da2e8b17706d70ab52c696037274ee35bb50670ff76a6dc253c5f",
    "node_fixed_backup": "4e5419d730f31586a77907b76bf209e8a54aee7641c475317ca5516657741876",
    "node_finalization_release": "b087820a8d817615f9c6a497a2ead0f2e4aa7c670e1113cc2f26ebe3f2c837d5",
    "node_transition_approval": "c4f1f169b4402acebd5d222205abd0ff05fdcaf216fadc25af1fc48e3d425c59",
}
VALID_FOR = timedelta(hours=4)        # 두 사람 서명, record-restore, 배정 재개 승인을 이 안에 끝낸다.
MANIFEST_LIMIT = 16 * 1024 * 1024     # record-restore와 같은 한도
#: 늘기만 하는 표. 백업과 지금의 행 수가 같아야 마지막 퇴역과 마지막 마감이 백업에 들어 있다.
APPEND_ONLY = ("membership_withdrawals", "closed_node_steps")


def reviewed_candidate():
    """실행하기 전에 파일을 대조한다. find_spec은 이 모듈들의 코드를 실행하지 않는다."""
    for name, pin in CANDIDATE.items():
        spec = importlib.util.find_spec(name)
        if spec is None or not spec.origin:
            raise SystemExit("만들지 않았습니다: 후보의 tools 폴더가 PYTHONPATH에 없습니다.")
        if hashlib.sha256(Path(spec.origin).read_bytes()).hexdigest() != pin:
            raise SystemExit(f"만들지 않았습니다: {name}.py가 검토한 후보와 다릅니다.")


class Plaintext:
    """푼 내용의 길이와 마지막 1024바이트를 센다."""

    def __init__(self, stream):
        self.stream, self.size, self.tail = stream, 0, b""

    def read(self, size):
        data = self.stream.read(size)
        self.size += len(data)
        self.tail = (self.tail+data)[-1024:]
        return data


def read_archive(identity, stream, wanted):
    """암호를 풀어 이름만 훑는다. 푼 내용은 디스크에 쓰지 않는다. 고른 파일 하나만 메모리로 읽는다."""
    from node_transition_approval import require, secure
    names, found, end = set(), None, 0
    with subprocess.Popen(["/usr/bin/age", "--decrypt", "--identity", str(secure(identity))], stdin=stream,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent"}) as process:
        plain = Plaintext(process.stdout)
        try:
            with tarfile.open(fileobj=plain, mode="r|") as archive:
                for entry in archive:
                    name = entry.name.removeprefix("./")
                    names.add(name)
                    if name == wanted and entry.isfile() and entry.size <= 65536:
                        found = archive.extractfile(entry).read()
                end = archive.offset
        except tarfile.TarError:
            names = None
        while plain.read(1024 * 1024):  # 끝까지 읽어야 age가 마지막 조각까지 인증한다.
            pass
    require(process.returncode == 0, "노드 백업의 암호를 복구 키로 풀 수 없습니다")
    # 파일 경계에서 잘린 tar를 tarfile은 정상으로 본다. 마지막 파일 뒤에 끝 표시(0으로 찬 1024바이트)가 있어야 한다.
    require(names and plain.size % 512 == 0 and plain.size >= end+1024 and plain.tail == bytes(1024),
            "노드 백업이 온전한 tar가 아닙니다")
    return names, found


def policies(bundles, members):
    """현재 통로를 만든 묶음에서 노드마다 마감 뒤에 남는 peer-policy.json의 sha256을 읽는다."""
    from node_transition_approval import require
    found = {}
    for row in members:
        proposal = bundles[row["nodeId"]][1] if row["nodeId"] in bundles else {}
        require((proposal.get("nextNodeCertificateSHA256"), proposal.get("targetChannelVersion"))
                == (row["certificate"], row["channelVersion"]), f"{row['nodeId']}의 현재 통로가 마지막 묶음과 다릅니다")
        found[row["nodeId"]] = proposal["finalPeerPolicySHA256"]
    return found


def check_node_archive(identity, name, stream, certificates, final, tenant, epoch):
    """설정 백업은 그 노드의 현재 인증서를, 상태 백업은 그 노드의 마감 뒤 정책과 기록 폴더를 담고 있어야 한다."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from node_transition_approval import digest, require, unique
    node, _, role = name.removesuffix(".tar.age").rpartition("-")
    names, found = read_archive(identity, stream, "node-cert.pem" if role == "config" else "peer-policy.json")
    if role == "config":
        require(found is not None, f"{name}에 node-cert.pem이 없습니다")
        try:
            pin = x509.load_pem_x509_certificate(found).fingerprint(hashes.SHA256()).hex()
        except ValueError:
            pin = None
        require(pin == certificates[node], f"{name}이 이 노드의 현재 인증서를 담고 있지 않습니다")
    else:
        require(found is not None and any(item.startswith("journal/") for item in names),
                f"{name}에 노드 상태가 없습니다")
        try:
            policy = json.loads(found, object_pairs_hook=unique)
        except ValueError:
            policy = None
        require(isinstance(policy, dict) and (policy.get("nodeId"), policy.get("tenantId"), policy.get("recoveryEpoch"))
                == (node, str(tenant), str(epoch)), f"{name}이 이 노드의 상태가 아닙니다")
        require(digest(found) == final[node], f"{name}의 peer-policy.json이 마지막 갱신의 마감과 다릅니다")


def survivors(conn, tenant, epoch, latest):
    """마지막 퇴역 영수증의 남은 노드마다 현재 통로와 그 통로의 완료된 마감을 DB에서 읽는다."""
    from node_transition_approval import require
    require(conn.execute("""SELECT 1 FROM sv_transition.membership_withdrawals w
        JOIN sv_transition.replacement_enrollments e ON e.withdrawal_id=w.authorization_id
        WHERE w.tenant=%s AND w.epoch=%s""", (tenant, epoch)).fetchone() is None,
        "교체 등록이 있는 구성은 이 판에서 지원하지 않습니다")
    nodes = sorted(row["nodeId"] for row in latest["remaining"])
    require(len(nodes) >= 3, "남은 노드가 세 대보다 적어 배정을 다시 열 수 없습니다")
    enabled = conn.execute("SELECT node_id FROM inv.node_channels WHERE tenant_id=%s AND enabled", (tenant,)).fetchall()
    require(sorted(row[0] for row in enabled) == nodes, "열린 통로와 퇴역 기록의 남은 노드가 다릅니다")
    members = []
    for node in nodes:
        # 같은 통로의 마감이 여러 작업에 있으면 record-restore는 어느 것이나 받는다. 늘 같은 것을 고른다.
        row = conn.execute("""SELECT c.version,c.certificate_sha256,s.operation::text,s.evidence_digest
            FROM inv.node_channels c JOIN sv_transition.closed_node_steps s ON s.node_id=c.node_id
              AND s.channel_version=c.version AND s.certificate_sha256=c.certificate_sha256
            JOIN sv_transition.operations o USING(operation)
            WHERE c.tenant_id=%s AND c.node_id=%s AND c.recovery_epoch=%s AND c.enabled
              AND o.scope=%s AND o.phase='complete' ORDER BY s.operation LIMIT 1""",
            (tenant, node, epoch, f"{tenant}/{epoch}")).fetchone()
        require(row is not None, f"{node}의 현재 통로에 완료된 마감이 없습니다")
        members.append(dict(zip(("nodeId", "channelVersion", "certificate", "operation", "closeEvidence"),
                                (node, *row), strict=True)))
    return members


def inventory(directory, names, confirmed):
    """폴더에는 필요한 파일만 있어야 한다. 값은 암호화된 파일의 sha256이다."""
    from node_transition_approval import require, secure
    folder = secure(directory)
    present = {item.name for item in folder.iterdir()}
    require(not names - present, "백업이 빠졌습니다: " + ", ".join(sorted(names - present)))
    require(not present - names, "백업 폴더에 다른 파일이 있습니다: " + ", ".join(sorted(present - names)))
    found = {}
    for name in sorted(names):
        info = secure(folder/name).lstat()
        require(stat.S_ISREG(info.st_mode), f"{name}이 일반 파일이 아닙니다")
        require(datetime.fromtimestamp(info.st_mtime, timezone.utc) > confirmed, f"{name}이 퇴역보다 먼저 만들어졌습니다")
        with (folder/name).open("rb") as stream:
            found[name] = hashlib.file_digest(stream, "sha256").hexdigest()
    return found


def build(conn, state, fleet, args):
    """record-restore가 확인하는 것을 같은 함수로 먼저 확인하고 두 문서를 돌려준다."""
    from node_departure_receipt import canonical, digest, read_chain
    from node_fixed_backup import retained_backups, verify_private_backup
    from node_transition_approval import require, unique
    from node_withdrawal_command import read
    import node_withdrawal_release as release
    tenant, epoch, origin = state["tenantId"], state["epoch"], fleet.origin
    chain = read_chain(conn, tenant=tenant, epoch=epoch, original_commit_sha256=origin)
    require(chain, "확정된 영구 퇴역이 없습니다")
    latest = chain[-1]
    gate = conn.execute("SELECT version FROM inv.tenant_controls WHERE tenant_id=%s AND kill_switch",
                        (tenant,)).fetchone()
    require(gate is not None, "배정이 닫혀 있지 않습니다")
    members = survivors(conn, tenant, epoch, latest)
    release.check_live_members(conn, members, tenant=tenant, epoch=epoch)
    final = policies(fleet.bundles, members)

    manifest_raw, result_raw = read(args.manifest, MANIFEST_LIMIT), read(args.restore_result)
    manifest = json.loads(manifest_raw, object_pairs_hook=unique)
    result = json.loads(result_raw, object_pairs_hook=unique)
    require(isinstance(manifest, dict) and isinstance(result, dict) and isinstance(result.get("restoredAt"), str),
            "복원 결과나 백업 목록의 형식이 다릅니다")
    now, confirmed = conn.execute("""SELECT clock_timestamp(),confirmed_at FROM sv_transition.membership_withdrawals
        WHERE tenant=%s AND receipt->>'receiptSha256'=%s""", (tenant, latest["receiptSha256"])).fetchone()
    restored = dict(purpose=release.TOOL_RESTORE, receiptSha256=latest["receiptSha256"],
                    manifestSha256=digest(manifest_raw), resultSha256=digest(result_raw),
                    restoredAt=result["restoredAt"])
    archive = release.check_tool_result(conn, restored, manifest_raw, result_raw, tenant=tenant,
                                        withdrawal=latest, now=now)
    saved = {name: count for schema, name, count in manifest["inventory"]["tables"] if schema == "sv_transition"}
    for table in APPEND_ONLY:  # 표 이름은 위의 고정 목록뿐이다.
        rows, = conn.execute("SELECT count(*) FROM sv_transition."+table).fetchone()
        require(saved.get(table) == rows, "백업한 뒤에 퇴역이나 마감 기록이 늘었습니다. 새로 백업하세요")

    names = {release.DATABASE} | {f"{row['nodeId']}-{role}.tar.age" for row in members for role in ("config", "state")}
    backups = inventory(args.backups, names, confirmed)
    certificates = {row["nodeId"]: row["certificate"] for row in members}
    database, found = release.plaintext_digest(args.recovery_identity)

    def authenticate(name, stream):
        if name == release.DATABASE:
            return database(name, stream)
        return check_node_archive(args.recovery_identity, name, stream, certificates, final, tenant, epoch)
    with retained_backups(args.backups, backups) as unchanged:
        for name, expected in sorted(backups.items()):
            verify_private_backup(args.backups, name, expected, authenticate=authenticate)
        unchanged(contents=True)
    require(found == {release.DATABASE: archive}, "암호화한 DB 백업이 복원으로 확인한 백업과 다릅니다")

    expires = (conn.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(timezone.utc)+VALID_FOR).isoformat()
    backup_raw = canonical(dict(
        purpose=release.BACKUP, expires=expires, tenant=str(tenant), epoch=str(epoch),
        receiptSha256=latest["receiptSha256"], originalCommitSha256=origin, gateVersion=gate[0],
        members=members, backups=backups))
    restore_raw = canonical(restored | dict(expires=expires, backupSha256=digest(backup_raw), restored=backups))
    require(max(len(backup_raw), len(restore_raw)) <= 32768, "문서가 record-restore의 한도보다 큽니다")
    return backup_raw, restore_raw


def publish(output, documents):
    """네 파일을 모두 쓴 폴더만 제 이름을 얻는다. 있는 폴더는 덮어쓰지 않는다."""
    from node_transition_approval import require
    work = Path(tempfile.mkdtemp(prefix=".records-", dir=output.parent))  # 0700
    try:
        for name, raw in documents.items():
            with os.fdopen(os.open(work/name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
        require(not os.path.lexists(output), "출력 폴더가 이미 있습니다")
        os.rename(work, output)
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise


def run(pilot, args):
    import psycopg
    from node_departure_receipt import digest
    from node_transition_approval import require, secure
    from node_withdrawal_command import checkpoint
    root = secure(args.state)
    require(args.output.is_absolute() and ".." not in args.output.parts, "출력 폴더는 절대 경로로 넣습니다")
    secure(args.output.parent)
    require(not os.path.lexists(args.output), "출력 폴더가 이미 있습니다")
    # record-restore와 같은 잠금과 거래 설정을 쓴다. 이 거래는 언제나 되돌린다.
    with pilot.exclusive_file(root/"leaf-rotation.lock"):
        state = pilot.load(root)
        with psycopg.connect(state["adminDSN"]) as conn:
            conn.execute("SET LOCAL lock_timeout='5s'")
            conn.execute("SET LOCAL TimeZone='UTC'")
            conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (state["tenantId"],))
            fleet = checkpoint(conn, pilot, root, state, args.commits)
            backup_raw, restore_raw = build(conn, state, fleet, args)
            conn.rollback()
    documents = {}
    for name, raw in (("backup", backup_raw), ("restore", restore_raw)):
        documents[name+".json"] = raw
        # 서명자가 서명할 정확한 바이트. record-restore는 목적과 0 한 바이트 뒤에 문서를 붙여 검증한다.
        documents[name+".to-sign"] = json.loads(raw)["purpose"].encode("ascii")+b"\0"+raw
    publish(args.output, documents)
    body = json.loads(backup_raw)
    return dict(output=str(args.output), sha256={name: digest(raw) for name, raw in documents.items()},
                expires=body["expires"], gateVersion=body["gateVersion"], receiptSha256=body["receiptSha256"],
                restoredAt=json.loads(restore_raw)["restoredAt"], members=[row["nodeId"] for row in body["members"]])


def parser():
    root = argparse.ArgumentParser(description=__doc__, allow_abbrev=False,
                                   formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("state", "commits", "backups", "recovery-identity", "manifest", "restore-result", "output"):
        root.add_argument("--"+name, type=Path, required=True)
    return root


def main():
    args = parser().parse_args()
    reviewed_candidate()
    import node_withdrawal_command as command
    from node_transition_approval import digest, require, secure
    try:
        for name in CANDIDATE:
            secure(Path(sys.modules[name].__file__).resolve() if name in sys.modules
                   else Path(importlib.util.find_spec(name).origin).resolve())
        program = secure(Path(command.__file__).resolve().with_name("lan_pilot.py"))
        require(digest(program.read_bytes()) == command.PILOT, "설치된 lan_pilot.py가 후보가 요구하는 것과 다릅니다")
        import lan_pilot as pilot
        print(json.dumps(run(pilot, args), sort_keys=True))
    except Exception as error:
        # 후보와 같은 규칙으로 우리 검사의 고정된 문장만 보인다. 다른 오류는 종류만 적는다.
        raise SystemExit("만들지 않았습니다"+command.reason(error)) from None


if __name__ == "__main__":
    main()
