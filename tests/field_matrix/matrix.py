"""Offline integration matrix. Only an ephemeral hosted CI cluster is supported."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from uuid import uuid4
import psycopg
from psycopg import sql
from pg_full_schema import upgrade
import precheck

root = Path.cwd()
assert os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
assert os.environ.get("GITHUB_REF") == "refs/heads/ci/codex/field-profile11"
assert not any(k.startswith("PG") for k in os.environ)
os.umask(0o077)
pc = precheck.installed(root)
port = 54961
dsn = f"postgresql://postgres@127.0.0.1:{port}/postgres"
identifier = sql.Identifier
mode = sys.argv[1]
owner, other, sample, extra = ["z"+uuid4().hex for _ in range(4)]
count = 0


def snapshot(c):
    return [c.execute(q).fetchall() for q in (
        "SELECT oid,datacl FROM pg_database ORDER BY oid",
        "SELECT oid,relacl FROM pg_class ORDER BY oid",
        "SELECT * FROM pg_shdepend ORDER BY 1,2,3,4,5,6,7",
        "SELECT * FROM pg_roles ORDER BY oid",
        "SELECT * FROM pg_auth_members ORDER BY 1,2,3")]


def exercise(code, kind, state=mode):
    global count
    before = snapshot(c)
    folder = base / str(count)
    folder.mkdir()
    run = subprocess.run([sys.executable, "-I", "-B", str(Path(__file__).with_name("precheck.py")), state],
        env=dict(os.environ, CHECK_OUTPUT=str(folder), RESTORE_TOOLS_DIR=str(root),
                 CHECK_SETTINGS=str(settings), APPROVED_SOURCE_FILE=str(approved)),
        capture_output=True, timeout=40)
    assert before == snapshot(c)
    assert run.returncode == code and not run.stderr
    size = int(kind in ("objects", "database"))
    assert run.stdout == f"{('MATCH','MISMATCH','UNKNOWN')[code]} {kind} {size}\n".encode()
    if size:
        details = folder/"details.json"
        assert details.stat().st_mode & 0o777 == 0o600
        assert json.loads(details.read_bytes()) == dict(kind=kind, names=[sample])
    else:
        assert not list(folder.iterdir())
    count += 1


with tempfile.TemporaryDirectory() as tmp:
    base = Path(tmp)
    services, passwords, settings, approved = [base / n for n in ("a","b","c","d")]
    services.write_text(f"[{other}]\nhost=127.0.0.1\nport={port}\nuser=postgres\ndbname=postgres\n")
    passwords.touch()
    settings.write_text(json.dumps(dict(service=other,expected=other,operator=owner,
                                        services=str(services),passwords=str(passwords))))
    with psycopg.connect(dsn, autocommit=True) as c:
        assert c.info.server_version // 10000 == 16
        assert c.execute("SHOW data_directory").fetchone() == (os.environ["LAB_ROOT"],)
        system, oid = c.execute("SELECT system_identifier::text,oid FROM pg_control_system(),pg_database "
                                "WHERE datname=current_database()").fetchone()
        approved.write_text(f"{system}\n{oid}\n")
        first = {"0074":0, "0090":2, "migration-only":1, "extended":2}[mode]
        upgrade(dsn, pc.REVISIONS[first])
        for who in (owner, sample):
            c.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT").format(identifier(who)))
        c.execute(sql.SQL("GRANT CREATE ON DATABASE postgres TO {}").format(identifier(owner)))
        if mode in ("migration-only","extended"):
            for action in ("install","sync-reader"):
                subprocess.run([sys.executable,"tools/install_transition_guards.py",action,
                                "--ledger-owner",owner], check=True, capture_output=True,
                               env=dict(os.environ, PGSERVICE=other,PGSERVICEFILE=str(services)))
            if mode == "migration-only":
                upgrade(dsn, pc.REVISIONS[2])
        # Establish a second isolated namespace for cross-catalogue comparisons.
        c.execute(sql.SQL("CREATE DATABASE {}").format(identifier(extra)))
        c.execute("CREATE TABLE public.fixture(i integer)")
        exercise(0, "checked")
        exercise(1, "profile", "0074" if mode != "0074" else "0090")
        approved.write_text(f"{system}\n{oid+1}\n")
        exercise(2, "unconfirmed")
        approved.write_text(f"{system}\n{oid}\n")
        with psycopg.connect(dsn, dbname=extra, autocommit=True) as side:
            side.execute("CREATE TABLE public.fixture(i integer)")
            for db, target, permission, expected in (
                    (side,"TABLE public.fixture","SELECT","checked"),
                    (c,"TABLE public.fixture","SELECT","objects"),
                    (c,"DATABASE postgres","TEMPORARY","database")):
                for action in ("GRANT","REVOKE"):
                    stmt = f"{action} {permission} ON {target} {'TO' if action=='GRANT' else 'FROM'} {{}}"
                    db.execute(sql.SQL(stmt).format(identifier(sample)))
                    if action == "GRANT":
                        exercise(int(expected!="checked"),expected)
        if mode in ("extended","migration-only"):
            login = pc.rebind.role_names(oid,pc.rebind.PREFIXES)[0]
            c.execute(sql.SQL("ALTER ROLE {} LOGIN").format(identifier(login)))
            c.execute(sql.SQL("GRANT SELECT ON public.fixture TO {}").format(identifier(login)))
            exercise(0,"checked")
            c.execute(sql.SQL("REVOKE SELECT ON public.fixture FROM {}").format(identifier(login)))
            c.execute(sql.SQL("ALTER ROLE {} NOLOGIN").format(identifier(login)))
            exercise(0,"checked")
        real = pc.db_acl
        verified = []
        def probe(db):
            try:
                with db.transaction():
                    db.execute("INSERT INTO public.fixture VALUES (1)")
            except psycopg.errors.ReadOnlySqlTransaction:
                verified.append(True)
            return real(db)
        pc.db_acl = probe
        with psycopg.connect(dsn) as db:
            assert precheck.inspect(pc,db,mode,owner,system,oid)==(0,"checked",[])
        assert verified == [True] and c.execute("SELECT count(*) FROM public.fixture").fetchone()==(0,)
        print("PASS", count, "cases and read-only check")
