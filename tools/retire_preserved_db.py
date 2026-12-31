"""Retire a single frozen rollback copy after owner approval. Linux only."""
import argparse
import json
import os
from pathlib import Path
import re
import sys
from datetime import datetime
from uuid import UUID

import psycopg
from psycopg import sql

import check_migration_roles
from node_fixed_backup import signed_document
from node_transition_approval import TRUST, digest, unique

PURPOSE = "saintvision/pc3-retire-preserved/v1"
RESTORE = "2e39a92ac470607907a5c317e97e3877d77cd9405a2b2cd40ffc8357ff67c118"


class Refused(Exception):
    pass


def check(ok, reason):
    if not ok:
        raise Refused(reason)


def evidence(a, backup):
    def read(path, limit=65536):
        with backup.opened(path) as f:
            raw = f.read(limit + 1)
        check(0 < len(raw) <= limit, "file-size")
        return raw

    grant = signed_document(read(a.approval, 32768), read(a.signature, 64), PURPOSE, TRUST)
    check(set(grant) == {"purpose", "operation", "expires", "database", "databaseOid",
                         "systemIdentifier", "manifestSha256", "restoreSha256"}
          and UUID(grant["operation"]).version == 4, "approval-scope")
    check(grant["database"] == a.database and type(grant["databaseOid"]) is int
          and 0 < grant["databaseOid"] < 2**32, "target")
    raw = read(a.directory / "manifest.json", 16 << 20)
    report = read(a.report)
    check(digest(raw) == grant["manifestSha256"] and digest(report) == grant["restoreSha256"], "pins")
    m, r = (json.loads(x, object_pairs_hook=unique) for x in (raw, report))
    check(m["format"] == "pc3-pg16-v1" and m["revision"] == r["revision"] == "0089_project_authority"
          and m["sourceOid"] == grant["databaseOid"] and m["operational"]["connectionLimit"] == 0
          and m["operational"]["systemIdentifier"] == grant["systemIdentifier"], "backup-identity")
    check(r["manifestSha256"] == grant["manifestSha256"] and r["network"] == "none"
          and all(r[k] is True for k in ("pinConfirmed", "contentMatched", "databasePropertiesMatched",
                                        "ownerAclMatched", "rowCountsMatched", "sequencesMatched", "removed")),
          "restore")
    with backup.opened(a.directory / "snapshot.dump") as archive:
        check(os.fstat(archive.fileno()).st_size == m["archiveBytes"]
              and backup.digest(archive) == m["archiveSha256"] == r["archiveSha256"], "archive")
    check(signed_document(read(a.approval, 32768), read(a.signature, 64), PURPOSE, TRUST) == grant,
          "approval-changed")
    return grant, m


def state(c, grant):
    name, oid = grant["database"], grant["databaseOid"]
    check(c.execute("""SELECT current_database(), system_identifier::text,
                  (SELECT version_num FROM public.alembic_version), current_user=session_user AND
                  (SELECT rolsuper FROM pg_roles WHERE rolname=current_user)
                  FROM pg_control_system()""").fetchone() ==
          ("saintvision", grant["systemIdentifier"], "0074_device_withdrawal", True), "active-database")
    rows = c.execute("""SELECT datname, oid, datconnlimit, pg_get_userbyid(datdba), pg_stat_get_db_numbackends(oid)
                        FROM pg_database WHERE datname=%s OR oid=%s""", (name, oid)).fetchall()
    check(not rows or rows == [(name, oid, 0, "postgres", 0)], "catalogue")
    return bool(rows)


def unchanged(dsn, grant, m, backup):
    with psycopg.connect(dsn, dbname=grant["database"]) as saved:
        saved.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        saved.execute("SET LOCAL search_path=pg_catalog")
        check(saved.execute("""SELECT oid, datname FROM pg_database WHERE datname=current_database()""")
              .fetchone() == (grant["databaseOid"], grant["database"]), "saved-database")
        data = backup.inventory(saved)
        check(backup.operational_settings(saved) == m["operational"]
              and backup.database_properties(saved) == m["properties"] and backup.db_acl(saved) == m["databaseACL"]
              and data == m["inventory"] and backup.content_digest(saved, data) == m["contentSha256"], "changed")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--database", required=True)
    for field in ("directory", "report", "approval", "signature"):
        p.add_argument("--" + field, type=Path, required=True)
    p.add_argument("--execute", action="store_true")
    a = p.parse_args()
    stage = "validation"
    try:
        check(re.fullmatch(r"saintvision_preserved_[0-9]{8}_[0-9]{6}", a.database), "name")
        datetime.strptime(a.database, "saintvision_preserved_%Y%m%d_%H%M%S")
        check(digest(Path(__file__).with_name("pc3_restore.py").read_bytes()) == RESTORE, "restore-tool")
        import pc3_restore as backup
        dsn = re.sub(r"^postgresql\+\w+://", "postgresql://", os.environ["INV_MIGRATION_DSN"])
        grant, m = evidence(a, backup)
        with psycopg.connect(dsn, autocommit=True) as c:
            c.execute("SET search_path=pg_catalog")
            c.execute("SET lock_timeout='3s'")
            check(c.info.server_version // 10000 == 16 and c.execute(
                "SELECT pg_try_advisory_lock(hashtextextended('pc3-preserved-retirement',0))").fetchone()[0], "busy")
            result = "already-absent"
            if state(c, grant):
                if a.execute:
                    check(sys.stdin.isatty(), "terminal")
                    print("Re-enter preserved database name:", file=sys.stderr, flush=True)
                    check(input() == a.database, "confirmation")
                unchanged(dsn, grant, m, backup)
                check(evidence(a, backup) == (grant, m), "changed-evidence")
                check(state(c, grant), "changed-target")
                if not a.execute:
                    print(json.dumps({"status": "checked", "operation": grant["operation"]}))
                    return 0
                stage = "outcome-unknown"
                c.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(a.database)))
                check(not state(c, grant), "still-present")
                result = "retired"
            stage = "absent-role-check-pending"
            with c.transaction():
                c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                ready = check_migration_roles.inspect(c)["ready"]
            print(json.dumps({"operation": grant["operation"], "status": result, "rolesReady": ready}))
            return 0 if ready else 1
    except Exception as error:
        print(json.dumps({"status": stage, "reason": str(error) if isinstance(error, Refused) else "refused"}))
        return 2


if __name__ == "__main__":
    sys.exit(main())
