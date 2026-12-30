"""Run the pinned transition installer in both installation orders."""
import os
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
import pytest

from install_transition_guards import install
from pg_full_schema import upgrade

pytestmark = pytest.mark.postgres


@pytest.mark.parametrize("first", ["0085_stored_model_measurement", "0087_business_node_links"])
def test_actual_optional_install(first):
    admin = os.environ.get("INV_TEST_ADMIN_DSN")
    if not admin:
        pytest.skip("requires disposable PostgreSQL")
    name, owner = "inv_links_"+uuid4().hex, "ledger_"+uuid4().hex
    dsn = make_conninfo(admin, dbname=name)
    with psycopg.connect(admin, autocommit=True) as root:
        root.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            root.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOINHERIT").format(sql.Identifier(owner)))
            root.execute(sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(
                sql.Identifier(name), sql.Identifier(owner)))
            upgrade(dsn, first)
            with psycopg.connect(dsn, autocommit=True) as c:
                install(c,owner)
                if first.startswith("0085"):
                    assert c.execute("SELECT to_regprocedure('public.link_observed_node(uuid,text)')").fetchone() == (None,)
                    upgrade(dsn,"0087_business_node_links")
                before = c.execute("SELECT oid FROM pg_namespace WHERE nspname='sv_transition'").fetchone()
                assert before
                assert not c.execute("SELECT has_database_privilege(%s,current_database(),'CREATE')", (owner,)).fetchone()[0]
                with pytest.raises(ValueError, match="restricted ledger owner or its privileges differ"):
                    install(c,owner)
                assert c.execute("SELECT oid FROM pg_namespace WHERE nspname='sv_transition'").fetchone() == before
                c.execute("SET ROLE inv_business_fleet_owner")
                for table, columns in (
                    ("operations","operation,scope,phase"),
                    ("closed_node_steps","operation,node_id,certificate_sha256,channel_version"),
                    ("membership_withdrawals","tenant,epoch,removed_node,authorization_id"),
                    ("replacement_enrollments","withdrawal_id,grant_id,node_id,certificate"),
                    ("replacement_readiness","grant_id,authenticated_at,floor_sha"),
                ):
                    c.execute(f"SELECT {columns} FROM sv_transition.{table} LIMIT 0")
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    c.execute("DELETE FROM sv_transition.operations WHERE false")
        finally:
            root.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))
            root.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(owner)))
