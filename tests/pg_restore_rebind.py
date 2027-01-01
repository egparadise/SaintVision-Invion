"""Exercise the installer against real archives on two explicitly disposable PG16 clusters."""

import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from install_transition_guards import install
from node_restore_rebind import acl, prepare_archive_roles, rebind
from pg_full_schema import upgrade


def named_after(oid, rights):
    """The overlap routines are granted by their own per-database owner; compare it without the OID."""
    suffix = "_" + str(oid)
    return {(*row[:6], row[6].removesuffix(suffix)) for row in rights}


def test_restored_owners_and_atomic_refusal():
    primary = os.environ["REBIND_FIXTURE_PRIMARY"]
    secondary = os.environ["REBIND_FIXTURE_SECONDARY"]
    tag = uuid4().hex[:10]
    operator = "fixture_rebind_" + tag

    def database(server, suffix, *, closed=True):
        name = "fixture_rebind_" + tag + suffix
        with psycopg.connect(server, autocommit=True) as c:
            c.execute(
                sql.SQL("CREATE DATABASE {} CONNECTION LIMIT {}").format(
                    sql.Identifier(name), sql.Literal(0 if closed else -1)
                )
            )
        return make_conninfo(server, dbname=name)

    def run_restore(dsn):
        subprocess.run(
            ["pg_restore", "--exit-on-error", "--dbname", dsn], input=archive, check=True
        )

    with psycopg.connect(primary) as a, psycopg.connect(secondary) as b:
        assert (
            a.execute("SELECT system_identifier FROM pg_control_system()").fetchone()
            != b.execute("SELECT system_identifier FROM pg_control_system()").fetchone()
        )

    source = database(primary, "_source", closed=False)
    upgrade(source)
    with psycopg.connect(source, autocommit=True) as c:
        c.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT").format(sql.Identifier(operator)))
        c.execute(
            sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(
                sql.Identifier(c.info.dbname), sql.Identifier(operator)
            )
        )
        install(c, operator)
        source_oid = c.execute(
            "SELECT oid FROM pg_database WHERE datname=current_database()"
        ).fetchone()[0]
        source_owner = "sv_kill_proof_" + str(source_oid)
        initial_acl = acl(c, source_owner)
        overlap = "sv_overlap_operator_" + str(source_oid)
        reader = "sv_cutover_read_" + str(source_oid)
        original_overlap = named_after(source_oid, acl(c, overlap))
        assert original_overlap

    # Provision the independent cluster's normal, global product roles. No
    # source-OID roles are imported or assumed to exist on this cluster.
    upgrade(database(secondary, "_roles"))
    with psycopg.connect(secondary, autocommit=True) as c:
        c.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT").format(sql.Identifier(operator)))
        for name in ("sv_transition_registration_reader", "sv_withdrawal_guard_owner", "sv_founding_target_reader"):
            if not c.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (name,)).fetchone():
                c.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOINHERIT").format(sql.Identifier(name)))
        assert not c.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (source_owner,)).fetchone()
    archive = subprocess.check_output(["pg_dump", "-Fc", source])
    for server in (primary, secondary):
        target = database(server, "_restored")
        with psycopg.connect(target, autocommit=True) as c:
            prepare_archive_roles(c, source_oid, overlap=True)
        run_restore(target)
        with psycopg.connect(target, autocommit=True) as c:
            oid = rebind(c, operator)
            assert oid != source_oid
            assert rebind(c, operator) == oid
            assert not acl(c, source_owner)
            assert not acl(c, overlap)
            assert named_after(oid, acl(c, "sv_overlap_operator_" + str(oid))) == original_overlap
            assert acl(c, "sv_kill_proof_" + str(oid)) == initial_acl
    with psycopg.connect(source) as c:
        assert acl(c, source_owner) == initial_acl

    # Each mutation is made to its own disposable restored copy. The failed
    # rebind must leave both the catalog and every source privilege intact.
    for suffix, mutation in (
        ("body", None),
        ("reader_acl", sql.SQL("GRANT UPDATE ON inv.nodes TO {}").format(sql.Identifier(reader))),
        ("reader_attributes", sql.SQL("ALTER ROLE {} INHERIT").format(sql.Identifier(reader))),
        ("acl", "GRANT EXECUTE ON FUNCTION sv_transition.approved_kill(uuid,uuid) TO PUBLIC"),
        ("owner", "ALTER FUNCTION sv_transition.approved_kill(uuid,uuid) OWNER TO CURRENT_USER"),
    ):
        server = secondary if suffix == "reader_attributes" else primary
        target = database(server, "_" + suffix)
        if server == secondary:
            with psycopg.connect(target, autocommit=True) as c:
                prepare_archive_roles(c, source_oid, overlap=True)
        run_restore(target)
        with psycopg.connect(target, autocommit=True) as c:
            if suffix == "body":
                definition = c.execute(
                    "SELECT pg_get_functiondef('sv_transition.approved_kill(uuid,uuid)'::regprocedure)"
                ).fetchone()[0]
                opener = definition.index("$function$") + len("$function$")
                mutation = definition[:opener] + "\n/* changed archive */\n" + definition[opener:]
            c.execute(mutation)
            oid = c.execute(
                "SELECT oid FROM pg_database WHERE datname=current_database()"
            ).fetchone()[0]
            before = acl(c, source_owner)
            with pytest.raises(ValueError):
                rebind(c, operator)
            assert acl(c, source_owner) == before
            assert not c.execute(
                "SELECT 1 FROM pg_roles WHERE rolname=%s", ("sv_kill_proof_" + str(oid),)
            ).fetchone()
