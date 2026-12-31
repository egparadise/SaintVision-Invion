"""Dedicated loopback PG16, pre-migrated 0074 test database. Never use a field service."""
import os
import signal
import time
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

import psycopg

if not sys.flags.isolated or not sys.dont_write_bytecode or os.getenv("DISPOSABLE_OWNER_TEST") != "owner10":
    raise SystemExit("disposable test only")
root = Path(os.environ["RESTORE_TOOLS_DIR"]).resolve(strict=True)
here = Path(__file__).resolve().parent
sys.path.insert(0, str(root / "tools"))
import pc3_restore as pc

port = int(os.environ["FIXTURE_PORT"])
if not 49152 <= port <= 65535:
    raise SystemExit("test port required")
for key in list(os.environ):
    if key.startswith("PG"):
        del os.environ[key]


class Accepted(Exception):
    pass


def oracle(op):
    # Use real private directory checks and inventory. Stop before pg_dump.
    args = SimpleNamespace(directory=base / "unused", revision="0074_device_withdrawal",
                           ledger_owner=op or None, approval=None, signature=None, expect_renewal=None)
    def before_dump(command, *args, **kwargs):
        assert command == "pg_dump"
        raise Accepted

    with patch.object(pc, "run", side_effect=before_dump):
        try:
            pc.backup(args)
        except Accepted:
            if large:
                try:
                    pc.content_digest(c, {"tables": []})
                except pc.Refused as exc:
                    assert str(exc) == "unsupported large objects"
                    return 1
                raise AssertionError
            return 0
        except (pc.Refused, pc.UnknownRoles) as exc:
            if foreign:
                assert str(exc) == "foreign table"
            return 1
        except TypeError:
            if not options:
                raise
            assert "non-iterable NoneType" in str(sys.exc_info()[1])
            return 2
    raise AssertionError


large = foreign = options = False


def test(case, expected, op="", service="postgres", approved="postgres", reference=True, **kw):
    if reference:
        assert oracle(op) == expected, case
    env = dict(os.environ, PGSERVICE=service, EXPECTED_SOURCE_PGSERVICE=approved, LEDGER_OWNER_ROLE=op)
    env.update(kw)
    r = subprocess.run([sys.executable, "-I", "-B", str(here / "precheck.py")],
                       capture_output=True, env=env, timeout=35)
    assert r.returncode == expected and not r.stderr and r.stdout.splitlines() == [
        (b"MATCH", b"MISMATCH", b"UNKNOWN")[expected]], (case, r.returncode)
    print(case, expected, "backup-agrees" if reference else "guard", flush=True)


with tempfile.TemporaryDirectory() as tmp:
    base = Path(tmp)
    service_file = base / "services.conf"
    service_file.write_text("".join(f"[{u}]\nhost=127.0.0.1\nport={port}\nuser={u}\n"
                                    "dbname=owner10\nconnect_timeout=5\n"
                                    for u in ("postgres", "limited10", "unseen10")))
    os.environ.update(PGSERVICEFILE=str(service_file), PGSERVICE="postgres")
    with psycopg.connect("", autocommit=True) as c:
        q = c.execute
        assert q("SELECT current_database(),host(inet_server_addr())").fetchone() == ("owner10","127.0.0.1")
        assert q("SELECT version_num FROM public.alembic_version").fetchall() == [(pc.REVISIONS[0],)]
        identity = base / "approved"
        os.environ["APPROVED_SOURCE_FILE"] = str(identity)
        system, oid = q("SELECT system_identifier,oid FROM pg_control_system(),pg_database "
                        "WHERE datname=current_database()").fetchone()
        def approve(server, database):
            identity.write_text(f"{server}\n{database}\n")
            identity.chmod(0o600)
        approve(system, oid)
        for name in ["other10", "rogue10", "extra10", "limited10", "inv_lan_runtime"]:
            if not q("SELECT 1 FROM pg_roles WHERE rolname=%s", (name,)).fetchone():
                q(f"CREATE ROLE {name} " + ("LOGIN" if name == "limited10" else "NOLOGIN"))
        q("CREATE TABLE IF NOT EXISTS public.probe10(x int)")

        def case(label, sql, undo, expected=1, op=""):
            q(sql)
            try:
                test(label, expected, op)
            finally:
                q(undo)

        test("T1", 0)
        base.chmod(0o755)
        try:
            assert oracle(None) == 1
        finally:
            base.chmod(0o700)
        print("public-directory-refused", flush=True)
        test("no-identity", 2, reference=False, APPROVED_SOURCE_FILE="")
        identity.chmod(0o644)
        test("public-identity", 2, reference=False)
        approve(system, oid)
        identity.write_text("invalid")
        identity.chmod(0o600)
        test("malformed-identity", 2, reference=False)
        approve(system, oid)
        alias = base / "alias"
        alias.symlink_to(identity)
        test("linked-identity", 2, reference=False, APPROVED_SOURCE_FILE=str(alias))
        approve(system + 1, oid)
        test("other-server", 2, reference=False)
        approve(system, oid + 1)
        test("other-db", 2, reference=False)
        approve(system, oid)
        test("ambient-pg", 2, reference=False, PGDATABASE="owner10")
        passwd = base / "private-warning-path"
        passwd.touch(mode=0o644)
        passwd.chmod(0o644)
        native = subprocess.run([sys.executable, "-I", "-B", "-c",
                                 "import psycopg; psycopg.connect('').close()"],
                                env=dict(os.environ, PGPASSFILE=str(passwd)), capture_output=True, timeout=12)
        assert native.returncode == 0 and passwd.name.encode() in native.stderr
        test("native-warning", 0, reference=False, PGPASSFILE=str(passwd))
        original = service_file.read_text()
        options = True
        try:
            service_file.write_text(original.replace("[postgres]", "[postgres]\noptions=-c role=limited10"))
            test("service-role", 2)
        finally:
            service_file.write_text(original)
            options = False
        large = True
        lo = q("SELECT lo_create(0)").fetchone()[0]
        try:
            test("large-object", 1)
        finally:
            q("SELECT lo_unlink(%s)", (lo,))
            large = False
        foreign = True
        q("CREATE FOREIGN DATA WRAPPER fw10 NO HANDLER")
        try:
            q("CREATE SERVER srv10 FOREIGN DATA WRAPPER fw10")
            q("CREATE FOREIGN TABLE public.ft10(x int) SERVER srv10")
            test("foreign-table", 1)
        finally:
            q("DROP FOREIGN DATA WRAPPER fw10 CASCADE")
            foreign = False
        case("T2", "ALTER DATABASE owner10 OWNER TO other10", "ALTER DATABASE owner10 OWNER TO postgres")
        case("T3", "ALTER TABLE public.probe10 OWNER TO rogue10", "ALTER TABLE public.probe10 OWNER TO postgres")
        case("T4-table", "GRANT SELECT ON public.probe10 TO extra10", "REVOKE SELECT ON public.probe10 FROM extra10")
        case("T4-db", "GRANT CONNECT ON DATABASE owner10 TO extra10", "REVOKE CONNECT ON DATABASE owner10 FROM extra10")
        test("T5-empty", 2, service="", reference=False)
        test("T5-other", 2, service="limited10", reference=False)
        case("known-table-owner", "ALTER TABLE public.probe10 OWNER TO inv_app",
             "ALTER TABLE public.probe10 OWNER TO postgres", 0)
        case("operator-object", "GRANT SELECT ON public.probe10 TO extra10",
             "REVOKE SELECT ON public.probe10 FROM extra10", 1, "extra10")
        case("operator-db", "GRANT CONNECT ON DATABASE owner10 TO extra10",
             "REVOKE CONNECT ON DATABASE owner10 FROM extra10", 0, "extra10")
        case("pilot-db-only", "GRANT CONNECT ON DATABASE owner10 TO inv_lan_runtime",
             "REVOKE CONNECT ON DATABASE owner10 FROM inv_lan_runtime")
        case("wrong-revision", "UPDATE public.alembic_version SET version_num='0074_other'",
             "UPDATE public.alembic_version SET version_num='0074_device_withdrawal'")
        for user in ["limited10", "unseen10"]:
            test("restricted-or-unavailable", 2, service=user, approved=user, reference=False)
        test("wrong-root", 2, reference=False, RESTORE_TOOLS_DIR=str(base))
        import shutil
        bad = base / "bad"
        shutil.copytree(root / "tools", bad / "tools")
        shutil.copytree(root / "migrations", bad / "migrations")
        target = bad / "tools" / "restore_roles.py"
        target.write_bytes(target.read_bytes() + b"\n")
        test("pin-mismatch", 2, reference=False, RESTORE_TOOLS_DIR=str(bad))
        with c.transaction():
            q("LOCK TABLE public.alembic_version IN ACCESS EXCLUSIVE MODE")
            test("lock-timeout", 2, reference=False)
            env = dict(os.environ, EXPECTED_SOURCE_PGSERVICE="postgres")
            with subprocess.Popen([sys.executable, "-I", "-B", str(here / "precheck.py")],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env) as child:
                for _ in range(200):
                    if q("SELECT EXISTS (SELECT FROM pg_locks WHERE NOT granted AND "
                         "relation='public.alembic_version'::regclass)").fetchone()[0]:
                        break
                    time.sleep(0.01)
                else:
                    raise AssertionError("interrupt window")
                child.send_signal(signal.SIGINT)
                out, err = child.communicate(timeout=8)
                assert child.returncode == 2 and out == b"UNKNOWN\n" and not err
            print("interrupt guarded")
