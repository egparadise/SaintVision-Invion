"""Every revision from 0075 on, taken up and back down one at a time on actual PostgreSQL.

The AC-11 rehearsal goes back over the whole tail at once, so two differences that cancel each
other out would not show there. Here each revision must leave exactly what it found. The catalog
queries are those of the rehearsal, with column, schema and trigger entries added.
"""

from __future__ import annotations

import os
import re

import psycopg
import pytest
from alembic import command
from alembic.config import Config

import tools.run_ac11_migration_rehearsal as rehearsal

pytestmark = pytest.mark.postgres

CHAIN = rehearsal.chain()
FIRST = next(i for i, item in enumerate(CHAIN) if item.revision.startswith("0075_"))
STEPS = {item.revision: CHAIN[i - 1].revision for i, item in enumerate(CHAIN) if i >= FIRST}

# These go back only while they hold no records. That is on purpose: the records are evidence.
# The databases here are empty, so their structure can be compared.
REFUSES_WITH_RECORDS = {
    "0075_long_running_executions",
    "0076_node_renewal_fence",
    "0077_operator_quarantine",
    "0078_renewal_stop_proof",
    "0081_storage_part_intents",
    "0083_model_deployment_approval",
    "0084_user_file_uploads",
    "0085_stored_model_measurement",
    "0087_business_node_links",
    "0088_account_only",
}
# 0079 keeps the safer function search paths when it goes back, and changes nothing else.
KEEPS_FUNCTIONS = {rehearsal.KEPT_HARDENING_REVISION}

MORE = {
    "columnGrants": """
        SELECT n.nspname,c.relname,a.attname,x.grantee::regrole::text,x.privilege_type,x.is_grantable
        FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace CROSS JOIN LATERAL aclexplode(a.attacl) x
        WHERE n.nspname IN ('public','inv') AND NOT a.attisdropped""",
    "schemaGrants": """
        SELECT n.nspname,x.grantee::regrole::text,x.privilege_type,x.is_grantable
        FROM pg_namespace n CROSS JOIN LATERAL aclexplode(n.nspacl) x
        WHERE n.nspname IN ('public','inv')""",
    "triggers": """
        SELECT n.nspname,c.relname,t.tgname,t.tgenabled,pg_get_triggerdef(t.oid)
        FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE NOT t.tgisinternal AND n.nspname IN ('public','inv')""",
}


@pytest.fixture(scope="module")
def database():
    admin = os.environ.get("INV_TEST_ADMIN_DSN")
    if not admin:
        pytest.skip("INV_TEST_ADMIN_DSN is absent; PostgreSQL tests not run")
    name = rehearsal._database_name("step")
    rehearsal._create_database(admin, name)
    try:
        yield admin, name
    finally:
        rehearsal._drop_database(admin, name)


def catalog(admin: str, name: str) -> dict[str, set[str]]:
    found = rehearsal.catalog_fingerprint(admin, name).sections
    with psycopg.connect(rehearsal._db_conninfo(admin, name)) as conn:
        for section, query in MORE.items():
            found[section] = conn.execute(query).fetchall()
    return {section: {repr(list(row)) for row in rows} for section, rows in found.items()}


def differences(before: dict[str, set[str]], after: dict[str, set[str]]) -> dict[str, dict]:
    return {
        section: {"lost": sorted(rows - after[section]), "left": sorted(after[section] - rows)}
        for section, rows in before.items()
        if rows != after[section]
    }


def test_the_revisions_that_refuse_to_drop_records_are_the_ones_named_here():
    found = set()
    for item in CHAIN[FIRST:]:
        assert not item.irreversible, f"{item.revision} cannot go back at all; compare it by restore"
        body = re.search(
            r"^def downgrade.*?(?=^\S|\Z)", item.path.read_text(encoding="utf-8"), re.M | re.S
        ).group(0)
        if "RAISE EXCEPTION" in body:
            found.add(item.revision)
    assert found == REFUSES_WITH_RECORDS


@pytest.mark.parametrize("revision", STEPS)
def test_one_revision_back_leaves_what_it_found(database, monkeypatch, revision):
    admin, name = database
    monkeypatch.setenv("INV_MIGRATION_DSN", rehearsal._sqlalchemy_url(admin, name))
    config = Config(str(rehearsal.ROOT / "alembic.ini"))
    # Any earlier test leaves the database at some revision; start from this one's parent.
    with psycopg.connect(rehearsal._db_conninfo(admin, name)) as conn:
        started = conn.execute("SELECT to_regclass('public.alembic_version')").fetchone()[0]
        current = started and conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
    order = [item.revision for item in CHAIN]
    parent = STEPS[revision]
    if current and order.index(current) > order.index(parent):
        command.downgrade(config, parent)
    else:
        command.upgrade(config, parent)

    before = catalog(admin, name)
    command.upgrade(config, revision)
    raised = catalog(admin, name)
    assert raised != before
    command.downgrade(config, parent)
    lowered = catalog(admin, name)
    if revision in KEEPS_FUNCTIONS:
        assert lowered.pop("functions") == raised["functions"] != before.pop("functions")
    assert differences(before, lowered) == {}
    command.upgrade(config, revision)
    assert differences(raised, catalog(admin, name)) == {}
