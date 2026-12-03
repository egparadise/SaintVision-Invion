"""Migration 0069 (outbox publish claims): chain position and offline downgrade guard.

0069 follows the workspace migration 0068_first_workspace_intent so the chain
stays linear.  Its downgrade guard is SQL, so an offline ``alembic downgrade
--sql`` script carries the same refusal as an online downgrade: these checks
render that script without a database and pin where the guard sits.
"""

from __future__ import annotations

import ast
import io
from pathlib import Path

from alembic import command
from alembic.config import Config

ROOT = Path(__file__).resolve().parents[2]
VERSIONS = ROOT / "migrations/versions"


def _revision_pairs() -> dict[str, object]:
    pairs = {}
    for path in VERSIONS.glob("*.py"):
        values = {}
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id in ("revision", "down_revision")
            ):
                values[node.targets[0].id] = ast.literal_eval(node.value)
        if "revision" in values:
            pairs[values["revision"]] = values.get("down_revision")
    return pairs


def test_0069_follows_the_workspace_migration_in_one_linear_chain():
    pairs = _revision_pairs()
    assert pairs["0069_outbox_publish_claims"] == "0068_first_workspace_intent"
    assert pairs["0068_first_workspace_intent"] == "0067_audit_reader_revoke"
    parents = []
    for down in pairs.values():
        parents.extend(down if isinstance(down, (tuple, list)) else [down] if down else [])
    heads = sorted(set(pairs) - set(parents))
    assert heads == ["0071_outbox_failure_journal"]
    # From 0067 on the chain is linear: each revision has exactly one child.
    for parent, child in (
        ("0067_audit_reader_revoke", "0068_first_workspace_intent"),
        ("0068_first_workspace_intent", "0069_outbox_publish_claims"),
        ("0069_outbox_publish_claims", "0070_outbox_operator_tenant"),
        ("0070_outbox_operator_tenant", "0071_outbox_failure_journal"),
    ):
        assert [rev for rev, down in pairs.items() if down == parent] == [child]
    # The draft id is gone everywhere in the graph.
    assert "0068_outbox_publish_claims" not in pairs


def test_the_workspace_migration_copy_is_byte_identical_to_the_accepted_commit():
    # The copy exists only so 0069 has its real parent; it must not drift from the
    # accepted workspace dependency (96afd799d49717fd40e4ddabd538d82accbe1958) and
    # is dropped when that migration lands.  The 414f7144 SQL is superseded.
    import hashlib

    def blob(data: bytes) -> str:
        return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()

    migration = (VERSIONS / "0068_first_workspace_intent.py").read_bytes()
    script = (
        ROOT / "services/control-plane/src/inv/migrations/0068_first_workspace_intent.sql"
    ).read_bytes()
    assert blob(migration) == "ad9801f4e8de59cb3d7525b0a9c24594726f9419"
    assert blob(script) == "bc6de991fd6035d4f9e5d15bba2985ac6b940bc2"


def test_the_offline_downgrade_script_carries_the_claim_guard_before_the_drops(monkeypatch):
    monkeypatch.setenv("INV_MIGRATION_DSN", "postgresql+psycopg://offline@127.0.0.1/offline")
    buffer = io.StringIO()
    config = Config(str(ROOT / "alembic.ini"), output_buffer=buffer)
    config.set_main_option("script_location", str(ROOT / "migrations"))
    command.downgrade(config, "0069_outbox_publish_claims:0068_first_workspace_intent", sql=True)
    script = buffer.getvalue()

    begin = script.index("BEGIN;")
    guard = script.index("DO $guard$")
    lock = script.index("LOCK TABLE public.outbox_events IN ACCESS EXCLUSIVE MODE;")
    row_security = script.index("PERFORM set_config('row_security', 'off', true);")
    refusal = script.index("RAISE EXCEPTION USING")
    first_drop = script.index("ALTER TABLE outbox_events DROP CONSTRAINT")
    column_drop = script.index("ALTER TABLE outbox_events DROP COLUMN publish_claim_id")
    stamp = script.index("UPDATE alembic_version SET version_num='0068_first_workspace_intent'")
    commit = script.rindex("COMMIT;")
    assert begin < guard < lock < row_security < refusal < first_drop < column_drop < stamp < commit
    assert "ERRCODE = 'object_in_use'" in script
    assert "publish_claim_id IS NOT NULL" in script[guard:first_drop]
    # One transaction: the guard's lock is held until the drops commit.
    assert script.count("BEGIN;") == 1 and script.count("COMMIT;") == 1
