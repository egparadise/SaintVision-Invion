"""Compare PostgreSQL catalogs after fresh and existing-database installations."""
import hashlib
import os
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from pg_full_schema import migrate, upgrade


def delivery_catalog(dsn):
    with psycopg.connect(dsn) as db:
        return (
            db.execute("SELECT pg_get_functiondef('inv.guard_delivery()'::regprocedure)").fetchone()[0],
            db.execute("SELECT pg_get_indexdef('inv.execution_delivery_pending'::regclass)").fetchone()[0],
            db.execute("""SELECT conname,pg_get_constraintdef(oid) FROM pg_constraint
                          WHERE conrelid='inv.execution_deliveries'::regclass ORDER BY conname""").fetchall(),
            db.execute("""SELECT p.proowner::regrole::text,p.proacl::text,p.prosecdef,p.proconfig
                          FROM pg_proc p WHERE p.oid='inv.guard_delivery()'::regprocedure""").fetchone(),
            db.execute("""SELECT relname,relowner::regrole::text,relacl::text,relrowsecurity,relforcerowsecurity
                          FROM pg_class WHERE oid IN ('inv.execution_deliveries'::regclass,
                          'inv.execution_delivery_pending'::regclass) ORDER BY relname""").fetchall(),
            db.execute("""SELECT tgname,tgenabled,pg_get_triggerdef(oid) FROM pg_trigger
                          WHERE tgrelid='inv.execution_deliveries'::regclass AND NOT tgisinternal
                          ORDER BY tgname""").fetchall(),
            db.execute("""SELECT c.relname,c.relowner::regrole::text,c.relacl::text,
                                 seqtypid::regtype::text,seqstart,seqincrement,seqmax,seqmin,seqcache,seqcycle
                          FROM pg_sequence s JOIN pg_class c ON c.oid=s.seqrelid
                          WHERE c.relnamespace='inv'::regnamespace ORDER BY c.relname""").fetchall(),
        )


def test_upgrade_matches_fresh_install():
    assert os.environ["WITHDRAWAL_DISPOSABLE"] == "1"
    root = Path(__file__).resolve().parents[1]
    historical = root / "services/control-plane/src/inv/migrations/0007_delivery_queue.sql"
    assert hashlib.sha256(historical.read_bytes().replace(b"\r\n", b"\n")).hexdigest() == "edce4a49c83c40478921f86bff0cb6760639e4e03f8b45b8bb1f2989bcf2e2dd"
    admin = os.environ["TRANSITION_FIXTURE_DSN"]
    actual = []
    for existing in (True, False):
        name = "fixture_migration_" + uuid4().hex
        with psycopg.connect(admin, autocommit=True) as db:
            db.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
        dsn = make_conninfo(admin, dbname=name)
        try:
            if existing:
                upgrade(dsn, "0073_failure_evidence")
                previous = delivery_catalog(dsn)
                assert "withdrawn" not in previous[0]
            upgrade(dsn, "0074_device_withdrawal")
            actual.append(delivery_catalog(dsn))
            if existing:
                migrate(dsn, "downgrade", "0073_failure_evidence")
                assert delivery_catalog(dsn) == previous
                upgrade(dsn, "0074_device_withdrawal")
                assert delivery_catalog(dsn) == actual[-1]
        finally:
            with psycopg.connect(admin, autocommit=True) as db:
                db.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))
    assert actual[0] == actual[1]
    guard, index, constraints = actual[0][:3]
    assert "withdrawn" in guard and "uncertain" in index and "queued" in index
    assert "withdrawal_install_required" in dict(constraints)
