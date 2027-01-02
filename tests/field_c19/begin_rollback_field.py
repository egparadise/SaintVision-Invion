"""begin 직전 백업으로 PC3 운영 DB를 되돌린다. NB-137a, NB-137b, NB-137c에서만 부른다.

승인된 복원 도구(tools/pc3_restore.py)의 함수를 그대로 쓴다. 현재 폴더는 그 도구의 체크아웃이다.
check   같은 서버의 임시 DB에 복원하고 대조한 뒤 지운다. 운영 DB는 바꾸지 않는다.
restore 같은 일을 하고 이름을 바꿔 교체한다. 지금의 DB는 지우지 않고 보관한다.
swapback 교체 기록의 두 OID와 이름을 대조하고 두 DB를 모두 보존한다.
discard 끊긴 점검이나 교체 전에 끊긴 되돌리기가 남긴 임시 DB만 지우고 그 기록을 치운다. 운영 DB는 바꾸지 않는다.
DB 안의 값과 접속 정보는 출력하지 않는다.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import sys
import tempfile

sys.path.insert(0, os.path.abspath("tools"))
import psycopg
from psycopg import sql

import node_restore_rebind as rebind
import pc3_restore as tool
from pc3_restore import require

REVISION = "0091_single_operator_approval"
STAGE = "pc3_verify"  # 승인된 도구의 함수가 쓰는 이름


def connect(name):
    return psycopg.connect("", dbname=name, autocommit=True, connect_timeout=5)


def one(conn, query, args=()):
    rows = conn.execute(query, args).fetchall()
    require(len(rows) == 1, "one row expected")
    return rows[0]


def idle(conn, name):
    """다른 접속이나 끝나지 않은 거래가 있으면 끊지 않고 멈춘다."""
    conn.execute("SELECT pg_stat_clear_snapshot()")
    require(one(conn, """SELECT (SELECT count(*) FROM pg_stat_activity WHERE datname=%s AND pid<>pg_backend_pid()
        AND backend_type='client backend') + (SELECT count(*) FROM pg_prepared_xacts WHERE database=%s)""",
                (name, name)) == (0,), "other sessions")


def approval_state(conn, args):
    """승인 2(본 발급 계획)는 사용됐고 승인 3(창설 원문)은 승인만 된, begin 바로 전의 자료인지 본다.

    S8 백업은 두 문서가 모두 없고, begin 뒤의 백업은 승인 3이 사용돼 있어 여기서 걸린다.
    """
    rows = conn.execute("""SELECT d.purpose,r.request_id IS NOT NULL,
            coalesce((SELECT s.decision='approve' FROM inv.single_decisions s
              WHERE s.tenant_id=r.tenant_id AND s.request_id=r.request_id),false),
            EXISTS(SELECT 1 FROM inv.single_uses u WHERE u.tenant_id=d.tenant_id AND u.kind='document'
              AND u.ref=d.purpose||'/'||d.operation::text)
        FROM inv.single_documents d LEFT JOIN inv.single_requests r ON r.tenant_id=d.tenant_id
          AND r.kind='document' AND r.ref=d.purpose||'/'||d.operation::text
        WHERE d.operation=%s::uuid ORDER BY 1""", (args.operation,)).fetchall()
    require(rows == [("founding-begin", True, True, False), ("leaf-issuance", True, True, True)],
            "approval state is not the one just before begin")
    require(one(conn, "SELECT count(*) FROM sv_transition.fleet_foundings WHERE operation=%s::uuid",
                (args.operation,)) == (0,), "begin already in this data")


def source_state(name, manifest, args):
    """지금의 운영 DB가 이 백업의 원본이고 enroll 전인지 본다. 읽기만 한다."""
    with connect(name) as conn:
        conn.execute("SET default_transaction_read_only=on")
        require(one(conn, """SELECT current_user='postgres' AND session_user=current_user AND rolsuper
            AND NOT pg_is_in_recovery() FROM pg_roles WHERE rolname=current_user""") == (True,), "database admin")
        oid, system = one(conn, """SELECT d.oid,s.system_identifier::text FROM pg_database d,pg_control_system() s
            WHERE datname=current_database()""")
        require((oid, system) == (manifest["sourceOid"], manifest["operational"]["systemIdentifier"]),
                "not the source of this backup")
        require(one(conn, "SELECT version_num FROM public.alembic_version") == (REVISION,), "source revision")
        require(one(conn, "SELECT epoch::text FROM inv.control_epoch WHERE singleton") == (args.epoch,), "epoch")
        require(one(conn, "SELECT ledger_operator FROM sv_transition.installation_authority WHERE singleton")
                == (args.ledger_owner,), "operator")
        phases = [row[0] for row in conn.execute("""SELECT DISTINCT o.phase FROM sv_transition.fleet_foundings f
            JOIN sv_transition.operations o USING(operation,scope) ORDER BY 1""")]
        require(set(phases) <= {"prepared", "superseded"}, "enroll already committed; forward only")
        if args.action == "check":
            require("prepared" not in phases, "begin already committed")
            approval_state(conn, args)
        else:
            # begin이 커밋되지 않았으면 되돌릴 것이 없다. 다른 작업의 기록이면 백업과 짝이 맞지 않는다.
            live = conn.execute("""SELECT f.operation::text FROM sv_transition.fleet_foundings f
                JOIN sv_transition.operations o USING(operation,scope) WHERE o.phase='prepared'""").fetchall()
            require(live == [(args.operation,)], "this begin is not committed")
        return phases


def apply_settings(conn, operational):
    """DB에 묶인 설정과 접속 한도를 백업 때의 값으로 맞춘다. 이름을 바꿔도 따라간다."""
    for role, key, value in operational["settings"]:
        target = sql.SQL("DATABASE {}").format(sql.Identifier(STAGE)) if role is None else \
            sql.SQL("ROLE {} IN DATABASE {}").format(sql.Identifier(role), sql.Identifier(STAGE))
        with conn.transaction():
            conn.execute("SELECT set_config(%s,%s,true)", (key, value))
            conn.execute(sql.SQL("ALTER {} SET {} FROM CURRENT").format(target, sql.Identifier(key)))
    with connect(STAGE) as stage:
        seen = tool.operational_settings(stage)
    require(seen == dict(operational, connectionLimit=0), "database settings mismatch")


def drop_stage(admin, keep):
    row = admin.execute("SELECT oid FROM pg_database WHERE datname=%s", (STAGE,)).fetchone()
    if row is None:
        return
    require(row[0] == keep["oid"], "stage database changed")
    admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(STAGE)))
    # rebind가 만든 역할은 그 DB에만 쓰인다. DB가 없어진 뒤 번호가 같은 것만 지운다.
    for name in reversed(rebind.existing_roles(admin, rebind.role_names(keep["oid"]))):
        admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(name)))
    require(not rebind.existing_roles(admin, rebind.role_names(keep["oid"])), "stage roles remain")


def load(admin, archive, manifest, args, service, keep, lock):
    tool.create_database(admin, manifest["properties"])
    keep["oid"], = one(admin, "SELECT oid FROM pg_database WHERE datname=%s", (STAGE,))
    keep["created"] = True
    # A cut from here on leaves this copy. Its number is how discard knows it again.
    exclusive(stage_path(args), (json.dumps(dict(stage=keep["oid"], source=manifest["sourceOid"],
              manifest=args.manifest_sha256, system=manifest["operational"]["systemIdentifier"]), sort_keys=True) + "\n").encode())
    with connect(STAGE) as conn:
        rebind.prepare_archive_roles(conn, manifest["sourceOid"])
    archive.seek(0)
    subprocess.run(["/usr/bin/pg_restore", "-w", "--single-transaction", "--exit-on-error", "-d",
                    f"service={service} dbname={STAGE}"], stdin=archive, pass_fds=(lock,), check=True,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with connect(STAGE) as conn:
        require(tool.database_properties(conn) == manifest["properties"], "database properties mismatch")
        require(one(conn, "SELECT version_num FROM public.alembic_version") == (REVISION,), "revision mismatch")
        require(one(conn, "SELECT epoch::text FROM inv.control_epoch WHERE singleton") == (args.epoch,), "epoch mismatch")
        with conn.transaction():
            tool.restore_acl(conn, manifest["databaseACL"])
        require(tool.inventory(conn) == manifest["inventory"], "data mismatch")
        with conn.transaction():
            require(tool.content_digest(conn, manifest["inventory"]) == manifest["contentSha256"], "content mismatch")
        approval_state(conn, args)
    with connect(STAGE) as conn:
        # 이 DB 번호에 맞는 역할로 바꾸고 권한, 표, 내용을 다시 대조한다.
        tool.verify_transition(conn, args.ledger_owner, manifest)
    with connect(STAGE) as conn:
        # rebind는 PUBLIC의 TEMPORARY를 거둔다. 나머지 DB 권한은 백업과 같아야 한다.
        wanted = [r for r in manifest["databaseACL"] if r[1:3] != ["PUBLIC", "TEMPORARY"]]
        require(sorted(r for r in tool.db_acl(conn) if r[1:3] != ["PUBLIC", "TEMPORARY"]) == sorted(wanted),
                "database acl mismatch")


import fcntl
import subprocess
from contextlib import contextmanager

SERVICE = "sv_restore"
ACCESS = Path("/run/sv-begin-restore")
SOURCE = Path("/root/sv-backup-db/pass")
LOCK = Path("/run/sv-begin-restore.lock")


def checked(p, mode):
    s = p.lstat()
    require(p.resolve(strict=True) == p and s.st_uid == 0 and s.st_mode == mode
            and (mode == 0o40700 or s.st_nlink == 1), "unsafe restore path")


def clear_access():
    checked(ACCESS, 0o40700)
    paths = set(ACCESS.iterdir())
    require(paths <= {ACCESS/"service.conf", ACCESS/"pass"}, "unexpected restore file")
    for p in paths:
        checked(p, 0o100600)
    for p in paths:
        p.unlink()
    ACCESS.rmdir()
    require(not os.path.lexists(ACCESS), "access remains")


def exclusive(path, data):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(parent)
    finally:
        os.close(parent)


@contextmanager
def temporary_access(clean_only=False):
    require(os.geteuid() == 0, "root only")
    for p in (Path("/run"), Path("/root")):
        st = p.lstat()
        require(p.resolve() == p and p.is_dir() and not st.st_mode & 0o022 and st.st_uid == 0, "parent")
    with os.fdopen(os.open(LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600), "r+b") as f:
        checked(LOCK, 0o100600)
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if os.path.lexists(ACCESS):
            clear_access()
            raise tool.Refused("stale access removed; inspect database identities before retry")
        if clean_only:
            yield None
            return
        checked(SOURCE.parent, 0o40700)
        checked(SOURCE, 0o100600)
        data = SOURCE.read_bytes()
        require(re.fullmatch(rb"127\.0\.0\.1:5432:saintvision:postgres:[0-9a-f]{64}\n", data), "backup source")
        ACCESS.mkdir(mode=0o700)
        try:
            checked(ACCESS, 0o40700)
            exclusive(ACCESS/"pass", b"".join(data.replace(b":saintvision:", b":"+n+b":")
                                              for n in (b"saintvision", b"postgres", b"pc3_verify")))
            exclusive(ACCESS/"service.conf", b"[sv_restore]\nhost=127.0.0.1\nport=5432\nuser=postgres\ndbname=saintvision\npassfile=/run/sv-begin-restore/pass\n")
            for key in list(os.environ):
                if key.startswith("PG"):
                    del os.environ[key]
            os.environ.update(PGSERVICE=SERVICE, PGSERVICEFILE=str(ACCESS/"service.conf"),
                              PGPASSFILE=str(ACCESS/"pass"), PGCONNECT_TIMEOUT="5")
            yield f.fileno()
        finally:
            clear_access()


def stopped():
    output = subprocess.check_output(["/usr/bin/docker", "ps", "--format", "{{.Names}}"],
                                     timeout=15, stderr=subprocess.DEVNULL,
                                     env={"PATH":"/usr/bin:/bin"}, text=True)
    require(set(output.splitlines()).isdisjoint({"saintvision-control-plane", "saintvision-worker",
            "saintvision-observer", "control-plane-approval-only"}), "servers running")


def identities(admin, system, expected):
    require(one(admin, "SELECT current_database(),system_identifier::text FROM pg_control_system()")
            == ("postgres", system), "cluster mismatch")
    rows = admin.execute("SELECT datname,oid FROM pg_database WHERE datname=ANY(%s) OR oid=ANY(%s::oid[])",
                         (list(expected), list(expected.values()))).fetchall()
    require(dict(rows) == expected, "database identity mismatch")
    for name in expected:
        idle(admin, name)


def state(admin, oid):
    return list(one(admin, """SELECT pg_postmaster_start_time()::text,stats_reset::text,
        tup_inserted,tup_updated,tup_deleted FROM pg_stat_database WHERE datid=%s""", (oid,)))


def exchange(admin, proof, reverse=False):
    live, kept, stage = "saintvision", proof["preserved"], STAGE
    original, restored = proof["source"], proof["stage"]
    require(original != restored, "duplicate database identity")
    require(re.fullmatch(r"saintvision_preserved_[0-9]{8}_[0-9]{6}", kept), "preserved name")
    require(proof["live"]==live and proof["temporary"]==STAGE and
            proof["replaced"]==kept.replace("_preserved_", "_replaced_"), "database names")
    if reverse:
        stage, kept = kept, proof["replaced"]
        original, restored = restored, original
    stopped()
    with admin.transaction():
        identities(admin, proof["system"], {live:original, stage:restored})
        require(one(admin, "SELECT count(*) FROM pg_database WHERE datname=ANY(%s)",
                    ([kept, STAGE] if reverse else [kept],)) == (0,), "unexpected database")
        require(state(admin, proof["stage"]) == proof["state"], "restarted or changed")
        a, b, c = map(sql.Identifier, (live, kept, stage))
        admin.execute(sql.SQL("ALTER DATABASE {} RENAME TO {}").format(a,b))
        admin.execute(sql.SQL("ALTER DATABASE {} CONNECTION LIMIT 0").format(b))
        admin.execute(sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS false").format(b))
        admin.execute(sql.SQL("ALTER DATABASE {} RENAME TO {}").format(c,a))
        if reverse:
            admin.execute(sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS true").format(a))
        limit = proof["limit"] if reverse else proof["restoredLimit"]
        admin.execute(sql.SQL("ALTER DATABASE {} CONNECTION LIMIT {}").format(a,sql.Literal(limit)))
        identities(admin, proof["system"], {live:restored, kept:original})
        stopped()
    return kept


def proof_path(args):
    parent = tool.private(args.directory.parent)
    return parent / ("begin-swap-" + args.manifest_sha256 + ".json")


def stage_path(args):
    return tool.private(args.directory.parent) / ("begin-stage-" + args.manifest_sha256 + ".json")


def sync(folder):
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def forget(args):
    stage_path(args).unlink()
    sync(stage_path(args).parent)


def discard(admin, manifest, args):
    """What a cut left: the copy named pc3_verify, its roles and the records about it. Nothing else is dropped."""
    system = manifest["operational"]["systemIdentifier"]
    require(one(admin, "SELECT current_database(),system_identifier::text FROM pg_control_system()")
            == ("postgres", system), "cluster mismatch")
    require(admin.execute("SELECT oid FROM pg_database WHERE datname='saintvision'").fetchall()
            == [(manifest["sourceOid"],)], "already exchanged or another database; nothing to discard")
    records = []
    for path in (stage_path(args), proof_path(args)):
        if os.path.lexists(path):
            checked(path, 0o100600)
            raw = path.read_bytes()
            # A record cut while it was written names nothing. It is put aside like the others.
            value = json.loads(raw) if raw.endswith(b"}\n") else None
            require(value is None or (value["source"], value["manifest"], value["system"]) ==
                    (manifest["sourceOid"], args.manifest_sha256, system), "a record of another backup")
            records.append((path, value))
    for _, value in records:
        if value and "preserved" in value:
            require(one(admin, "SELECT count(*) FROM pg_database WHERE datname=ANY(%s)",
                        ([value["preserved"], value["replaced"]],)) == (0,), "already exchanged; keep both databases")
    numbers = {value["stage"] for _, value in records if value}
    row = admin.execute("SELECT oid FROM pg_database WHERE datname=%s", (STAGE,)).fetchone()
    require(row or records, "nothing was left")
    require(len(numbers | ({row[0]} if row else set())) <= 1, "stage database is not the recorded one")
    if row and not numbers:
        # Cut between making the copy and writing its number: then nothing was restored into it yet.
        with connect(STAGE) as conn:
            require(one(conn, """SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname NOT LIKE 'pg\\_%%' AND n.nspname<>'information_schema'""") == (0,),
                    "an unrecorded database with data; not dropped")
    if row:
        idle(admin, STAGE)
        drop_stage(admin, dict(oid=row[0]))
    for number in numbers:
        require(one(admin, "SELECT count(*) FROM pg_database WHERE oid=%s", (number,)) == (0,), "database still there")
        for name in reversed(rebind.existing_roles(admin, rebind.role_names(number))):
            admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(name)))
    stamp = datetime.now(timezone.utc).strftime(".discarded-%Y%m%dT%H%M%S%f")
    for path, _ in records:
        target = path.with_name(path.name + stamp)
        require(not os.path.lexists(target), "record name")
        os.rename(path, target)
        sync(path.parent)
    return dict(action="discard", dropped=bool(row), recordsPutAside=len(records))


def remember(admin, manifest, args, oid, name):
    limit, = one(admin, "SELECT datconnlimit FROM pg_database WHERE datname='saintvision'")
    proof = dict(source=manifest["sourceOid"], stage=oid, system=manifest["operational"]["systemIdentifier"],
                 manifest=args.manifest_sha256, preserved=name, limit=limit, operation=args.operation,
                 live="saintvision", temporary=STAGE, replaced=name.replace("_preserved_", "_replaced_"),
                 state=state(admin, oid),
                 epoch=args.epoch, restoredLimit=manifest["operational"]["connectionLimit"])
    exclusive(proof_path(args), (json.dumps(proof,sort_keys=True)+"\n").encode())
    return proof


def undo(admin, manifest, args):
    p = proof_path(args)
    checked(p, 0o100600)
    proof = json.loads(p.read_bytes())
    require((proof["source"], proof["system"], proof["manifest"], proof["operation"], proof["epoch"]) ==
            (manifest["sourceOid"], manifest["operational"]["systemIdentifier"], args.manifest_sha256,
             args.operation, args.epoch), "wrong swap record")
    other = exchange(admin, proof, True)
    return dict(action="swapback", preserved=other, originalOid=proof["source"], restoredOid=proof["stage"])


def work(args, lock):
    stopped()
    require(args.database == "saintvision", "unexpected database")
    service = os.environ.get("PGSERVICE", "")
    require(re.fullmatch("[A-Za-z0-9_.-]{1,64}", service), "PGSERVICE")
    require(re.fullmatch("[a-z][a-z0-9_]{0,39}", args.database) and args.database not in ("postgres", STAGE),
            "database name")
    require(re.fullmatch("[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", args.operation), "operation")
    path = tool.private(args.directory)
    with tool.opened(path / "manifest.json") as stream:
        raw = stream.read()
    require(hashlib.sha256(raw).hexdigest() == args.manifest_sha256, "manifest pin")
    manifest = json.loads(raw)
    require(manifest["format"] == "pc3-pg16-v1" and manifest["revision"] == REVISION and manifest["transition"]
            and manifest["owner"] == "postgres" and manifest["ledgerOwner"] == args.ledger_owner
            and manifest["renewalProfile"] == "extended", "manifest")
    roles = tool.role_plan(REVISION, manifest["sourceOid"], args.ledger_owner, manifest["roles"], expected="extended")
    tool.add_db_operator(roles, args.ledger_owner, manifest["databaseACL"])
    tool.acl_plan(manifest["databaseACL"], roles, args.ledger_owner)
    if args.action == "swapback":
        with connect("postgres") as admin:
            return undo(admin, manifest, args)
    if args.action == "discard":
        with connect("postgres") as admin:
            return discard(admin, manifest, args)
    phases = source_state(args.database, manifest, args)
    preserved = args.database + "_preserved_" + datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    keep = dict(created=False, preserve=False, oid=None)
    with tool.opened(path / "snapshot.dump") as original, tempfile.TemporaryFile(dir=path.parent) as archive:
        require(os.fstat(original.fileno()).st_size == manifest["archiveBytes"], "archive size")
        tool.shutil.copyfileobj(original, archive)
        require(tool.digest(archive) == manifest["archiveSha256"], "archive pin")
        require(tool.security(archive) == (manifest["roles"], manifest["security"]), "security inventory")
        with connect("postgres") as admin:
            require(admin.info.server_version // 10000 == 16, "server version")
            idle(admin, args.database)
            require(one(admin, "SELECT count(*) FROM pg_database WHERE datname=%s", (STAGE,)) == (0,),
                    "an earlier stage database remains")
            try:
                load(admin, archive, manifest, args, service, keep, lock)
                result = dict(action=args.action, revision=REVISION, foundingBefore=phases or ["none"],
                              tables=len(manifest["inventory"]["tables"]), contentMatched=True, rebound=True,
                              manifestSha256=args.manifest_sha256)
                if args.action == "restore":
                    apply_settings(admin, manifest["operational"])
                    source_state(args.database, manifest, args)
                    proof = remember(admin, manifest, args, keep["oid"], preserved)
                    # From here a lost commit response must never trigger DROP DATABASE.
                    keep["preserve"] = True
                    exchange(admin, proof)
                    result.update(preserved=preserved, preservedConnectionLimit=proof["limit"],
                                  originalOid=proof["source"], restoredOid=proof["stage"])
                    forget(args)
                return result
            finally:
                if not keep["preserve"] and keep["created"]:
                    signal.signal(signal.SIGTERM, signal.SIG_IGN)
                    drop_stage(admin, keep)
                    if os.path.lexists(stage_path(args)):
                        forget(args)


def main():
    if sys.argv[1:] == ["--recover-access"]:
        os.umask(0o077)
        try:
            with temporary_access(clean_only=True):
                print("RESTORE_ACCESS_CLEAR")
            return 0
        except Exception:
            print("Stopped: stale access or active process; check both databases before continuing", file=sys.stderr)
            return 2
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", choices=("check", "restore", "swapback", "discard"))
    parser.add_argument("--directory", required=True, type=Path)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--ledger-owner", required=True)
    parser.add_argument("--epoch", required=True)
    parser.add_argument("--operation", required=True)
    parser.add_argument("--database", default="saintvision")
    args = parser.parse_args()
    os.umask(0o077)
    signal.signal(signal.SIGTERM, tool.terminate)
    try:
        require(b" 16." in tool.run("/usr/bin/pg_restore", "--version").stdout, "PG16 tools")
        with temporary_access() as lock:
            result = work(args, lock)
        print(json.dumps(result))
        return 0
    except tool.Refused as error:
        print(f"Stopped: {error}", file=sys.stderr)
    except Exception as error:
        # 접속 정보나 객체 이름이 섞일 수 있어 종류만 낸다.
        print(f"Stopped: {type(error).__name__} {getattr(error, 'sqlstate', None) or ''}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
