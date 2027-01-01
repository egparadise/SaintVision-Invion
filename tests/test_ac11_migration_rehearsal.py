"""PG-free fail-closed tests for the AC-11 hosted migration rehearsal."""

from __future__ import annotations

import ast
import copy
import importlib.util
import inspect
import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from tools import migration_graph
from tools.migration_graph import Revision, chain, reviewed_security_preserving_downgrade


ROOT = Path(__file__).resolve().parents[1]
REVIEWED_DESIGN_BLOB = "99776a491772c4a62e1be26644d35a365d80a030"
SPEC = importlib.util.spec_from_file_location(
    "run_ac11_migration_rehearsal", ROOT / "tools" / "run_ac11_migration_rehearsal.py"
)
assert SPEC and SPEC.loader
runner = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = runner
SPEC.loader.exec_module(runner)


def _load_manifest_with_reviewed_design(monkeypatch):
    monkeypatch.setattr(runner, "_git", lambda *_args: REVIEWED_DESIGN_BLOB)
    return runner.load_fixture_manifest()


def test_fixture_manifest_covers_graph_and_routes_all_ten_lossy_revisions_to_restore(monkeypatch):
    payload = _load_manifest_with_reviewed_design(monkeypatch)
    mapping = runner.validate_fixture_manifest(payload, chain())
    assert set(mapping) == {revision.revision for revision in chain() if not revision.irreversible}
    assert {key for key, value in mapping.items() if value == "DECLARED_LOSS_REQUIRES_RESTORE"} == runner.EXPECTED_LOSSY
    assert len(runner.EXPECTED_LOSSY) == 10
    assert {
        key
        for key in mapping
        if key.startswith(("0047_", "0050_", "0053_", "0054_", "0055_", "0056_", "0057_", "0058_", "0059_", "0060_", "0061_", "0062_", "0063_", "0064_", "0072_", "0073_", "0074_", "0075_", "0076_", "0077_", "0078_", "0079_", "0080_", "0081_", "0082_", "0083_", "0084_", "0085_", "0086_", "0087_", "0088_", "0089_", "0090_", "0091_"))
    } == {
        "0047_audit_events_isolation",
        "0050_dataset_digest_lookup",
        "0053_eval_suite_project_scope",
        "0054_model_version_measurements",
        "0055_adapter_conformance_records",
        "0056_kernel_cancel_audit_bridge",
        "0057_release_acceptance_quorum",
        "0058_release_acceptance_resolver",
        "0059_build_execution_intents",
        "0060_build_execution_admissions",
        "0061_build_preparations",
        "0062_data_location_project_scope",
        "0063_build_policy_budgets",
        "0064_model_version_run_fk",
        "0072_slo_reader",
        "0073_failure_evidence",
        "0074_device_withdrawal",
        "0075_long_running_executions",
        "0076_node_renewal_fence",
        "0077_operator_quarantine",
        "0078_renewal_stop_proof",
        "0079_fixed_function_search_path",
        "0080_business_start_records",
        "0081_storage_part_intents",
        "0082_project_kernel_link",
        "0083_model_deployment_approval",
        "0084_user_file_uploads",
        "0085_stored_model_measurement",
        "0086_model_execution_lineage",
        "0087_business_node_links",
        "0088_account_only",
        "0089_project_authority",
        "0090_renewal_survivors",
        "0091_single_operator_approval",
    }
    # 0054 (W3 seam, #213): the downgrade refuses while any version is bound to
    # a measurement or any measurement row exists, and otherwise drops only
    # empty structures -- nothing is lost either way, so PRESERVED, like 0053.
    # 0055 (G-03 stage two, card 103) guards the same way: it refuses while any
    # conformance record exists and otherwise drops an empty table.
    # 0057 (two-person release acceptance, card 187) guards the same way, and that is why
    # it is here: an unconditional refusal would have made the reversible tail below empty,
    # which is a real loss on this axis rather than a test to update.
    # 0059 refuses downgrade while any intent exists and otherwise drops only an empty
    # queue, so it joins the reversible PRESERVED tail rather than the restore fixtures.
    # 0060 applies the same rule to the committed admission authority.
    # 0062 (card 253) is the same shape as 0053 -- a project column on an existing
    # table -- and refuses while any data location holds a binding, so dropping the
    # column can never discard one.
    # 0072 keeps its nullable columns in place whenever they hold an observation, or
    # when the owner cannot see the rows, and drops them only when provably empty.
    # 0074 refuses while a withdrawal is installed or recorded.
    # 0075 refuses while any execution session exists and otherwise drops empty tables.
    # 0076 refuses to drop populated renewal scopes, fences or checks.
    # 0077 preserves recorded operator quarantine evidence.
    # 0078 refuses while any stop event or bound container exists.
    # 0080 drops one function and its rights; the business rows it recorded stay.
    # 0079 stores nothing; its downgrade applies the same fixed function paths again.
    # 0063 likewise refuses while any immutable profile version carries an activation
    # budget; an empty authority extension can be removed without discarding data.
    assert all(
        mapping[key] == "PRESERVED"
        for key in (
            "0047_audit_events_isolation",
            "0050_dataset_digest_lookup",
            "0053_eval_suite_project_scope",
            "0054_model_version_measurements",
            "0055_adapter_conformance_records",
            "0056_kernel_cancel_audit_bridge",
            "0057_release_acceptance_quorum",
            "0058_release_acceptance_resolver",
            "0059_build_execution_intents",
            "0060_build_execution_admissions",
            "0061_build_preparations",
            "0062_data_location_project_scope",
            "0063_build_policy_budgets",
            "0064_model_version_run_fk",
            "0072_slo_reader",
            "0073_failure_evidence",
            "0074_device_withdrawal",
            "0075_long_running_executions",
            "0076_node_renewal_fence",
            "0077_operator_quarantine",
            "0078_renewal_stop_proof",
            "0079_fixed_function_search_path",
            "0080_business_start_records",
            "0081_storage_part_intents",
            "0082_project_kernel_link",
            "0083_model_deployment_approval",
            "0084_user_file_uploads",
            "0085_stored_model_measurement",
            "0086_model_execution_lineage",
            "0087_business_node_links",
            "0088_account_only",
            "0089_project_authority",
            "0090_renewal_survivors",
            "0091_single_operator_approval",
        )
    )
    ordered = chain()
    for revision in ("0066_tenant_registry_revoke", "0067_audit_reader_revoke"):
        boundary = next(item for item in ordered if item.revision == revision)
        assert boundary.irreversible is True
        assert boundary.recovery_note and "irreversible" in boundary.recovery_note
        source = boundary.path.read_text(encoding="utf-8")
        assert runner.downgrade_body_kind(source) == "security-preserving"
        without_marker = source.replace("irreversible = True", "irreversible = False")
        assert runner.downgrade_body_kind(without_marker) == "reversible"
    last_irreversible = max(index for index, item in enumerate(ordered) if item.irreversible)
    assert [item.revision for item in ordered[last_irreversible + 1 :]] == [
        "0072_slo_reader",
        "0073_failure_evidence",
        "0074_device_withdrawal",
        "0075_long_running_executions",
        "0076_node_renewal_fence",
        "0077_operator_quarantine",
        "0078_renewal_stop_proof",
        "0079_fixed_function_search_path",
        "0080_business_start_records",
        "0081_storage_part_intents",
        "0082_project_kernel_link",
        "0083_model_deployment_approval",
        "0084_user_file_uploads",
        "0085_stored_model_measurement",
        "0086_model_execution_lineage",
        "0087_business_node_links",
        "0088_account_only",
        "0089_project_authority",
        "0090_renewal_survivors",
        "0091_single_operator_approval",
    ]


@pytest.mark.parametrize(
    "unsafe_downgrade",
    [
        'op.execute("GRANT SELECT ON public.audit_events TO inv_audit_reader")',
        'op.drop_table("audit_events", schema="public")',
        'op.execute("REVOKE SELECT ON public.audit_events FROM inv_audit_reader")',
    ],
    ids=["grant", "drop-table", "incomplete"],
)
def test_reviewed_irreversible_marker_rejects_non_reviewed_operations(unsafe_downgrade):
    source = (
        'revision = "0067_audit_reader_revoke"\n'
        'down_revision = "0066_tenant_registry_revoke"\n'
        'irreversible = True\n'
        f'def downgrade():\n    {unsafe_downgrade}\n'
    )
    tree = ast.parse(source)
    with pytest.raises(ValueError, match="security-preserving downgrade"):
        reviewed_security_preserving_downgrade(tree, "0067_audit_reader_revoke")
    with pytest.raises(runner.RehearsalError, match="security-preserving downgrade"):
        runner.downgrade_body_kind(source)


@pytest.mark.parametrize(
    "unsafe_downgrade",
    [
        'op.execute("GRANT SELECT ON public.audit_events TO inv_audit_reader")',
        'op.drop_table("audit_events", schema="public")',
    ],
    ids=["grant", "drop-table"],
)
def test_migration_graph_rejects_an_unsafe_reviewed_marker(
    unsafe_downgrade, tmp_path, monkeypatch
):
    (tmp_path / "0067.py").write_text(
        'revision = "0067_audit_reader_revoke"\n'
        'down_revision = None\n'
        'irreversible = True\n'
        f'def downgrade():\n    {unsafe_downgrade}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(migration_graph, "VERSIONS", tmp_path)
    with pytest.raises(ValueError, match="security-preserving downgrade"):
        migration_graph.load()


def test_unreviewed_revision_cannot_claim_an_explicit_irreversible_marker():
    source = (
        'revision = "0068_future"\n'
        'down_revision = "0067_audit_reader_revoke"\n'
        'irreversible = True\n'
        'def downgrade():\n    op.execute("REVOKE SELECT ON sample FROM app")\n'
    )
    with pytest.raises(runner.RehearsalError, match="unreviewed explicit irreversible marker"):
        runner.downgrade_body_kind(source)


def test_noop_downgrade_is_invalid_before_any_database_call(tmp_path, monkeypatch):
    migration = tmp_path / "noop.py"
    migration.write_text(
        'revision = "noop"\ndown_revision = None\ndef downgrade():\n    pass\n',
        encoding="utf-8",
    )
    payload = {
        "schemaVersion": runner.SCHEMA_VERSION,
        "designRef": {},
        "revisions": [
            {"revision": "noop", "expected": "DECLARED_LOSS_REQUIRES_RESTORE"}
        ],
    }
    monkeypatch.setattr(runner, "EXPECTED_LOSSY", {"noop"})
    with pytest.raises(runner.RehearsalError, match="no-op downgrade"):
        runner.validate_fixture_manifest(
            payload,
            [Revision("noop", None, migration, False, None)],
        )


@pytest.mark.parametrize("body", ["...", "return", "return None"])
def test_other_noop_downgrade_forms_are_invalid(body):
    source = f'def downgrade():\n    {body}\n'
    assert runner.downgrade_body_kind(source) == "invalid-noop"


def test_successful_downgrade_claim_for_refusal_revision_is_invalid(tmp_path, monkeypatch):
    migration = tmp_path / "refusal.py"
    migration.write_text(
        'revision = "refusal"\ndown_revision = None\ndef downgrade():\n'
        '    raise RuntimeError("restore")\n',
        encoding="utf-8",
    )
    payload = {
        "schemaVersion": runner.SCHEMA_VERSION,
        "designRef": {},
        "revisions": [{"revision": "refusal", "expected": "PRESERVED"}],
    }
    monkeypatch.setattr(runner, "EXPECTED_LOSSY", set())
    with pytest.raises(runner.RehearsalError, match="reversible classification drifted"):
        runner.validate_fixture_manifest(
            payload,
            [Revision("refusal", None, migration, False, None)],
        )


def test_missing_0009_fixture_fails_closed(monkeypatch):
    payload = copy.deepcopy(_load_manifest_with_reviewed_design(monkeypatch))
    payload["revisions"] = [
        row for row in payload["revisions"]
        if row["revision"] != "0009_idempotency_and_inbox_scope"
    ]
    with pytest.raises(runner.RehearsalError, match="exactly cover reversible revisions"):
        runner.validate_fixture_manifest(payload, chain())


def test_fixture_manifest_rejects_unreachable_reviewed_design(monkeypatch):
    monkeypatch.setattr(runner, "_git", lambda *_args: "0" * 40)
    with pytest.raises(runner.RehearsalError, match="designRef blob is unreachable"):
        runner.load_fixture_manifest()


def test_catalog_fingerprint_detects_existing_object_deletion():
    expected = runner.CatalogFingerprint(
        sha256="a" * 64,
        counts={"tables": 2},
        sections={"tables": [["public", "tenants"], ["public", "projects"]]},
    )
    actual = runner.CatalogFingerprint(
        sha256="b" * 64,
        counts={"tables": 1},
        sections={"tables": [["public", "tenants"]]},
    )
    with pytest.raises(runner.CatalogMismatch, match="catalog fingerprint mismatch: tables") as exc:
        runner.compare_catalogs(expected, actual)
    assert exc.value.diagnostics == {
        "tables": {
            "expectedCount": 2,
            "actualCount": 1,
            "expectedOnlyCount": 1,
            "actualOnlyCount": 0,
            "expectedOnlySample": [{"rowSha256": runner.canonical_sha256(["public", "projects"])}],
            "actualOnlySample": [],
        }
    }


def test_reversible_roundtrip_requires_catalog_and_sentinel_and_is_called_by_runner():
    catalog = runner.CatalogFingerprint(
        sha256="a" * 64,
        counts={"tables": 1},
        sections={"tables": [["public", "tenants"]]},
    )
    sentinel = {"tenantId": "tenant", "slug": "sentinel", "displayName": "preserve"}
    runner.validate_reversible_roundtrip(catalog, catalog, sentinel, sentinel)
    with pytest.raises(runner.RehearsalError, match="preservation sentinel"):
        runner.validate_reversible_roundtrip(catalog, catalog, sentinel, None)
    changed = runner.CatalogFingerprint(
        sha256="b" * 64,
        counts={"tables": 0},
        sections={"tables": []},
    )
    with pytest.raises(runner.CatalogMismatch):
        runner.validate_reversible_roundtrip(catalog, changed, sentinel, sentinel)
    assert "validate_reversible_roundtrip(" in inspect.getsource(runner.run_rehearsal)


def test_catalog_diagnostics_hash_function_definitions_and_routine_specific_names():
    expected = runner.CatalogFingerprint(
        sha256="a" * 64,
        counts={"functions": 1, "routineGrants": 1},
        sections={
            "functions": [["inv", "f", "", "void", "sql", "owner", True, "", "secret body"]],
            "routineGrants": [["inv", "f", "integer", "inv_app", "EXECUTE", "NO"]],
        },
    )
    actual = runner.CatalogFingerprint(
        sha256="b" * 64,
        counts={"functions": 1, "routineGrants": 1},
        sections={
            "functions": [["inv", "f", "", "void", "sql", "owner", True, "", "changed body"]],
            "routineGrants": [["inv", "f", "uuid", "inv_app", "EXECUTE", "NO"]],
        },
    )
    diagnostics = runner.catalog_diff_diagnostics(
        expected, actual, ["functions", "routineGrants"]
    )
    serialized = str(diagnostics)
    assert "secret body" not in serialized and "changed body" not in serialized
    assert diagnostics["functions"]["expectedOnlySample"][0]["key"] == ["inv", "f", ""]
    assert diagnostics["routineGrants"]["expectedOnlySample"][0]["key"] == [
        "inv", "f", "integer", "inv_app", "EXECUTE", "NO"
    ]


def test_catalog_queries_compare_logical_columns_and_stable_routine_identities():
    columns = runner.CATALOG_QUERIES["columns"]
    grants = runner.CATALOG_QUERIES["routineGrants"]
    assert "a.attname,a.attnum" not in columns
    assert "ORDER BY n.nspname,c.relname,a.attnum" in columns
    assert "specific_name" not in grants
    assert "pg_get_function_identity_arguments" in grants


def test_catalog_constraint_normalization_only_collapses_equivalent_array_text_casts():
    direct = (
        "CHECK (status::text = ANY (ARRAY['active'::character varying, "
        "'deleted'::character varying]::text[]))"
    )
    restored = (
        "CHECK (status::text = ANY (ARRAY['active'::character varying::text, "
        "'deleted'::character varying::text]))"
    )
    normalize = runner.normalize_constraint_definition
    assert normalize(direct) == normalize(restored)
    assert normalize(direct) != normalize(direct.replace("deleted", "quarantined"))
    assert normalize(
        "CHECK (pinned_until IS NULL OR (" + direct.removeprefix("CHECK (")
    ) == normalize(
        "CHECK (pinned_until IS NULL OR (" + restored.removeprefix("CHECK (")
    )
    unrelated = "CHECK ((payload::character varying::text <> ''::text))"
    assert normalize(unrelated) == unrelated


def test_junit_declares_zero_tail_as_skip_and_restore_as_pass():
    root = ET.fromstring(
        runner._junit_bytes(
            success=True,
            reversible_tail=0,
            negative_cases=[
                "existing-object-deletion",
                "0009-duplicate-key",
                "ellipsis-noop",
                "0053-scoped-row-refusal",
            ],
        )
    )
    assert root.attrib == {
        "name": "s11-ac11-migration-rehearsal",
        "tests": "7",
        "failures": "0",
        "errors": "0",
        "skipped": "1",
    }
    cases = {case.attrib["name"]: case for case in root.findall("testcase")}
    assert cases["reversible-segment"].find("skipped") is not None
    assert cases["irreversible-restore-forward"].find("failure") is None
    assert {
        "negative-existing-object-deletion",
        "negative-0009-duplicate-key",
        "negative-ellipsis-noop",
        "negative-0053-scoped-row-refusal",
    }.issubset(cases)


def test_junit_declares_reversible_tail_as_measured_not_skipped():
    root = ET.fromstring(
        runner._junit_bytes(
            success=True,
            reversible_tail=1,
            negative_cases=[
                "existing-object-deletion",
                "0009-duplicate-key",
                "ellipsis-noop",
                "0053-scoped-row-refusal",
            ],
        )
    )
    assert root.attrib == {
        "name": "s11-ac11-migration-rehearsal",
        "tests": "7",
        "failures": "0",
        "errors": "0",
        "skipped": "0",
    }
    cases = {case.attrib["name"]: case for case in root.findall("testcase")}
    assert cases["reversible-segment"].find("skipped") is None
    assert cases["reversible-segment"].find("failure") is None


def test_junit_marks_unobserved_negative_fixture_as_failure():
    root = ET.fromstring(
        runner._junit_bytes(
            success=False,
            reversible_tail=0,
            negative_cases=["existing-object-deletion"],
            failure="fixture stopped",
        )
    )
    assert root.attrib["failures"] == "4"
    cases = {case.attrib["name"]: case for case in root.findall("testcase")}
    assert cases["negative-existing-object-deletion"].find("failure") is None
    assert cases["negative-0009-duplicate-key"].find("failure") is not None
    assert cases["negative-ellipsis-noop"].find("failure") is not None
    assert cases["negative-0053-scoped-row-refusal"].find("failure") is not None


def test_0053_scoped_row_refusal_requires_exact_reason_and_atomic_state():
    source = inspect.getsource(runner._negative_fixture_probes)
    assert '_alembic_upgrade(admin_dsn, scoped, "0053_eval_suite_project_scope")' in source
    assert '_alembic_upgrade(admin_dsn, scoped, "head")' not in source

    refused = subprocess.CompletedProcess(
        args=[], returncode=1, stdout=b"", stderr=b"1 suite(s) belong to a project"
    )
    runner._validate_0053_scoped_refusal(
        refused,
        version="0053_eval_suite_project_scope",
        project_id="prj_ac11_scoped_refusal",
    )
    with pytest.raises(runner.RehearsalError, match="unexpected reason"):
        runner._validate_0053_scoped_refusal(
            subprocess.CompletedProcess(args=[], returncode=1, stdout=b"", stderr=b"connection refused"),
            version="0053_eval_suite_project_scope",
            project_id="prj_ac11_scoped_refusal",
        )
    with pytest.raises(runner.RehearsalError, match="atomically"):
        runner._validate_0053_scoped_refusal(
            refused,
            version="0052_model_version_digest_scope",
            project_id=None,
        )


def test_0009_negative_fixture_requires_unique_violation_and_atomic_rollback():
    valid = subprocess.CompletedProcess(
        args=[], returncode=1, stdout=b"", stderr=b"psycopg.errors.UniqueViolation 23505"
    )
    runner._validate_duplicate_fixture_failure(
        valid,
        version="fixture_head",
        constraints={"uq_ac11_fixture_project"},
        columns={"id", "payload", "project_id"},
    )
    unrelated = subprocess.CompletedProcess(
        args=[], returncode=1, stdout=b"", stderr=b"connection refused"
    )
    with pytest.raises(runner.RehearsalError, match="unexpected reason"):
        runner._validate_duplicate_fixture_failure(
            unrelated,
            version="fixture_head",
            constraints={"uq_ac11_fixture_project"},
            columns={"project_id"},
        )
    with pytest.raises(runner.RehearsalError, match="roll back atomically"):
        runner._validate_duplicate_fixture_failure(
            valid,
            version="fixture_base",
            constraints={"uq_ac11_fixture_old"},
            columns={"id", "payload"},
        )


def test_missing_dsn_refuses_without_writing_evidence(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("INV_TEST_ADMIN_DSN", raising=False)
    report = tmp_path / "report.json"
    junit = tmp_path / "junit.xml"
    result = runner.main(
        [
            "--source-run-id", "123",
            "--source-head-sha", "a" * 40,
            "--runner-image", "test",
            "--report", str(report),
            "--junit", str(junit),
        ]
    )
    assert result == 2
    assert not report.exists() and not junit.exists()
    assert "DSN" in capsys.readouterr().err


def test_failure_diagnostics_keep_owned_reason_but_redact_arbitrary_exception_text():
    assert runner.redacted_failure_reason(runner.RehearsalError("catalog mismatch")) == "catalog mismatch"
    secret = "postgresql://user:secret@example.invalid/db"
    assert runner.redacted_failure_reason(RuntimeError(secret)) == "RuntimeError"


PG16_DUMP = "pg_dump (PostgreSQL) 16.15 (Ubuntu 16.15-0ubuntu0.24.04.1)"
PG16_RESTORE = "pg_restore (PostgreSQL) 16.15 (Ubuntu 16.15-0ubuntu0.24.04.1)"


def test_matching_client_tools_are_accepted_for_the_server_major():
    runner.require_matching_client_tools(
        "160015", {"pg_dump": PG16_DUMP, "pg_restore": PG16_RESTORE}
    )


@pytest.mark.parametrize(
    "versions,reason",
    [
        # Run 41793552539: the ubuntu-26.04 client is 18 and its dump sets transaction_timeout.
        ({"pg_dump": "pg_dump (PostgreSQL) 18.6", "pg_restore": PG16_RESTORE},
         "pg_dump major 18 differs from PostgreSQL server major 16"),
        ({"pg_dump": PG16_DUMP, "pg_restore": "pg_restore (PostgreSQL) 17.2"},
         "pg_restore major 17 differs from PostgreSQL server major 16"),
        # An older client is refused as well: equality, not "new enough".
        ({"pg_dump": "pg_dump (PostgreSQL) 15.10", "pg_restore": PG16_RESTORE},
         "pg_dump major 15 differs from PostgreSQL server major 16"),
        ({"pg_dump": PG16_DUMP}, "snapshot client tool versions are incomplete"),
        ({"pg_dump": "pg_restore (PostgreSQL) 16.15", "pg_restore": PG16_RESTORE},
         "pg_dump version is unreadable"),
        ({"pg_dump": "pg_dump 16", "pg_restore": PG16_RESTORE}, "pg_dump version is unreadable"),
    ],
)
def test_mismatched_or_unreadable_client_tools_are_refused(versions, reason):
    with pytest.raises(runner.RehearsalError) as excinfo:
        runner.require_matching_client_tools("160015", versions)
    assert str(excinfo.value) == reason


def test_unreadable_server_version_number_is_refused():
    with pytest.raises(runner.RehearsalError, match="server version number is unreadable"):
        runner.require_matching_client_tools(
            "16.15", {"pg_dump": PG16_DUMP, "pg_restore": PG16_RESTORE}
        )


def test_client_tool_version_reads_the_actual_binary_and_fails_closed(monkeypatch):
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        if argv[0] == "pg_restore":
            return subprocess.CompletedProcess(argv, 1, b"", b"")
        return subprocess.CompletedProcess(argv, 0, PG16_DUMP.encode() + b"\n", b"")

    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    assert runner._client_tool_version("pg_dump") == PG16_DUMP
    with pytest.raises(runner.RehearsalError, match="pg_restore --version failed with exit 1"):
        runner._client_tool_version("pg_restore")
    assert calls == [["pg_dump", "--version"], ["pg_restore", "--version"]]

    def missing(argv, **kwargs):
        raise FileNotFoundError(argv[0])

    monkeypatch.setattr(runner.subprocess, "run", missing)
    with pytest.raises(runner.RehearsalError, match="pg_dump is not runnable"):
        runner._client_tool_version("pg_dump")


def test_client_mismatch_is_refused_before_any_database_is_created(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "validate_checkout", lambda _sha: ("0" * 40, True))
    monkeypatch.setattr(
        runner,
        "_client_tool_version",
        lambda tool: f"{tool} (PostgreSQL) 18.6",
    )
    monkeypatch.setattr(
        runner,
        "_postgres_version",
        lambda _dsn: {
            "serverVersion": "16.15",
            "serverVersionNum": "160015",
            "lockTimeout": "0",
            "statementTimeout": "0",
        },
    )
    created = []
    monkeypatch.setattr(runner, "_create_database", lambda _dsn, name: created.append(name))
    monkeypatch.setattr(runner, "_drop_database", lambda _dsn, _name: None)
    monkeypatch.setattr(runner, "_residue", lambda _dsn, _names: [])

    def no_migration(*_args, **_kwargs):
        raise runner.RehearsalError("a migration ran after a client/server mismatch")

    monkeypatch.setattr(runner, "_alembic_upgrade", no_migration)
    report = tmp_path / "report.json"
    junit = tmp_path / "junit.xml"
    exit_code = runner.run_rehearsal(
        admin_dsn="postgresql://synthetic@localhost/postgres",
        source_run_id="1",
        source_head_sha="0" * 40,
        runner_image="Linux-X64",
        report_path=report,
        junit_path=junit,
    )
    assert exit_code == 1
    assert created == []
    evidence = json.loads(report.read_text(encoding="utf-8"))
    assert evidence["verdict"] == "MEASURED_FAIL"
    assert evidence["failureReason"] == "pg_dump major 18 differs from PostgreSQL server major 16"
    assert evidence["environment"]["postgresClient"] == {
        "pg_dump": "pg_dump (PostgreSQL) 18.6",
        "pg_restore": "pg_restore (PostgreSQL) 18.6",
    }
    assert evidence["axes"][1]["verdict"] == "MEASURED_FAIL"


def test_workflow_is_opt_in_exact_head_and_non_cancelling():
    source = (ROOT / ".github" / "workflows" / "ac11-migration-rehearsal.yml").read_text(
        encoding="utf-8"
    )
    assert "run-ac11-migration" in source
    assert "ref: ${{ env.SOURCE_HEAD_SHA }}" in source
    assert "github.event.pull_request.head.sha || github.sha" in source
    assert "cancel-in-progress: false" in source
    assert "fetch-depth: 0" in source
    assert "git fetch --no-tags origin a793f258dac9b2a4951df084089bf3a3a3ae1bcc" in source
    assert 'test -z "$(git status --porcelain)"' in source
    assert "postgres:16" in source
    # The snapshot client must match the service major; ubuntu-latest moved to a PostgreSQL 18
    # client (run 41793552539), so the image is pinned and the 16 tools are selected by path.
    assert "runs-on: ubuntu-24.04" in source
    assert "ubuntu-latest" not in source.split("runs-on:", 1)[1].splitlines()[0]
    assert 'pg16=/usr/lib/postgresql/16/bin' in source
    assert 'echo "$pg16" >> "$GITHUB_PATH"' in source
    assert "actions/upload-artifact@v4" in source
    assert "'tests': '7'" in source
