"""PC3 logical backup and isolated PG16 restore verification (Linux, frozen writes).

Use a private parent outside Git. Source uses libpq PGSERVICE, never a command-line
DSN. Keep the provisional transfer digest independently. Only successful isolated
restore emits a confirmed manifest pin. Restore uses a fresh Docker container with no network or host ports.
No restored services are started. The verification container is removed on exit.
This is not a WAL backup or point-in-time recovery measurement.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

import psycopg
from psycopg import sql

import node_restore_rebind as rebind
from install_transition_guards import READER, TARGET_READER, WITHDRAWAL_OWNER
from restore_roles import UnknownRoles, inspect_schema, policy, prepare


REVISIONS = ("0074_device_withdrawal", "0089_project_authority", "0090_renewal_survivors",
             "0091_single_operator_approval")
MARGIN = 512 * 1024**2
ROOT = Path(__file__).resolve().parents[1]


class Refused(ValueError):
    pass


def require(ok, reason):
    if not ok:
        raise Refused(reason)


def digest(stream):
    stream.seek(0)
    value = hashlib.file_digest(stream, "sha256").hexdigest()
    stream.seek(0)
    return value


def check_space(path, size):
    require(shutil.disk_usage(path).free >= size + MARGIN, "space")


def private(path):
    path = Path(os.path.abspath(path))
    st = path.lstat()
    require(path == path.resolve() and path != ROOT and ROOT not in path.parents
            and stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid()
            and not st.st_mode & 0o077, "private directory")
    return path


@contextmanager
def opened(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(fd)
        require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_uid == os.geteuid()
                and not st.st_mode & 0o077, "private file")
        yield stream


def clean_env():
    return {k: v for k, v in os.environ.items() if not k.startswith("PG")}


def run(*cmd, env=None, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE):
    return subprocess.run(cmd, env=clean_env() if env is None else env, stdin=stdin,
                          stdout=stdout, stderr=subprocess.DEVNULL, check=True)


class SchemaReader:
    def run(self, program, args, *, stdin):
        stdin.seek(0)
        return run(program, *args, stdin=stdin)


def security(archive):
    roles, statements = inspect_schema(SchemaReader(), archive)
    raw = json.dumps(sorted(statements.items()), separators=(",", ":")).encode()
    return sorted(roles - {"postgres", "pg_database_owner"}), hashlib.sha256(raw).hexdigest()


def role_plan(revision, oid, operator, names, *, expected=None):
    require(revision in REVISIONS and 0 < oid < 2**32, "revision")
    names = set(names)
    if revision in REVISIONS[2:]:
        require((operator and expected in ("migration-only", "extended"))
                or (not operator and expected == "no-ledger"), "0090 transition and expectation required")
    else:
        require(expected is None, "unexpected renewal profile")
    extra = set()
    if operator:
        require(revision in REVISIONS[1:] and re.fullmatch("[a-z][a-z0-9_]{0,62}", operator)
                and not operator.startswith(("pg_", "inv_")) and operator != "postgres", "operator")
        prefixes = rebind.PREFIXES + rebind.OVERLAP_PREFIXES
        owners = set(rebind.role_names(oid, rebind.EXTRA_PREFIXES))
        require(bool(names & owners) == (expected == "extended"), "renewal profile mismatch")
        if names & owners:
            require(revision in REVISIONS[2:] and owners <= names, "incomplete renewal owners")
            prefixes += rebind.EXTRA_PREFIXES
        shared = {READER, WITHDRAWAL_OWNER, *([TARGET_READER] if revision == rebind.REV91 else [])}
        extra = {*shared, *rebind.role_names(oid, prefixes)}
        require(operator not in extra, "operator")
        extra.add(operator)
    roles = policy([revision], names - extra)
    require(set(roles) <= names, "missing roles")
    if operator:
        require(extra - {f"sv_cutover_login_{oid}"} <= names, "transition roles")
        roles.update(dict.fromkeys({operator, *shared}, False))
    return roles


def inventory(conn):
    tables, sequences = [], []
    for schema, name, kind in conn.execute("""
        SELECT n.nspname,c.relname,c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname !~ '^pg_' AND n.nspname<>'information_schema'
        AND c.relkind IN ('r','p','S','m','f') ORDER BY n.nspname COLLATE "C",c.relname COLLATE "C"
    """):
        require(kind != "f", "foreign table")
        target = sql.Identifier(schema, name)
        if kind == "S":
            row = conn.execute(sql.SQL("SELECT last_value,is_called FROM {}").format(target)).fetchone()
            sequences.append([schema, name, *row])
        else:
            count = conn.execute(sql.SQL("SELECT count(*) FROM ONLY {}").format(target)).fetchone()[0]
            tables.append([schema, name, count])
    return {"tables": tables, "sequences": sequences}


def content_digest(conn, data):
    """Stream sorted, fixed-size row fingerprints. No application rows leave PostgreSQL."""
    for setting in ("TimeZone='UTC'", "DateStyle='ISO, YMD'", "IntervalStyle='postgres'",
                    "extra_float_digits=3", "bytea_output='hex'", "search_path=pg_catalog"):
        conn.execute("SET LOCAL " + setting)
    result = hashlib.sha256()
    require(not conn.execute("SELECT EXISTS (SELECT FROM pg_largeobject_metadata)").fetchone()[0],
            "unsupported large objects")
    for schema, name, count in data["tables"]:
        result.update(json.dumps([schema, name, count]).encode())
        query = sql.SQL("""
            COPY (SELECT sha256(convert_to(row_to_json(t)::text, 'UTF8')) AS fingerprint
                  FROM ONLY {} AS t ORDER BY fingerprint) TO STDOUT (FORMAT BINARY)
        """).format(sql.Identifier(schema, name))
        with conn.cursor().copy(query) as stream:
            for chunk in stream:
                result.update(chunk)
    return result.hexdigest()


def db_acl(conn):
    return [list(r) for r in conn.execute("""
        SELECT pg_get_userbyid(a.grantor), CASE WHEN a.grantee=0 THEN 'PUBLIC'
            ELSE pg_get_userbyid(a.grantee) END, a.privilege_type, a.is_grantable
        FROM pg_database d, aclexplode(coalesce(d.datacl,acldefault('d',d.datdba))) a
        WHERE d.datname=current_database() ORDER BY 1,2,3,4""")]


def acl_plan(acl, roles, operator):
    allowed = set(roles) | {"PUBLIC", "postgres"}
    if operator:
        allowed.add(operator)
    for grantor, grantee, privilege, option in acl:
        if grantee not in allowed:
            raise UnknownRoles([grantee])
        require(grantor == "postgres" and privilege in ("CREATE", "CONNECT", "TEMPORARY")
                and type(option) is bool, "database acl")


def add_db_operator(roles, operator, acl):
    if operator:
        require(re.fullmatch("[a-z][a-z0-9_]{0,62}", operator)
                and not operator.startswith(("pg_", "inv_")) and operator != "postgres", "operator")
        if any(r[1] == operator for r in acl):
            roles[operator] = False


def database_properties(conn):
    row = conn.execute("""
        SELECT pg_encoding_to_char(encoding), datcollate, datctype, datlocprovider,
               daticulocale, daticurules, datcollversion, pg_get_userbyid(datdba)
          FROM pg_database WHERE datname=current_database()
    """).fetchone()
    require(row[0] == "UTF8" and row[3] in ("c", "i") and row[5] is None
            and row[7] == "postgres", "unsupported database settings")
    return dict(zip(("encoding", "collate", "ctype", "provider", "icu", "rules",
                     "collationVersion", "owner"), row))


def create_database(conn, props):
    query = sql.SQL("CREATE DATABASE pc3_verify WITH TEMPLATE template0 CONNECTION LIMIT 0 "
                    "ENCODING {} LC_COLLATE {} LC_CTYPE {} ").format(
                        *(sql.Literal(props[k]) for k in ("encoding", "collate", "ctype")))
    if props["provider"] == "i":
        query += sql.SQL("LOCALE_PROVIDER icu ICU_LOCALE {}").format(sql.Literal(props["icu"]))
    else:
        require(props["provider"] == "c", "locale provider")
        query += sql.SQL("LOCALE_PROVIDER libc")
    conn.execute(query)


def operational_settings(conn):
    limit, system = conn.execute("""
        SELECT datconnlimit, system_identifier::text FROM pg_database, pg_control_system()
         WHERE datname=current_database()""").fetchone()
    settings = []
    for role, values in conn.execute("""
        SELECT CASE WHEN setrole=0 THEN NULL ELSE pg_get_userbyid(setrole) END, setconfig
        FROM pg_db_role_setting WHERE setdatabase=(SELECT oid FROM pg_database
          WHERE datname=current_database()) ORDER BY 1"""):
        for value in values:
            key, sep, setting = value.partition("=")
            require(sep and key.lower() in {"search_path", "timezone", "statement_timeout",
                    "lock_timeout", "idle_in_transaction_session_timeout", "work_mem",
                    "default_transaction_read_only", "datestyle", "client_encoding"},
                    "unsupported database setting")
            settings.append([role, key, setting])
    require(limit >= -1, "database connection limit")
    return dict(connectionLimit=limit, settings=settings, systemIdentifier=system)


def approval_binding(args, conn):
    if not args.approval and not args.signature:
        return None
    from node_transition_approval import read_approval
    require(args.approval and args.signature, "approval pair")
    with opened(args.approval) as approval, opened(args.signature) as signature:
        raw = approval.read(65537)
        grant = read_approval(raw, signature.read(65))
    require(conn.execute("SELECT epoch::text FROM inv.control_epoch WHERE singleton").fetchall()
            == [(grant["epoch"],)] and conn.execute("SELECT 1 FROM inv.tenants WHERE tenant_id=%s",
                                                  (grant["tenant"],)).fetchone(), "approval scope")
    return dict(operation=grant["operation"], approvalSHA256=hashlib.sha256(raw).hexdigest())


def write_report(path, manifest):
    binding = manifest["approval"]
    require(binding and manifest["transition"], "first record scope")
    result = dict(purpose="pc3-independent-restore/v1", operation=binding["operation"],
                  approvalSHA256=binding["approvalSHA256"], backupSHA256=manifest["archiveSha256"],
                  restoreResult="verified", databaseOid=manifest["sourceOid"],
                  systemIdentifier=manifest["operational"]["systemIdentifier"])
    private(path.parent)
    with path.open("xb") as stream:
        stream.write(json.dumps(result, sort_keys=True).encode())
        stream.flush()
        os.fsync(stream.fileno())


def backup(args):
    parent = private(args.directory.parent)
    target = parent / args.directory.name
    require(not target.exists() and not target.is_symlink(), "new directory")
    env = dict(os.environ, PGOPTIONS="-c default_transaction_read_only=on")
    require(env.get("PGSERVICE"), "PGSERVICE")
    with tempfile.TemporaryDirectory(dir=parent) as tmp, psycopg.connect("") as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        conn.execute("SET LOCAL search_path=pg_catalog")
        conn.execute("SET LOCAL lock_timeout='5s'")
        oid, size, transition, owner = conn.execute("""
            SELECT oid,pg_database_size(oid),to_regnamespace('sv_transition') IS NOT NULL,
                   pg_get_userbyid(datdba) FROM pg_database WHERE datname=current_database()
                   AND current_user=session_user AND (SELECT rolsuper FROM pg_roles WHERE rolname=current_user)
                   AND NOT pg_is_in_recovery()""").fetchone()
        require(conn.info.server_version // 10000 == 16 and owner == "postgres", "source")
        require(conn.execute("SELECT version_num FROM public.alembic_version").fetchall()
                == [(args.revision,)] and (not transition or args.ledger_owner), "source profile")
        if transition:
            require(conn.execute("SELECT ledger_operator FROM sv_transition.installation_authority WHERE singleton")
                    .fetchall() == [(args.ledger_owner,)], "operator")
        props = database_properties(conn)
        operational = operational_settings(conn)
        binding = approval_binding(args, conn)
        require(not binding or transition, "first record scope")
        check_space(parent, size * 2)
        snapshot = conn.execute("SELECT pg_export_snapshot()").fetchone()[0]
        source_roles = sorted(row[0] for row in conn.execute("""
            SELECT DISTINCT r.rolname FROM pg_shdepend d JOIN pg_roles r ON r.oid=d.refobjid
            WHERE d.refclassid='pg_authid'::regclass AND d.dbid=%s
            AND r.rolname NOT IN ('postgres','pg_database_owner')""", (oid,)))
        roles = role_plan(args.revision, oid, args.ledger_owner if transition else None, source_roles, expected=args.expect_renewal)
        if args.expect_renewal:
            check_renewal(conn, args.ledger_owner, args.expect_renewal, args.revision)
        acl = db_acl(conn)
        add_db_operator(roles, args.ledger_owner, acl)
        acl_plan(acl, roles, args.ledger_owner)
        data = inventory(conn)
        archive_path = Path(tmp) / "snapshot.dump"
        run("pg_dump", "-w", "-Fc", "--snapshot", snapshot, "--file", str(archive_path), env=env)
        with archive_path.open("rb") as archive:
            os.fsync(archive.fileno())
            names, fingerprint = security(archive)
            require(names == source_roles, "archive roles")
            require(inventory(conn)["sequences"] == data["sequences"], "sequence moved")
            manifest = dict(properties=props, operational=operational, approval=binding,
                            contentSha256=content_digest(conn, data),
                            format="pc3-pg16-v1", revision=args.revision, sourceOid=oid,
                            transition=transition, ledgerOwner=args.ledger_owner, databaseBytes=size, databaseACL=acl,
                            owner=owner, roles=names, security=fingerprint, inventory=data,
                            archiveSha256=digest(archive), archiveBytes=os.fstat(archive.fileno()).st_size)
            if args.expect_renewal:
                manifest["renewalProfile"] = args.expect_renewal
        with (Path(tmp) / "manifest.json").open("x+b") as stream:
            stream.write(json.dumps(manifest, sort_keys=True).encode())
            stream.flush()
            os.fsync(stream.fileno())
            pin = digest(stream)
        conn.rollback()
        os.rename(tmp, target)
    return {"transferSha256": pin, "pinConfirmed": False,
            "archiveBytes": manifest["archiveBytes"], "roles": len(names), "revision": args.revision}


@contextmanager
def isolated(image, size):
    require(re.fullmatch(r"sha256:[0-9a-f]{64}", image), "local image ID")
    name = "pc3-restore-" + uuid4().hex
    with tempfile.TemporaryDirectory(dir="/tmp") as root:
        socket = Path(root) / "socket"
        socket.mkdir()
        socket.chmod(0o777)  # parent 0700; container postgres owns a different uid
        args = ["docker", "run", "--pull=never", "--network=none", "--name", name,
                "--mount", f"type=bind,src={socket},dst=/socket", "-d",
                "--mount", f"type=volume,src={name},dst=/var/lib/postgresql/data",
                "-e", "POSTGRES_HOST_AUTH_METHOD=trust", image,
                "-c", "listen_addresses=", "-c", "unix_socket_directories=/var/run/postgresql,/socket"]
        try:
            cid = run(*args).stdout.decode().strip()
            require(run("docker", "inspect", "-f", "{{.HostConfig.NetworkMode}}", cid)
                    .stdout.strip() == b"none", "network")
            env = dict(clean_env(), PGHOST=str(socket), PGDATABASE="postgres",
                       PGUSER="postgres", PGPORT="5432", PGCONNECT_TIMEOUT="3")
            for _ in range(150):
                # initdb starts a temporary server using this same socket. Only
                # accept the final postgres process after the entrypoint exec.
                if ((socket / ".s.PGSQL.5432").exists()
                        and run("docker", "exec", cid, "cat", "/proc/1/comm").stdout.strip() == b"postgres"):
                    try:
                        with psycopg.connect(host=str(socket), user="postgres", dbname="postgres",
                                             port=5432, connect_timeout=3, autocommit=True) as c:
                            require(c.info.server_version // 10000 == 16
                                    and c.execute("SHOW listen_addresses").fetchone() == ("",), "target")
                            break
                    except psycopg.OperationalError:
                        pass
                time.sleep(.2)
            else:
                raise ValueError("target startup")
            space = run("docker", "exec", cid, "df", "-Pk", "/var/lib/postgresql/data")
            require(int(space.stdout.splitlines()[-1].split()[3]) * 1024 >= size * 2 + MARGIN, "target space")
            yield env
        finally:
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            try:
                run("docker", "rm", "-fv", name)
            finally:
                run("docker", "volume", "rm", "-f", name)
            require(not run("docker", "volume", "ls", "-q", "--filter", "name=" + name).stdout.strip(), "volume cleanup")
            require(not run("docker", "ps", "-aq", "--filter", "name=^/" + name + "$").stdout.strip(), "cleanup")


def connect(env):
    return psycopg.connect(host=env["PGHOST"], user="postgres", port=5432,
                            dbname=env["PGDATABASE"], autocommit=True, connect_timeout=5)


def restore_acl(conn, acl):
    conn.execute("REVOKE ALL ON DATABASE pc3_verify FROM PUBLIC, postgres")
    for _, name, privilege, option in acl:
        role = sql.SQL("PUBLIC") if name == "PUBLIC" else sql.Identifier(name)
        conn.execute(sql.SQL("GRANT {} ON DATABASE pc3_verify TO {} {}").format(
            sql.SQL(privilege), role, sql.SQL("WITH GRANT OPTION" if option else "")))
    require(sorted(db_acl(conn)) == sorted(acl), "acl mismatch")


def check_base_renewal(conn, revision=REVISIONS[-1]):
    """A pre-ledger backup has no writer, transition schema, approvals or closures."""
    require(conn.execute("SELECT to_regnamespace('sv_transition') IS NULL").fetchone() == (True,),
            "unexpected transition schema")
    findings = rebind.profile_audit.audit_declared(conn, "base", archive=rebind.policy_archive(revision))
    require(not any(item["problems"] for item in findings), "base profile mismatch")
    require(conn.execute("""SELECT p.prosrc,p.proconfig FROM pg_proc p JOIN pg_language l ON l.oid=p.prolang
        WHERE p.oid=to_regprocedure('inv.renewal_departure_immutable()') AND NOT p.prosecdef
        AND p.prorettype='trigger'::regtype AND l.lanname='plpgsql' AND p.proowner='postgres'::regrole
        AND NOT EXISTS (SELECT FROM aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a
                        WHERE a.grantee<>p.proowner)""").fetchone() ==
        ("\n      BEGIN RAISE EXCEPTION 'immutable renewal evidence'; END ", ["search_path=pg_catalog, pg_temp"]),
        "immutable function differs")
    for table in ("inv.renewal_departures","inv.renewal_departure_closures"):
        require(conn.execute("""SELECT c.relrowsecurity AND c.relforcerowsecurity
            AND c.relowner='postgres'::regrole AND c.relkind='r' AND NOT row_security_active(c.oid)
            AND NOT EXISTS (SELECT FROM aclexplode(coalesce(c.relacl,acldefault('r',c.relowner))) a
                            WHERE a.grantee<>c.relowner)
            AND NOT EXISTS (SELECT FROM pg_attribute WHERE attrelid=c.oid AND attacl IS NOT NULL)
            AND (SELECT count(*) FROM pg_policy WHERE polrelid=c.oid)=1
            AND EXISTS (SELECT FROM pg_policy WHERE polrelid=c.oid AND polname='tenant_isolation'
                      AND polcmd='*' AND polroles='{0}' AND polpermissive
                      AND pg_get_expr(polqual,c.oid)=pg_get_expr(polwithcheck,c.oid)
                      AND pg_get_expr(polqual,c.oid)=%s)
            AND (SELECT count(*) FROM pg_trigger WHERE tgrelid=c.oid AND NOT tgisinternal)=%s
            AND EXISTS (SELECT FROM pg_trigger WHERE tgrelid=c.oid AND tgname='immutable'
                        AND tgtype=58 AND tgenabled='O' AND tgqual IS NULL AND tgattr=''::int2vector
                        AND tgfoid='inv.renewal_departure_immutable()'::regprocedure)
            FROM pg_class c WHERE c.oid=to_regclass(%s)""",
            ("(tenant = (NULLIF(current_setting('inv.tenant_id'::text, true), ''::text))::uuid)",
             2 if revision == rebind.REV91 and table == "inv.renewal_departures" else 1, table)
            ).fetchone() == (True,), "pre-ledger protections differ")
        if revision == rebind.REV91 and table == "inv.renewal_departures":
            # AFTER INSERT FOR EACH ROW, without a condition or a column list.
            require(conn.execute("""SELECT tgtype=5 AND tgenabled='O' AND tgqual IS NULL AND tgattr=''::int2vector
                AND tgfoid='inv.require_single_document_use()'::regprocedure AND NOT tgdeferrable
                FROM pg_trigger WHERE tgrelid=%s::regclass AND tgname='single_document_use'""", (table,)).fetchone()
                == (True,), "pre-ledger document guard differs")
        require(conn.execute("SELECT 1 FROM " + table + " LIMIT 1").fetchone() is None, "unexpected renewal evidence")


def check_renewal(conn, operator, expected, revision=REVISIONS[-1]):
    if expected == "no-ledger":
        return check_base_renewal(conn, revision)
    profile = rebind.profile_for(revision)
    if expected == "migration-only":
        return rebind.migration_only_profile(conn, profile, operator)
    require(expected == "extended", "0090 expectation required")
    rebind.extension_ready(conn, revision)
    return profile


def verify_transition(c, operator, manifest):
    """Verify the declared archive format again after rebinding, on a fresh transaction."""
    audit = rebind.profile_audit
    revision = manifest["revision"]
    require(revision in REVISIONS[1:] and c.autocommit, "transition revision")
    legacy = revision == "0089_project_authority"
    rebind._rebind(c, operator, expected=revision)
    with c.transaction():
        require(c.execute("SELECT version_num FROM public.alembic_version").fetchall()
                == [(revision,)], "rebound revision mismatch")
        profile = (rebind.earlier_profile(audit.archived_profile()) if legacy else
                   check_renewal(c, operator, manifest.get("renewalProfile"), revision))
        findings = audit.audit_declared(c, "transition", operator=operator, profile=profile,
                                       archive=rebind.policy_archive(revision))
        require(not any(item["problems"] for item in findings), "rebound profile mismatch")
        require(inventory(c) == manifest["inventory"], "rebound data mismatch")
        require(content_digest(c, manifest["inventory"]) == manifest["contentSha256"], "rebound content mismatch")


def restore(args):
    # libpq also reads environment variables when connection arguments are
    # explicit (in particular PGHOSTADDR and PGSERVICE). Never inherit a source.
    for key in list(os.environ):
        if key.startswith("PG"):
            del os.environ[key]
    path = private(args.directory)
    with opened(path / "manifest.json") as stream:
        raw = stream.read()
        require(hashlib.sha256(raw).hexdigest() == args.manifest_sha256, "manifest pin")
        m = json.loads(raw)
    require(m["format"] == "pc3-pg16-v1" and m["owner"] == "postgres"
            and args.ledger_owner == m["ledgerOwner"], "manifest")
    if args.restore_report:
        require(m["approval"] and m["transition"], "first record scope")
        private(args.restore_report.parent)
        require(not os.path.lexists(args.restore_report), "report exists")
    oid = m["sourceOid"]
    operator = args.ledger_owner if m["transition"] else None
    require(m.get("renewalProfile") == args.expect_renewal, "renewal expectation mismatch")
    roles = role_plan(m["revision"], oid, operator, m["roles"], expected=args.expect_renewal)
    add_db_operator(roles, args.ledger_owner, m["databaseACL"])
    acl_plan(m["databaseACL"], roles, args.ledger_owner)
    check_space(path.parent, m["archiveBytes"])
    with opened(path / "snapshot.dump") as original, tempfile.TemporaryFile(dir=path.parent) as archive:
        require(os.fstat(original.fileno()).st_size == m["archiveBytes"], "archive size")
        shutil.copyfileobj(original, archive)
        require(digest(archive) == m["archiveSha256"], "archive pin")
        require(security(archive) == (m["roles"], m["security"]), "security inventory")
        with isolated(args.image, m["databaseBytes"]) as env:
            with connect(env) as c:
                with c.transaction():
                    prepare(c, roles)
                create_database(c, m["properties"])
            env["PGDATABASE"] = "pc3_verify"
            if operator:
                with connect(env) as c:
                    rebind.prepare_archive_roles(c, oid)
            archive.seek(0)
            run("pg_restore", "-w", "--single-transaction", "--exit-on-error", "-d", "pc3_verify",
                env=env, stdin=archive)
            with connect(env) as c:
                require(database_properties(c) == m["properties"], "database properties mismatch")
                require(c.execute("SELECT version_num FROM public.alembic_version").fetchall()
                        == [(m["revision"],)], "revision mismatch")
                with c.transaction():
                    restore_acl(c, m["databaseACL"])
                    if args.expect_renewal == "no-ledger":
                        check_base_renewal(c, m["revision"])
                require(inventory(c) == m["inventory"], "data mismatch")
                with c.transaction():
                    require(content_digest(c, m["inventory"]) == m["contentSha256"], "content mismatch")
            with tempfile.TemporaryFile(dir=path.parent) as schema:
                run("pg_dump", "-w", "-Fc", "--schema-only", env=env, stdout=schema)
                require(security(schema) == (m["roles"], m["security"]), "restored security mismatch")
            if operator:
                with connect(env) as c:
                    verify_transition(c, operator, m)
    if args.restore_report:
        write_report(args.restore_report, m)
    return dict(restoredAt=datetime.now(timezone.utc).isoformat(), pinConfirmed=True, contentMatched=True,
                databasePropertiesMatched=True, settingsAndLimitRecordedOnly=True,
                revision=m["revision"], roles=len(m["roles"]), rebind=bool(operator),
                tables=len(m["inventory"]["tables"]), sequences=len(m["inventory"]["sequences"]),
                manifestSha256=args.manifest_sha256, archiveSha256=m["archiveSha256"],
                ownerAclMatched=True, rowCountsMatched=True, writeFreezeVerified=False, sequencesMatched=True,
                network="none", removed=True, pitr=False)


def terminate(signum, frame):
    raise InterruptedError("terminated")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(required=True)
    for name, fn in (("backup", backup), ("restore", restore)):
        p = commands.add_parser(name, allow_abbrev=False)
        p.add_argument("--directory", required=True, type=Path)
        p.add_argument("--ledger-owner")
        p.add_argument("--expect-renewal", choices=("no-ledger", "migration-only", "extended"))
        p.set_defaults(fn=fn)
        if name == "backup":
            p.add_argument("--approval", type=Path)
            p.add_argument("--signature", type=Path)
            p.add_argument("--revision", choices=REVISIONS, required=True)
        else:
            p.add_argument("--restore-report", type=Path)
            p.add_argument("--image", required=True)
            p.add_argument("--manifest-sha256", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    signal.signal(signal.SIGTERM, terminate)
    try:
        for cmd in ("pg_dump", "pg_restore"):
            require(b" 16." in run(cmd, "--version").stdout, "PG16 tools")
        print(json.dumps(args.fn(args)))
        return 0
    except Refused as error:
        print(f"Stopped: {error}", file=sys.stderr)
    except UnknownRoles as error:
        print("Unlisted roles: " + json.dumps(error.names), file=sys.stderr)
    except Exception as error:
        import traceback
        frames = traceback.extract_tb(error.__traceback__)
        line = next((f for f in reversed(frames) if f.filename == __file__ and f.name not in ("require", "run")), frames[-1])
        print(f"Stopped: {type(error).__name__} {line.name}:{line.lineno} "
              f"{getattr(error, 'sqlstate', None)}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
