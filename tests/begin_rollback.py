"""begin 직전 백업으로 PC3 운영 DB를 되돌린다. NB-137b, NB-137c에서만 부른다.

승인된 복원 도구(tools/pc3_restore.py)의 함수를 그대로 쓴다. 현재 폴더는 그 도구의 체크아웃이다.
check   같은 서버의 임시 DB에 복원하고 대조한 뒤 지운다. 운영 DB는 바꾸지 않는다.
restore 같은 일을 하고 이름을 바꿔 교체한다. 지금의 DB는 지우지 않고 보관한다.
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


def load(admin, archive, manifest, args, service, keep):
    tool.create_database(admin, manifest["properties"])
    keep["oid"], = one(admin, "SELECT oid FROM pg_database WHERE datname=%s", (STAGE,))
    keep["created"] = True
    with connect(STAGE) as conn:
        rebind.prepare_archive_roles(conn, manifest["sourceOid"])
    archive.seek(0)
    tool.run("pg_restore", "-w", "--single-transaction", "--exit-on-error", "-d",
             f"service={service} dbname={STAGE}", env=dict(os.environ), stdin=archive)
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


def swap(admin, name, preserved):
    idle(admin, name)
    idle(admin, STAGE)
    limit, = one(admin, "SELECT datconnlimit FROM pg_database WHERE datname=%s", (name,))
    live, kept, stage = (sql.Identifier(n) for n in (name, preserved, STAGE))
    with admin.transaction():
        admin.execute(sql.SQL("ALTER DATABASE {} RENAME TO {}").format(live, kept))
        admin.execute(sql.SQL("ALTER DATABASE {} CONNECTION LIMIT 0").format(kept))
        admin.execute(sql.SQL("ALTER DATABASE {} RENAME TO {}").format(stage, live))
    return limit


def work(args):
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
    phases = source_state(args.database, manifest, args)
    preserved = args.database + "_preserved_" + datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    keep = dict(created=False, swapped=False, oid=None)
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
                load(admin, archive, manifest, args, service, keep)
                result = dict(action=args.action, revision=REVISION, foundingBefore=phases or ["none"],
                              tables=len(manifest["inventory"]["tables"]), contentMatched=True, rebound=True,
                              manifestSha256=args.manifest_sha256)
                if args.action == "restore":
                    apply_settings(admin, manifest["operational"])
                    source_state(args.database, manifest, args)
                    limit = swap(admin, args.database, preserved)
                    keep["swapped"] = True
                    admin.execute(sql.SQL("ALTER DATABASE {} CONNECTION LIMIT {}").format(
                        sql.Identifier(args.database), sql.Literal(manifest["operational"]["connectionLimit"])))
                    result.update(preserved=preserved, preservedConnectionLimit=limit)
                return result
            finally:
                if not keep["swapped"] and keep["created"]:
                    signal.signal(signal.SIGTERM, signal.SIG_IGN)
                    drop_stage(admin, keep)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", choices=("check", "restore"))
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
        require(b" 16." in tool.run("pg_restore", "--version").stdout, "PG16 tools")
        print(json.dumps(work(args)))
        return 0
    except tool.Refused as error:
        print(f"Stopped: {error}", file=sys.stderr)
    except Exception as error:
        # 접속 정보나 객체 이름이 섞일 수 있어 종류만 낸다.
        print(f"Stopped: {type(error).__name__} {getattr(error, 'sqlstate', None) or ''}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
