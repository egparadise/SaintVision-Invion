"""O7 producer in tools/collect_rls_evidence.py (S08-DB criteria v1.3.1 §3-1).

Pure tests pin the O7 row, the closed receipt schema, the single-snapshot binding and
the classification of older collector outputs.  Real-PostgreSQL tests
(``INV_TEST_ADMIN_DSN``) observe a disposable migrated database: inv_app and inv_kernel
in one snapshot, a concurrent commit that a multi-transaction report absorbs and the
snapshot does not, a catalogue changed during the read, observed violations on real
rows, a catalogue/row mismatch, bounded sessions and their release on timeout, one
capture deadline that cumulative short probe waits cannot outlast (under an external
watchdog, with no receipt on timeout), a cancelled statement classified by its cause
(the deadline cap or its own bound) under synthetic timing, explicit cancellation on
both sessions in and out of a probe savepoint, the freeze authority, and the normal CLI.  A genuine v1 receipt (a2a2a466) is verified
under v1 rules.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import collect_rls_evidence as tool  # noqa: E402

SNAPSHOT_SHA = "5" * 64
TRANSACTION_SHA = "7" * 64
CATALOGUE_SHA = "c" * 64
PROVENANCE = {
    "commit_sha": "a" * 40, "branch": "agent/claude/o7", "working_tree_clean_status": True,
    "content_clean_diff": True, "executor": "claude-o7-tests",
}
BASELINE = tool.load_baseline()
V1_RECEIPT = ROOT / "tests/fixtures/o7/s08-o7-rls-receipt-v1-a2a2a466.json"
BOUNDS = {"lockTimeout": "10s", "statementTimeout": "30s", "idleInTransactionSessionTimeout": "30s"}
HISTORICAL = sorted(
    [*(ROOT / "docs/vault/30_Development/Evidence/rls-boundary").glob("*.json"),
     *(ROOT / "docs/vault/30_Development/Evidence/s02-db-acceptance").glob("*-rls.json")]
)

POLICY = [{"name": "tenant_isolation", "cmd": "ALL", "permissive": "PERMISSIVE", "roles": ["public"],
           "using": True, "with_check": True}]
NO_PRIVILEGE = {"select": None, "insert": None, "update": None, "delete": None}
READ = {"select": "table", "insert": None, "update": None, "delete": None}
TWO_TENANTS = {"total": {"rows": 2}, "tenant_a": {"rows": 1}, "other_tenants": {"rows": 1}}


def _clean_visible() -> dict:
    return {
        "guc_unset": {"rows": 0}, "guc_tenant_a": {"rows": 1}, "guc_tenant_a_foreign_rows": {"rows": 0},
        "guc_unknown_tenant": {"rows": 0}, "guc_not_uuid": {"denied": "22P02"},
        "identity": {"method": "ctid", "owner_a": {"rows": 1, "fp": "aa"}, "role_a": {"rows": 1, "fp": "aa"},
                     "match": True},
    }


def _entry(scoped: bool, privileges: dict, visible: dict | None = None, policies=POLICY) -> dict:
    entry = {"tenant_scoped": scoped, "rls_enabled": scoped, "rls_forced": scoped,
             "privileges": dict(privileges), "policies": deepcopy(policies) if scoped else []}
    if visible is not None:
        entry["visible"] = visible
    return entry


def _reader(tables: dict, scope_unset: dict) -> dict:
    return {
        "present": True, "superuser": False, "bypassrls": False, "login": False, "inherit": True,
        "member_of": [], "granted_to": [], "tables": tables, "functions": {},
        "snapshotSha256": {"start": SNAPSHOT_SHA, "end": SNAPSHOT_SHA},
        "transactionSha256": {"start": TRANSACTION_SHA, "end": TRANSACTION_SHA},
        "scopeUnset": scope_unset, "scopeUnsetValueSet": False,
    }


def _snapshot() -> dict:
    tables = ["inv.tenants", "public.projects", "public.settings"]
    truth = {"inv.tenants": deepcopy(TWO_TENANTS), "public.projects": deepcopy(TWO_TENANTS),
             "public.settings": {"total": {"rows": 3}}}
    app = _reader(
        {"inv.tenants": _entry(True, NO_PRIVILEGE),
         "public.projects": _entry(True, READ, _clean_visible()),
         "public.settings": _entry(False, READ, {"guc_unset": {"rows": 3}})},
        {"inv.tenants": {"denied": "42501"}, "public.projects": {"rows": 0}},
    )
    kernel = _reader(
        {"inv.tenants": _entry(True, READ, _clean_visible()),
         "public.projects": _entry(True, NO_PRIVILEGE),
         "public.settings": _entry(False, NO_PRIVILEGE)},
        {"inv.tenants": {"rows": 0}, "public.projects": {"denied": "42501"}},
    )
    import hashlib
    return {
        "snapshotLowerBoundAt": "2026-12-03T10:00:00.100000Z",
        "databaseUpperBoundAt": "2026-12-03T10:00:01.900000Z",
        "database": {
            "databaseIdentitySha256": "1" * 64, "databaseNameSha256": "2" * 64,
            "systemIdentifierObserved": True, "databaseOid": "16384", "serverVersionNum": "160009",
            "migrationHead": "0071_outbox_failure_journal", "transactionIsolation": "repeatable read",
            "transactionReadOnly": "on", "snapshotSha256": SNAPSHOT_SHA, "observedAt": "2026-12-03T10:00:00Z",
        },
        "observer": {"isSuperuser": True, "bypassRls": False},
        "catalogueSha256": CATALOGUE_SHA,
        "catalogueLatestSha256": CATALOGUE_SHA,
        "catalogueLocks": {"mode": "ShareLock", "start": sorted(tool.O7_CATALOGUE_LOCKS),
                           "end": sorted(tool.O7_CATALOGUE_LOCKS)},
        "sessionBounds": {"observer": dict(BOUNDS), "latest": dict(BOUNDS), "captureDeadlineSeconds": 120},
        "catalogueFreezeAuthority": "dedicated-disposable-cluster",
        "transactionSha256": TRANSACTION_SHA,
        "tenantGucDefaults": 0,
        "tenants": {"known": 2, "tenantASha256": "3" * 64},
        "observation": {
            "schemas": ["public", "inv"],
            "table_census": {"schemas": ["public", "inv"], "count": 3, "tables": tables,
                             "sha256": hashlib.sha256("\n".join(tables).encode("utf-8")).hexdigest()},
            "ground_truth": truth,
            "roles": {"inv_app": app, "inv_kernel": kernel},
            "definer_functions": {"public.f(uuid)": {"owner": "inv_owner", "config": ["search_path=pg_catalog"],
                                                     "execute_grants": ["inv_kernel"]}},
        },
    }


def _build(snapshot: dict | None = None, **kwargs) -> dict:
    return tool.build_o7_receipt(snapshot or _snapshot(), provenance=kwargs.pop("provenance", PROVENANCE),
                                 target_class=kwargs.pop("target_class", "disposable_fixture"),
                                 dsn_environment="INV_TEST_ADMIN_DSN", baseline=BASELINE, **kwargs)


def _rebind(receipt: dict) -> dict:
    """Recompute the row and binding the way a forger would, so only deeper checks remain."""
    source = receipt["source"]
    receipt["observations"]["O7"] = tool.o7_outcome(
        receipt["observation"], target_class=source["targetClass"],
        tenant_guc_defaults=source["tenantGucDefaults"], baseline=source["baseline"],
        failed_probes_unexercised=receipt["schemaVersion"] != tool.O7_SCHEMA_VERSION_V1)
    receipt["verdict"] = __import__("operational_evidence").overall_verdict(
        receipt["observations"], tool.O7_REQUIRED_OBSERVATIONS)
    receipt["source"]["inputBindingSha256"] = tool._o7_binding(receipt)
    return receipt


def _as_v1(receipt: dict, target_class: str | None = None) -> dict:
    """The same observation in the v1 shape, bound the way a2a2a466 bound it."""
    v1 = deepcopy(receipt)
    v1["schemaVersion"] = tool.O7_SCHEMA_VERSION_V1
    for key in ("catalogueLocks", "sessionBounds", "catalogueFreezeAuthority"):
        v1["source"].pop(key)
    if target_class:
        v1["source"]["targetClass"] = target_class
    return _rebind(v1)


# ---------------------------------------------------------------------------
# the O7 row
# ---------------------------------------------------------------------------

def test_a_clean_single_snapshot_is_recorded_only_never_pass():
    receipt = _build()
    row = receipt["observations"]["O7"]
    assert row["status"] == "RECORDED_ONLY"
    assert receipt["verdict"] == "NOT_OBSERVED" and receipt["acceptanceClaim"] is False
    assert receipt["doneEvidence"] is False and row["operationalStatus"] == "NOT_OBSERVED"
    assert row["reason"].endswith("operational O7 remains NOT_OBSERVED")
    assert row["metrics"]["exercisedTables"] == {"inv_app": 1, "inv_kernel": 1}
    assert row["metrics"]["tenantScopedTables"] == 2 and row["metrics"]["scopeUnsetVisibleRows"] == 0
    assert tool.check_o7_input(receipt) == row
    assert tool._o7_exit(row) == 3


def test_a_v2_receipt_comes_only_from_the_disposable_fixture():
    with pytest.raises(ValueError, match="unexpected source.targetClass for this receipt version"):
        _build(target_class="unregistered_target")
    # v1 allowed an unregistered target, and a v1 receipt of one is still read as v1
    v1 = _as_v1(_build(), target_class="unregistered_target")
    tool.validate_o7_receipt(v1)
    assert "unregistered_target" in v1["observations"]["O7"]["reason"]


def _app(s):
    return s["observation"]["roles"]["inv_app"]


def _kernel(s):
    return s["observation"]["roles"]["inv_kernel"]


FAILURES = {
    "inv_kernel bypassrls": (lambda s: _kernel(s).__setitem__("bypassrls", True), "inv_kernel has superuser=False bypassrls=True"),
    "inv_app superuser": (lambda s: _app(s).__setitem__("superuser", True), "inv_app has superuser=True"),
    "scope-unset rows in an unreadable table": (
        lambda s: _kernel(s)["scopeUnset"].__setitem__("public.projects", {"rows": 2}),
        "catalogue/row mismatches"),
    "scope-unset rows in a readable table": (
        lambda s: _app(s)["scopeUnset"].__setitem__("public.projects", {"rows": 1}),
        "inv_app sees 1 rows with inv.tenant_id unset in 1 tenant-scoped tables: public.projects"),
    "foreign rows under tenant A": (
        lambda s: _app(s)["tables"]["public.projects"]["visible"].__setitem__("guc_tenant_a_foreign_rows", {"rows": 1}),
        "E4 inv_app public.projects"),
    "same-count row swap": (
        lambda s: _kernel(s)["tables"]["inv.tenants"]["visible"]["identity"].update(
            {"match": False, "role_a": {"rows": 1, "fp": "bb"}}),
        "E4 inv_kernel inv.tenants"),
    "RLS not forced": (
        lambda s: _kernel(s)["tables"]["inv.tenants"].__setitem__("rls_forced", False), "E2 inv_kernel inv.tenants"),
    "default tenant scope": (lambda s: s.__setitem__("tenantGucDefaults", 1),
                             "1 pg_db_role_setting entries set inv.tenant_id by default"),
    "value after RESET": (lambda s: _app(s).__setitem__("scopeUnsetValueSet", True),
                          "inv_app still holds a inv.tenant_id value after RESET"),
    "definer EXECUTE to PUBLIC": (
        lambda s: s["observation"]["definer_functions"]["public.f(uuid)"].__setitem__("execute_grants", ["PUBLIC"]),
        "E6 - public.f(uuid)"),
}


@pytest.mark.parametrize("name", sorted(FAILURES))
def test_each_observed_violation_is_measured_fail(name):
    mutate, text = FAILURES[name]
    snapshot = _snapshot()
    mutate(snapshot)
    receipt = _build(snapshot)
    row = receipt["observations"]["O7"]
    assert row["status"] == "MEASURED_FAIL", row["reason"]
    assert text in row["reason"]
    assert receipt["verdict"] == "FAIL" and receipt["acceptanceClaim"] is False
    assert tool._o7_exit(row) == 1


def test_a_protected_table_that_leaks_is_a_catalogue_row_mismatch():
    snapshot = _snapshot()
    _app(snapshot)["scopeUnset"]["public.projects"] = {"rows": 2}
    row = _build(snapshot)["observations"]["O7"]
    assert row["mismatches"] == [{
        "role": "inv_app", "table": "public.projects",
        "detail": "catalogue reports enabled+forced RLS with policies, yet the rows show 2 rows with inv.tenant_id unset",
    }]
    assert row["metrics"]["mismatchCount"] == 1 and row["metrics"]["scopeUnsetVisibleRows"] == 2


def test_rows_visible_without_any_select_grant_are_a_mismatch():
    snapshot = _snapshot()
    _kernel(snapshot)["scopeUnset"]["public.projects"] = {"rows": 2}
    row = _build(snapshot)["observations"]["O7"]
    assert {"role": "inv_kernel", "table": "public.projects",
            "detail": "catalogue grants no SELECT, yet rows are visible with no tenant scope"} in row["mismatches"]


UNEXERCISED = {
    "inv_kernel absent": (lambda s: s["observation"]["roles"].__setitem__("inv_kernel", {"present": False}),
                          "inv_kernel is absent from pg_roles"),
    "no other tenant's rows": (
        lambda s: [s["observation"]["ground_truth"][t].__setitem__("other_tenants", {"rows": 0})
                   for t in ("inv.tenants", "public.projects")],
        "inv_app read no tenant-scoped table holding rows of tenant A and of another tenant"),
    "no tenant-A rows for one reader": (
        lambda s: s["observation"]["ground_truth"]["inv.tenants"].__setitem__("tenant_a", {"rows": 0}),
        "inv_kernel read no tenant-scoped table"),
    "unverifiable identity": (
        lambda s: _app(s)["tables"]["public.projects"]["visible"].__setitem__(
            "identity", {"method": "unverifiable", "reason": "ctid denied 42501"}),
        "1 row identities unverifiable"),
    "a lock timeout recorded as a denial": (
        lambda s: _kernel(s)["scopeUnset"].__setitem__("inv.tenants", {"denied": "55P03"}),
        "inv_kernel probes failed instead of being denied: inv.tenants 55P03"),
    "a statement timeout in a visible probe": (
        lambda s: _app(s)["tables"]["public.projects"]["visible"].__setitem__("guc_unset", {"denied": "57014"}),
        "inv_app probes failed instead of being denied: public.projects 57014"),
    "an invalid-tenant error outside the not-uuid probe": (
        lambda s: _app(s)["tables"]["public.projects"]["visible"].__setitem__("guc_unknown_tenant",
                                                                           {"denied": "22P02"}),
        "inv_app probes failed instead of being denied: public.projects 22P02"),
    "ground truth denied": (
        lambda s: s["observation"]["ground_truth"]["public.settings"].__setitem__("total", {"denied": "42501"}),
        "the owner's ground truth was denied for public.settings"),
}


@pytest.mark.parametrize("name", sorted(UNEXERCISED))
def test_a_missing_reader_or_vacuous_rows_stay_not_observed(name):
    mutate, text = UNEXERCISED[name]
    snapshot = _snapshot()
    mutate(snapshot)
    row = _build(snapshot)["observations"]["O7"]
    assert row["status"] == "NOT_OBSERVED", row["reason"]
    assert text in row["reason"]


def test_a_failure_outranks_an_unexercised_reader():
    snapshot = _snapshot()
    snapshot["observation"]["roles"]["inv_kernel"] = {"present": False}
    _app(snapshot)["bypassrls"] = True
    assert _build(snapshot)["observations"]["O7"]["status"] == "MEASURED_FAIL"


# ---------------------------------------------------------------------------
# the single-snapshot binding and the closed schema
# ---------------------------------------------------------------------------

BINDING_REFUSALS = {
    "inv_kernel probed in another snapshot": (
        lambda r: _kernel(r)["snapshotSha256"].__setitem__("end", "6" * 64),
        "inv_kernel was not measured in the snapshot of the identity read"),
    "inv_kernel probed in another transaction with the same snapshot": (
        lambda r: _kernel(r)["transactionSha256"].__setitem__("end", "8" * 64),
        "inv_kernel was not measured in the transaction of the identity read"),
    "inv_app started in another transaction": (
        lambda r: _app(r)["transactionSha256"].__setitem__("start", "8" * 64),
        "inv_app was not measured in the transaction of the identity read"),
    "inv_app started in another snapshot": (
        lambda r: _app(r)["snapshotSha256"].__setitem__("start", "6" * 64),
        "inv_app was not measured in the snapshot of the identity read"),
    "catalogue changed during the read": (
        lambda r: r["source"].__setitem__("catalogueLatestSha256", "d" * 64),
        "the catalogue changed between the snapshot and the end of the read"),
    "a catalogue lock released before the end": (
        lambda r: r["source"]["catalogueLocks"]["end"].remove("pg_auth_members"),
        "the catalogue was not frozen from the snapshot to the end of the read"),
    "the catalogue never locked": (
        lambda r: r["source"]["catalogueLocks"].update({"start": [], "end": []}),
        "the catalogue was not frozen from the snapshot to the end of the read"),
    "a weaker lock mode": (lambda r: r["source"]["catalogueLocks"].__setitem__("mode", "AccessShareLock"),
                           "the catalogue was not frozen from the snapshot to the end of the read"),
    "an unbounded second session": (
        lambda r: r["source"]["sessionBounds"]["latest"].__setitem__("lockTimeout", "0"),
        "the latest session's lockTimeout was not finite"),
    "an observer without a statement timeout": (
        lambda r: r["source"]["sessionBounds"]["observer"].__setitem__("statementTimeout", "0"),
        "the observer session's statementTimeout was not finite"),
    "no idle timeout on the observer": (
        lambda r: r["source"]["sessionBounds"]["observer"].__setitem__("idleInTransactionSessionTimeout", "0"),
        "the observer session's idleInTransactionSessionTimeout was not finite"),
    "sessions with different bounds": (
        lambda r: r["source"]["sessionBounds"]["latest"].__setitem__("lockTimeout", "1min"),
        "were not given the same bounds"),
    "the second session's bounds missing": (
        lambda r: r["source"]["sessionBounds"].pop("latest"), "source.sessionBounds keys differ"),
    "no capture deadline": (
        lambda r: r["source"]["sessionBounds"].__setitem__("captureDeadlineSeconds", 0),
        "captureDeadlineSeconds is invalid"),
    "an unauthorised freeze": (
        lambda r: r["source"].__setitem__("catalogueFreezeAuthority", "operator-read-only"),
        "not authorised for a dedicated disposable cluster"),
    "read committed": (lambda r: r["source"]["database"].__setitem__("transactionIsolation", "read committed"),
                       "REPEATABLE READ, READ ONLY"),
    "read write": (lambda r: r["source"]["database"].__setitem__("transactionReadOnly", "off"),
                   "REPEATABLE READ, READ ONLY"),
    "identity read after the upper bound": (
        lambda r: r["source"]["database"].__setitem__("observedAt", "2026-12-03T10:00:02Z"),
        "database.observedAt lies outside the snapshot bounds"),
    "identity read before the lower bound": (
        lambda r: r["source"]["database"].__setitem__("observedAt", "2026-12-03T09:59:59Z"),
        "database.observedAt lies outside the snapshot bounds"),
    "reversed bounds": (lambda r: r["source"].update({"snapshotLowerBoundAt": "2026-12-03T10:00:02.000000Z",
                                                       "sourceStartedAt": "2026-12-03T10:00:02.000000Z"}),
                        "source timestamps are reversed"),
    "whole-second bound": (lambda r: r["source"].update({"databaseUpperBoundAt": "2026-12-03T10:00:01Z",
                                                          "sourceFinishedAt": "2026-12-03T10:00:01Z"}),
                           "UTC microsecond timestamp"),
    "a third reader": (lambda r: r["source"].__setitem__("readers", ["inv_app", "inv_kernel", "inv_runtime_dev"]),
                       "exactly the required O7 readers"),
    "a reader dropped": (lambda r: r["observation"]["roles"].pop("inv_kernel"),
                         "observation.roles must hold exactly the required readers"),
    "a table not probed": (lambda r: _kernel(r)["tables"].pop("public.settings"),
                           "inv_kernel was not measured over every catalogued table"),
    "a scope-unset probe missing": (lambda r: _app(r)["scopeUnset"].pop("inv.tenants"),
                                    "inv_app lacks a scope-unset probe of every tenant-scoped table"),
    "a smaller census": (lambda r: r["observation"]["ground_truth"].pop("public.settings"),
                         "observation.table_census does not describe the ground truth"),
    "an RLS-filtered observer": (lambda r: r["source"].__setitem__("observer", {"isSuperuser": False, "bypassRls": False}),
                                 "the observer must bypass RLS"),
    "baseline swapped": (lambda r: r["source"].__setitem__("baseline", {"accepted": []}),
                         "source.baseline differs from provenance.baselineSha256"),
}


@pytest.mark.parametrize("name", sorted(BINDING_REFUSALS))
def test_validation_refuses_a_receipt_not_bound_to_one_snapshot(name):
    mutate, text = BINDING_REFUSALS[name]
    receipt = _build()
    mutate(receipt)
    if name not in ("a reader dropped",):
        try:
            _rebind(receipt)  # even a consistently re-bound forgery must fail
        except (KeyError, TypeError):
            pass
    with pytest.raises(ValueError, match=__import__("re").escape(text)):
        tool.validate_o7_receipt(receipt)


def test_building_from_a_drifted_catalogue_is_refused():
    snapshot = _snapshot()
    snapshot["catalogueLatestSha256"] = "d" * 64
    with pytest.raises(ValueError, match="catalogue changed"):
        _build(snapshot)


def test_an_edited_row_or_observation_is_refused():
    snapshot = _snapshot()
    _kernel(snapshot)["bypassrls"] = True
    receipt = _build(snapshot)
    upgraded = deepcopy(receipt)
    upgraded["observations"]["O7"].update({"status": "RECORDED_ONLY"})
    upgraded["verdict"] = "NOT_OBSERVED"
    with pytest.raises(ValueError, match="differs from the row recomputed"):
        tool.validate_o7_receipt(upgraded)
    hidden = deepcopy(receipt)
    _kernel(hidden)["bypassrls"] = False
    hidden["observations"]["O7"] = tool.o7_outcome(hidden["observation"], target_class="disposable_fixture",
                                                   tenant_guc_defaults=0, baseline=BASELINE)
    hidden["verdict"] = "NOT_OBSERVED"
    with pytest.raises(ValueError, match="binding mismatch"):
        tool.validate_o7_receipt(hidden)


@pytest.mark.parametrize("mutate, text", [
    (lambda r: r.update({"verdict": "PASS", "acceptanceClaim": True}), "verdict was not recomputed"),
    (lambda r: r["observations"]["O7"].__setitem__("status", "MEASURED_PASS"), "verdict was not recomputed"),
    (lambda r: (r["observations"]["O7"].__setitem__("status", "MEASURED_PASS"),
                r.update({"verdict": "PASS", "acceptanceClaim": True})), "cannot claim PASS"),
    (lambda r: r["observations"]["O7"].__setitem__("status", "BLOCKED_EXTERNAL"), "record-only vocabulary"),
    (lambda r: r.__setitem__("doneEvidence", True), "never done evidence"),
    (lambda r: r["provenance"].__setitem__("workingTreeClean", False), "source tree must be clean"),
    (lambda r: r.__setitem__("schemaVersion", "s08-o7-rls-receipt:0"), "schemaVersion"),
    (lambda r: r["source"].__setitem__("targetClass", "operational"), "targetClass"),
    (lambda r: r["source"].__setitem__("dsn", "postgresql://x"), "source keys differ"),
    (lambda r: r["observations"].__setitem__("O3", {"status": "NOT_OBSERVED"}), "O7 observation only"),
])
def test_closed_schema_refusals(mutate, text):
    receipt = _build()
    mutate(receipt)
    with pytest.raises(ValueError, match=text):
        tool.validate_o7_receipt(receipt)


def test_the_receipt_names_no_tenant_or_database():
    snapshot = _snapshot()
    text = json.dumps(_build(snapshot)) + tool.render_o7_markdown(_build(snapshot))
    assert "tenant_a\": \"" not in text and "random_tenant" not in text
    assert "inv_rls_" not in text and "postgresql://" not in text


# ---------------------------------------------------------------------------
# receipt versions: v2 attests the freeze, v1 (a2a2a466) is verified as v1
# ---------------------------------------------------------------------------

def test_the_genuine_v1_receipt_verifies_under_v1_rules():
    payload = tool.read_o7_input(V1_RECEIPT)
    assert payload["schemaVersion"] == "s08-o7-rls-receipt:1"
    assert payload["codeSha"] == "a2a2a46693eff14a354e24d4197110bc3444a538"
    assert "catalogueLocks" not in payload["source"] and "sessionBounds" not in payload["source"]
    tool.validate_o7_receipt(payload)
    row = tool.check_o7_input(payload)
    assert row == payload["observations"]["O7"] and row["status"] == "RECORDED_ONLY"
    assert tool.o7_receipt_note(payload).startswith("s08-o7-rls-receipt:1, historical: verified under v1 rules")


@pytest.mark.parametrize("mutate, text", [
    (lambda r: r["observations"]["O7"].__setitem__("status", "MEASURED_FAIL"), "verdict was not recomputed"),
    (lambda r: r["source"].__setitem__("catalogueLatestSha256", "d" * 64), "catalogue changed"),
    (lambda r: r["source"].__setitem__("catalogueLocks", {}), "source keys differ"),
    (lambda r: r.__setitem__("schemaVersion", "s08-o7-rls-receipt:2"), "source keys differ"),
    (lambda r: r["source"]["tenants"].__setitem__("known", 3), "binding mismatch"),
], ids=["row", "drift", "v2 field", "relabelled v2", "edited"])
def test_an_edited_or_relabelled_v1_receipt_is_refused(mutate, text):
    payload = tool.read_o7_input(V1_RECEIPT)
    mutate(payload)
    with pytest.raises(ValueError, match=text):
        tool.validate_o7_receipt(payload)


def test_a_v2_receipt_relabelled_v1_is_refused():
    receipt = _build()
    receipt["schemaVersion"] = tool.O7_SCHEMA_VERSION_V1
    with pytest.raises(ValueError, match="source keys differ"):
        tool.validate_o7_receipt(receipt)


def test_v1_and_v2_score_a_failed_probe_by_their_own_rules():
    snapshot = _snapshot()
    _kernel(snapshot)["scopeUnset"]["inv.tenants"] = {"denied": "55P03"}
    v2 = _build(snapshot)
    assert v2["schemaVersion"] == "s08-o7-rls-receipt:2"
    assert v2["observations"]["O7"]["status"] == "NOT_OBSERVED"
    assert "inv_kernel probes failed instead of being denied: inv.tenants 55P03" in v2["observations"]["O7"]["reason"]
    v1 = _as_v1(v2)
    tool.validate_o7_receipt(v1)
    assert v1["observations"]["O7"]["status"] == "RECORDED_ONLY"
    forged = deepcopy(v1)
    forged["observations"]["O7"] = deepcopy(v2["observations"]["O7"])
    forged["verdict"] = v2["verdict"]
    forged["source"]["inputBindingSha256"] = tool._o7_binding(forged)
    with pytest.raises(ValueError, match="differs from the row recomputed"):
        tool.validate_o7_receipt(forged)


def test_verify_cli_reports_the_v1_receipt_as_historical():
    env = {**os.environ, "PYTHONUTF8": "1"}
    result = subprocess.run([sys.executable, str(ROOT / "tools/collect_rls_evidence.py"), "--o7-verify",
                             str(V1_RECEIPT)], cwd=ROOT, env=env, capture_output=True, text=True)
    assert result.returncode == 3, result.stderr
    first, second = result.stdout.splitlines()[:2]
    assert first.startswith("O7 RECORDED_ONLY: ")
    assert second.startswith("input: s08-o7-rls-receipt:1, historical: verified under v1 rules")


def test_the_cli_refuses_an_operator_target_and_an_undeclared_cluster(tmp_path):
    env = {k: v for k, v in os.environ.items() if k not in ("INV_AUDIT_DSN", "INV_TEST_ADMIN_DSN")}
    env["PYTHONUTF8"] = "1"
    script = str(ROOT / "tools/collect_rls_evidence.py")
    operator = subprocess.run([sys.executable, script, "--o7", "--out-dir", str(tmp_path / "a"), "--dsn",
                               "postgresql://nobody:nothing@127.0.0.1:1/none"], cwd=ROOT, env=env,
                              capture_output=True, text=True)
    assert operator.returncode == 2 and "is not authorised" in operator.stderr
    assert "nothing" not in operator.stderr and not (tmp_path / "a").exists()
    undeclared = subprocess.run([sys.executable, script, "--o7", "--disposable", "--out-dir", str(tmp_path / "b")],
                                cwd=ROOT, env={**env, "INV_TEST_ADMIN_DSN": "postgresql://nobody@127.0.0.1:1/x"},
                                capture_output=True, text=True)
    assert undeclared.returncode == 2 and "--authorize-catalogue-freeze must declare" in undeclared.stderr
    assert not (tmp_path / "b").exists()


def test_collection_refuses_without_an_authority_and_unbounded_settings():
    with pytest.raises(tool.O7Unavailable, match="needs an O7FreezeAuthority"):
        tool.collect_o7_snapshot("postgresql://nobody@127.0.0.1:1/x", authority=None)
    authority = tool.O7FreezeAuthority("inv_rls_" + "0" * 32)
    assert "inv_rls_" not in repr(authority)
    for kwargs in ({"lock_timeout": "0"}, {"statement_timeout": "0"}, {"capture_deadline_s": 0},
                   {"capture_deadline_s": 10_000}, {"lock_timeout": "forever"}):
        with pytest.raises(ValueError):
            tool.collect_o7_snapshot("postgresql://nobody@127.0.0.1:1/x", authority=authority, **kwargs)
    with pytest.raises(tool.O7Unavailable, match="explicit declaration"):
        tool.authorize_o7_catalogue_freeze("postgresql://nobody@127.0.0.1:1/x", dedicated_cluster=False)


# ---------------------------------------------------------------------------
# historical inputs
# ---------------------------------------------------------------------------

class _Cancelled(Exception):
    def __init__(self, sqlstate: str):
        super().__init__(sqlstate)
        self.sqlstate = sqlstate


class _RecordingSession:
    def __init__(self):
        self.statements: list[str] = []

    def execute(self, query, params=None):
        from psycopg import sql

        self.statements.append(query.as_string(None) if isinstance(query, sql.Composable) else query)


def _synthetic_budget(seconds: int, statement_ms: int, now: list[float]):
    budget = tool._O7Budget(seconds, statement_ms)
    budget._clock = lambda: now[0]
    budget.start()
    return budget


def test_the_deadline_cap_is_rounded_up_and_marks_only_capped_statements():
    now = [100.0]
    budget, raw = _synthetic_budget(20, 30_000, now), _RecordingSession()
    budget.before(raw)  # 20s left, under the 30s statement bound: capped
    assert raw.statements == ["SET statement_timeout = '20000ms'"] and budget.capped
    now[0] = 119.0004  # 0.9996s left: never cancelled before the deadline (ceil, not floor)
    budget.before(raw)
    assert raw.statements[-1] == "SET statement_timeout = '1000ms'" and budget.capped
    now[0] = 119.99999  # a sliver left still gives at least 1ms
    budget.before(raw)
    assert raw.statements[-1] == "SET statement_timeout = '1ms'"
    roomy, raw = _synthetic_budget(600, 30_000, now), _RecordingSession()
    roomy.before(raw)  # 600s left: the statement's own bound is the tighter one
    assert raw.statements == [] and not roomy.capped
    now[0] = 1_000.0
    with pytest.raises(tool.O7Unavailable, match="passed its 20s capture deadline at a protected statement"):
        budget.before(raw)
    assert not budget.capped


def test_only_a_statement_cancelled_under_the_deadline_cap_is_the_deadline():
    """Classification by cause, never by reading the clock after the error."""
    now = [0.0]
    capped, raw = _synthetic_budget(5, 30_000, now), _RecordingSession()
    capped.before(raw)
    now[0] = 4.9999  # the cancellation arrived just before the client's clock reached the deadline
    assert capped.cut(_Cancelled("57014"))
    for other in ("55P03", "25P03", "40P01"):  # lock, idle and deadlock bounds are independent of it
        assert not capped.cut(_Cancelled(other))
    assert not capped.cut(RuntimeError("no sqlstate"))
    independent, raw = _synthetic_budget(600, 3_000, now), _RecordingSession()
    independent.before(raw)
    now[0] = 10_000.0  # the clock passed the deadline while the statement's own 3s bound ran out
    assert not independent.cut(_Cancelled("57014"))


def test_an_early_cancellation_is_never_reported_as_the_deadline():
    """87a68b1a review: a pg_cancel_backend under the deadline cap was reported as the
    deadline.  57014 alone cannot tell them apart; how long the statement ran can."""
    now = [0.0]
    capped, raw = _synthetic_budget(20, 30_000, now), _RecordingSession()
    capped.before(raw)  # capped at 20s
    now[0] = 0.5  # cancelled 0.5s in
    assert capped.cause(_Cancelled("57014")) == "cancelled" and not capped.cut(_Cancelled("57014"))
    message = capped.describe_cancel(_Cancelled("57014"))
    assert message == "was cancelled (57014) after 0.500s, before its 20.000s bound expired"
    assert "deadline" not in message
    now[0] = 19.96  # within the timer slack of the cap: the cap expired
    assert capped.cause(_Cancelled("57014")) == "deadline"
    uncapped, raw = _synthetic_budget(600, 30_000, now), _RecordingSession()
    uncapped.before(raw)  # the session's own 30s bound
    now[0] += 1.0
    assert uncapped.cause(_Cancelled("57014")) == "cancelled"
    now[0] += 29.0
    assert uncapped.cause(_Cancelled("57014")) == "statement-timeout"
    assert uncapped.cause(_Cancelled("55P03")) is None


@pytest.mark.parametrize("sqlstate, raised", [
    ("42501", False), ("22P02", False), ("42P01", False),  # refusals for the role: denials
    ("57014", True), ("57P01", True), ("55P03", True), ("25P03", True), ("40P01", True),
    ("40001", True), ("08006", True), ("53200", True), ("58030", True), ("XX000", True), (None, True),
])
def test_a_probe_records_only_refusals_as_denials(sqlstate, raised):
    error = _Cancelled(sqlstate)
    if raised:
        with pytest.raises(_Cancelled):
            tool._probe_denial(error)
    else:
        assert tool._probe_denial(error) == {"denied": sqlstate}


def test_the_committed_historical_outputs_exist():
    assert len(HISTORICAL) == 4


@pytest.mark.parametrize("path", HISTORICAL, ids=lambda p: p.name)
def test_historical_collector_outputs_support_not_observed_only(path):
    payload = tool.read_o7_input(path)
    row = tool.check_o7_input(payload)
    assert row["status"] == "NOT_OBSERVED"
    assert f"its own verdict: {payload['verdict']}, not re-scored" in row["reason"]
    assert "names no database identity or snapshot" in row["reason"]
    assert row["operationalStatus"] == "NOT_OBSERVED"


def test_a_historical_pass_is_not_promoted_and_a_violation_is_not_rescored():
    verdicts = {tool.read_o7_input(p)["verdict"] for p in HISTORICAL}
    assert verdicts == {"PASS", "VIOLATIONS"}
    for path in HISTORICAL:
        assert tool.check_o7_input(tool.read_o7_input(path))["status"] == "NOT_OBSERVED"


@pytest.mark.parametrize("payload", [
    {"schemaVersion": "s08-o9-denial-probe-receipt:2"}, {"collector": "tools/other.py", "roles": {}}, [], "x",
])
def test_unknown_inputs_are_refused(payload):
    with pytest.raises(ValueError):
        tool.check_o7_input(payload)


def test_duplicate_keys_are_refused(tmp_path):
    path = tmp_path / "dup.json"
    path.write_text('{"collector": "tools/collect_rls_evidence.py", "roles": {}, "verdict": "PASS", '
                    '"verdict": "VIOLATIONS"}', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        tool.read_o7_input(path)


def test_verify_cli_classifies_historical_and_refuses_garbage(tmp_path):
    env = {**os.environ, "PYTHONUTF8": "1"}
    ok = subprocess.run([sys.executable, str(ROOT / "tools/collect_rls_evidence.py"), "--o7-verify",
                         str(HISTORICAL[0])], cwd=ROOT, env=env, capture_output=True, text=True)
    assert ok.returncode == 3 and ok.stdout.startswith("O7 NOT_OBSERVED: pre-O7"), ok.stderr
    garbage = tmp_path / "g.json"
    garbage.write_text("{}", encoding="utf-8")
    bad = subprocess.run([sys.executable, str(ROOT / "tools/collect_rls_evidence.py"), "--o7-verify",
                          str(garbage)], cwd=ROOT, env=env, capture_output=True, text=True)
    assert bad.returncode == 2 and "O7 input refused" in bad.stderr
    missing = subprocess.run([sys.executable, str(ROOT / "tools/collect_rls_evidence.py"), "--o7",
                              "--dsn", "postgresql://nobody@127.0.0.1:1/none"], cwd=ROOT, env=env,
                             capture_output=True, text=True)
    assert missing.returncode == 2 and "--out-dir is required" in missing.stderr
    assert ok.stdout.splitlines()[1] == "input: pre-O7 collector output"


# ---------------------------------------------------------------------------
# real PostgreSQL
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def o7_db():
    admin = os.getenv("INV_TEST_ADMIN_DSN")
    if not admin:
        if os.getenv("CI"):
            pytest.fail("CI requires INV_TEST_ADMIN_DSN; DB tests must not be skipped")
        pytest.skip("Set INV_TEST_ADMIN_DSN to a disposable PostgreSQL 16+ test server")

    class Redacted(dict):  # pytest prints fixture values on failure: never show the DSN
        def __repr__(self):
            return "<o7_db dsn=redacted>"

    with tool.disposable_database(admin) as (owner, tenant_a):
        import psycopg

        with psycopg.connect(owner) as conn:
            other = conn.execute("SELECT tenant_id::text FROM inv.tenants WHERE tenant_id <> %s",
                                 (tenant_a,)).fetchone()[0]
        authority = tool.authorize_o7_catalogue_freeze(owner, dedicated_cluster=True)
        yield Redacted(owner=owner, tenant_a=tenant_a, other=other, authority=authority)


def _collect(o7_db, **kwargs) -> dict:
    return tool.collect_o7_snapshot(o7_db["owner"], o7_db["tenant_a"], authority=o7_db["authority"], **kwargs)


def _side(dsn: str):
    import psycopg

    conn = psycopg.connect(dsn, autocommit=True)
    conn.execute("SET lock_timeout = '5s'")
    return conn


def _project(conn, tenant: str) -> str:
    project_id = "prj_" + uuid4().hex[:26].upper()
    conn.execute("INSERT INTO public.projects(project_id, tenant_id, code, display_name) VALUES (%s, %s, %s, 'O7')",
                 (project_id, tenant, "o7-" + uuid4().hex[:12]))
    return project_id


def _receipt(snapshot: dict) -> dict:
    return tool.build_o7_receipt(snapshot, provenance=PROVENANCE, target_class="disposable_fixture",
                                 dsn_environment="INV_TEST_ADMIN_DSN", baseline=BASELINE)


@pytest.mark.postgres
def test_real_pg_inv_app_and_inv_kernel_are_measured_in_one_snapshot(o7_db, tmp_path):
    events: list[str] = []
    snapshot = _collect(o7_db, on_event=events.append)
    assert events == ["snapshot-acquired", "reader-started:inv_app", "reader-measured:inv_app",
                      "reader-started:inv_kernel", "reader-measured:inv_kernel"]
    receipt = _receipt(snapshot)
    row = receipt["observations"]["O7"]
    assert row["status"] == "RECORDED_ONLY", row["reason"]
    assert receipt["verdict"] == "NOT_OBSERVED" and receipt["acceptanceClaim"] is False
    database = receipt["source"]["database"]
    assert database["transactionIsolation"] == "repeatable read" and database["transactionReadOnly"] == "on"
    assert receipt["source"]["catalogueSha256"] == receipt["source"]["catalogueLatestSha256"]
    assert receipt["source"]["observer"]["isSuperuser"] is True
    for role in ("inv_app", "inv_kernel"):
        report = receipt["observation"]["roles"][role]
        assert report["present"] and report["superuser"] is False and report["bypassrls"] is False
        assert report["snapshotSha256"] == {"start": database["snapshotSha256"], "end": database["snapshotSha256"]}
        transaction = receipt["source"]["transactionSha256"]
        assert report["transactionSha256"] == {"start": transaction, "end": transaction}
        assert sorted(report["tables"]) == receipt["observation"]["table_census"]["tables"]
        assert all(tool._o7_rows(cell) == 0 for cell in report["scopeUnset"].values())
        assert row["metrics"]["exercisedTables"][role] >= 1
    assert row["metrics"]["readersPresent"] == 2 and row["metrics"]["violationCount"] == 0
    assert row["metrics"]["tenantScopedTables"] == len(receipt["observation"]["roles"]["inv_app"]["scopeUnset"])
    projects = receipt["observation"]["roles"]["inv_app"]["tables"]["public.projects"]
    assert projects["visible"]["guc_tenant_a"] == {"rows": 1} and projects["visible"]["identity"]["match"] is True
    kernel_tenants = receipt["observation"]["roles"]["inv_kernel"]["tables"]["inv.tenants"]
    assert "visible" in kernel_tenants and kernel_tenants["visible"]["guc_unset"] == {"rows": 0}
    assert tool.check_o7_input(receipt) == row
    oe = tool._o7_oe()
    json_path, md_path = oe.write_evidence(receipt, tmp_path, "o7", render_markdown=tool.render_o7_markdown)
    text = json_path.read_text(encoding="utf-8") + md_path.read_text(encoding="utf-8")
    assert o7_db["owner"] not in text and o7_db["tenant_a"] not in text and o7_db["other"] not in text
    tool.validate_o7_receipt(json.loads(json_path.read_text(encoding="utf-8")))


@pytest.mark.postgres
def test_real_pg_a_concurrent_commit_splits_the_legacy_report_but_not_the_snapshot(o7_db, monkeypatch):
    """The same commit, landing after the ground truth and before inv_app's probe, makes the
    multi-transaction report describe two database states; the O7 snapshot describes one."""
    side = _side(o7_db["owner"])
    inserted: list[str] = []
    original = tool._visibility

    def racing(conn, role, table, tenant_a, random_tenant):
        if role == "inv_app" and table["name"] == "projects" and not inserted:
            inserted.append(_project(side, o7_db["tenant_a"]))
        return original(conn, role, table, tenant_a, random_tenant)

    try:
        monkeypatch.setattr(tool, "_visibility", racing)
        legacy = tool.collect(o7_db["owner"], ("inv_app",), o7_db["tenant_a"])
        legacy_projects = legacy["roles"]["inv_app"]["tables"]["public.projects"]["visible"]
        assert legacy["ground_truth"]["public.projects"]["tenant_a"] == {"rows": 1}
        assert legacy_projects["guc_tenant_a"] == {"rows": 2}  # a state the truth never saw
        side.execute("DELETE FROM public.projects WHERE project_id = ANY(%s)", (inserted,))
        inserted.clear()
        monkeypatch.setattr(tool, "_visibility", original)

        def commit_between(name):
            if name in ("snapshot-acquired", "reader-measured:inv_app"):
                inserted.append(_project(side, o7_db["tenant_a"]))
                inserted.append(_project(side, o7_db["other"]))

        snapshot = _collect(o7_db, on_event=commit_between)
    finally:
        monkeypatch.setattr(tool, "_visibility", original)
        if inserted:
            side.execute("DELETE FROM public.projects WHERE project_id = ANY(%s)", (inserted,))
        side.close()
    assert len(inserted) >= 4
    receipt = _receipt(snapshot)
    assert receipt["observations"]["O7"]["status"] == "RECORDED_ONLY"
    projects = receipt["observation"]["roles"]["inv_app"]["tables"]["public.projects"]["visible"]
    assert receipt["observation"]["ground_truth"]["public.projects"] == {
        "total": {"rows": 2}, "tenant_a": {"rows": 1}, "other_tenants": {"rows": 1}}
    assert projects["guc_tenant_a"] == {"rows": 1} and projects["identity"]["match"] is True
    snap = receipt["source"]["database"]["snapshotSha256"]
    for role in ("inv_app", "inv_kernel"):
        assert receipt["observation"]["roles"][role]["snapshotSha256"] == {"start": snap, "end": snap}


class _Attempt(threading.Thread):
    """Catalogue statements run from another session, change first and its undo after
    ``undo_gate``; each statement records the database clock once it has committed."""

    def __init__(self, dsn: str, change: str, undo: str):
        super().__init__(daemon=True)
        self.dsn, self.change, self.undo = dsn, change, undo
        self.pid: int | None = None
        self.ready = threading.Event()
        self.undo_gate = threading.Event()
        self.committed: list = []
        self.error: BaseException | None = None

    def run(self):
        import psycopg

        try:
            with psycopg.connect(self.dsn, autocommit=True) as conn:
                conn.execute("SET lock_timeout = '120s'")
                self.pid = conn.info.backend_pid
                self.ready.set()
                conn.execute(self.change)
                self.committed.append(conn.execute("SELECT clock_timestamp()").fetchone()[0])
                self.undo_gate.wait(60)
                conn.execute(self.undo)
                self.committed.append(conn.execute("SELECT clock_timestamp()").fetchone()[0])
        except BaseException as error:  # noqa: BLE001 - reported by the test
            self.error = error
            self.ready.set()


def _waits_on_a_lock(dsn, pid: int, seconds: float = 10.0) -> bool:
    """``dsn`` may be an open autocommit connection: a new login can itself queue behind a
    catalogue lock request."""
    import contextlib

    import psycopg

    opened = psycopg.connect(dsn, autocommit=True) if isinstance(dsn, str) else contextlib.nullcontext(dsn)
    with opened as conn:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            row = conn.execute("SELECT wait_event_type FROM pg_stat_activity WHERE pid = %s", (pid,)).fetchone()
            if row is not None and row[0] == "Lock":
                return True
            time.sleep(0.05)
    return False


def _db_time(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)


TRANSIENT_CHANGES = {
    # The HOLD at a2a2a466: a privilege granted to inv_kernel while it is probed and
    # revoked before the read ends left the before/after digests equal.
    # Tables inv_kernel holds no privilege on, so the REVOKE restores exactly.
    "inv_kernel-table-grant": ("GRANT SELECT ON public.approvals TO inv_kernel",
                               "REVOKE SELECT ON public.approvals FROM inv_kernel"),
    "inv_kernel-column-grant": ("GRANT SELECT (tenant_id) ON public.artifacts TO inv_kernel",
                                "REVOKE SELECT (tenant_id) ON public.artifacts FROM inv_kernel"),
    "inv_kernel-bypassrls": ("ALTER ROLE inv_kernel BYPASSRLS", "ALTER ROLE inv_kernel NOBYPASSRLS"),
    # A membership row inserted and deleted again leaves no tuple behind to compare.
    "inv_kernel-membership": ("GRANT inv_app TO inv_kernel", "REVOKE inv_app FROM inv_kernel"),
    "restrictive-policy": ("CREATE POLICY o7_hide ON public.projects AS RESTRICTIVE FOR SELECT TO inv_app "
                           "USING (false)", "DROP POLICY o7_hide ON public.projects"),
    "tenant-default": ("ALTER DATABASE {db} SET inv.tenant_id = '00000000-0000-0000-0000-000000000001'",
                       "ALTER DATABASE {db} RESET inv.tenant_id"),
}


@pytest.mark.postgres
@pytest.mark.parametrize("name", sorted(TRANSIENT_CHANGES))
@pytest.mark.parametrize("at", ["snapshot-acquired", "reader-started:inv_kernel"])
def test_real_pg_a_transient_catalogue_change_waits_for_the_read(o7_db, name, at):
    """A change committed and restored while inv_kernel is probed must not reach the
    evidence: it waits behind the frozen catalogue and commits only after the read.
    Attempted right after the snapshot too, before the read has locked any table."""
    import psycopg
    from psycopg import sql

    with psycopg.connect(o7_db["owner"], autocommit=True) as conn:
        db = sql.Identifier(conn.execute("SELECT current_database()").fetchone()[0]).as_string(conn)
    change, undo = (s.format(db=db) for s in TRANSIENT_CHANGES[name])
    baseline = _receipt(_collect(o7_db))
    attempt = _Attempt(o7_db["owner"], change, undo)
    observed = {}

    def during(event):
        if event == at:
            attempt.start()
            attempt.ready.wait(10)
            observed["blocked"] = attempt.pid is not None and _waits_on_a_lock(o7_db["owner"], attempt.pid)
        elif event == "reader-measured:inv_kernel":
            attempt.undo_gate.set()
            deadline = time.monotonic() + 10
            while len(attempt.committed) < 2 and not _waits_on_a_lock(o7_db["owner"], attempt.pid, 0.2) \
                    and time.monotonic() < deadline:
                pass

    try:
        snapshot = _collect(o7_db, on_event=during)
    finally:
        attempt.undo_gate.set()
        if attempt.ident is not None:
            attempt.join(90)
    assert attempt.error is None, repr(attempt.error)
    assert observed["blocked"] is True, "the catalogue change was not held back by the read"
    receipt = _receipt(snapshot)
    upper = _db_time(receipt["source"]["databaseUpperBoundAt"])
    assert len(attempt.committed) == 2 and all(at > upper for at in attempt.committed), (
        attempt.committed, upper)
    row = receipt["observations"]["O7"]
    assert row["status"] == "RECORDED_ONLY", row["reason"]
    assert receipt["source"]["catalogueLocks"]["end"] == sorted(tool.O7_CATALOGUE_LOCKS)
    # The evidence is the catalogue of the snapshot, exactly as before the attempt.
    assert receipt["source"]["catalogueSha256"] == baseline["source"]["catalogueSha256"]
    for role in ("inv_app", "inv_kernel"):
        now, before = (dict(r["observation"]["roles"][role]) for r in (receipt, baseline))
        for report in (now, before):
            report.pop("snapshotSha256"), report.pop("transactionSha256")
        assert now == before, role
    kernel = receipt["observation"]["roles"]["inv_kernel"]
    assert kernel["bypassrls"] is False and "inv_app" not in kernel["member_of"]
    assert kernel["tables"]["public.approvals"]["privileges"] == NO_PRIVILEGE
    assert receipt["source"]["tenantGucDefaults"] == 0
    tool.validate_o7_receipt(receipt)
    # and the change really happened, after the read, and was undone exactly
    after = _collect(o7_db)
    assert after["catalogueSha256"] == baseline["source"]["catalogueSha256"]


@pytest.mark.postgres
def test_real_pg_a_change_written_before_the_read_and_committed_during_it_is_refused(o7_db):
    """Catalogue writers release the catalogue lock once the row is written, so a GRANT
    written before the read can commit while inv_kernel is probed.  Its restore is a new
    write and waits for the read, so the end-of-read digest sees the grant and refuses."""
    import psycopg

    writer = psycopg.connect(o7_db["owner"])
    writer.execute("GRANT SELECT ON public.approvals TO inv_kernel")  # written, not committed
    attempt = _Attempt(o7_db["owner"], "REVOKE SELECT ON public.approvals FROM inv_kernel", "SELECT 1")
    observed = {}

    def during(event):
        if event == "reader-started:inv_kernel":
            writer.commit()
            attempt.start()
            attempt.ready.wait(10)
            observed["restore blocked"] = _waits_on_a_lock(o7_db["owner"], attempt.pid)
            attempt.undo_gate.set()

    try:
        with pytest.raises(tool.O7Unavailable, match="the latest committed catalogue differs"):
            _collect(o7_db, on_event=during)
    finally:
        writer.rollback()
        writer.close()
        attempt.undo_gate.set()
        if attempt.is_alive() or attempt.ident:
            attempt.join(90)
    assert attempt.error is None and observed["restore blocked"] is True
    assert _receipt(_collect(o7_db))["observations"]["O7"][
        "status"] == "RECORDED_ONLY"


@pytest.mark.postgres
def test_real_pg_a_catalogue_writer_holding_its_lock_refuses_the_read(o7_db):
    import psycopg

    with psycopg.connect(o7_db["owner"]) as writer:
        writer.execute("ALTER ROLE inv_kernel BYPASSRLS")  # holds pg_authid ROW EXCLUSIVE until commit
        try:
            with pytest.raises(tool.O7Unavailable, match=r"the catalogue could not be frozen \(55P03\)"):
                _collect(o7_db, lock_timeout="1s")
        finally:
            writer.rollback()
    assert _receipt(_collect(o7_db))["observations"]["O7"][
        "status"] == "RECORDED_ONLY"


@pytest.mark.postgres
def test_real_pg_a_table_created_before_the_locks_but_after_the_listing_is_refused(o7_db, monkeypatch):
    """The tables are listed before the snapshot so they can be locked before it; a table
    committed in between is in the snapshot but unlocked, so the read is refused."""
    import psycopg

    freeze = tool._o7_freeze_catalogue

    def late_table(conn, tables):
        with psycopg.connect(o7_db["owner"], autocommit=True) as other:
            other.execute("CREATE TABLE public.o7_late (tenant_id uuid)")
        return freeze(conn, tables)

    monkeypatch.setattr(tool, "_o7_freeze_catalogue", late_table)
    try:
        with pytest.raises(tool.O7Unavailable, match="the tables changed while the read was locking them"):
            _collect(o7_db)
    finally:
        with psycopg.connect(o7_db["owner"], autocommit=True) as other:
            other.execute("DROP TABLE IF EXISTS public.o7_late")


@pytest.mark.postgres
def test_real_pg_a_bypassrls_observer_that_cannot_lock_the_catalogue_is_refused(o7_db):
    """BYPASSRLS gives a complete ground truth but not the right to lock the system
    catalogues, and an unfrozen catalogue is not O7 evidence."""
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo

    observer = "o7_observer_" + uuid4().hex[:12]
    with psycopg.connect(o7_db["owner"], autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN BYPASSRLS").format(sql.Identifier(observer)))
        conn.execute(sql.SQL("GRANT {} TO current_user").format(sql.Identifier(observer)))
    try:
        dsn = make_conninfo(o7_db["owner"], options=f"-c role={observer}")
        with psycopg.connect(dsn) as conn:
            assert conn.execute("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user"
                                ).fetchone() == (False, True)
        with pytest.raises(tool.O7Unavailable, match=r"the catalogue could not be frozen \(42501\)"):
            tool.collect_o7_snapshot(dsn, o7_db["tenant_a"], authority=o7_db["authority"])
    finally:
        with psycopg.connect(o7_db["owner"], autocommit=True) as conn:
            conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(observer)))


@pytest.mark.postgres
def test_real_pg_an_unprotected_tenant_table_with_real_rows_is_measured_fail(o7_db):
    import psycopg

    with psycopg.connect(o7_db["owner"], autocommit=True) as conn:
        conn.execute("CREATE TABLE public.o7_leak (id int PRIMARY KEY, tenant_id uuid NOT NULL)")
        try:
            conn.execute("INSERT INTO public.o7_leak VALUES (1, %s), (2, %s), (3, %s)",
                         (o7_db["tenant_a"], o7_db["other"], o7_db["other"]))
            conn.execute("GRANT SELECT ON public.o7_leak TO inv_app")
            receipt = _receipt(_collect(o7_db))
        finally:
            conn.execute("DROP TABLE public.o7_leak")
    row = receipt["observations"]["O7"]
    assert row["status"] == "MEASURED_FAIL" and receipt["verdict"] == "FAIL"
    rules = {(v["rule"], v["role"], v["table"]) for v in row["violations"]}
    assert {("E2", "inv_app", "public.o7_leak"), ("E3", "inv_app", "public.o7_leak"),
            ("E4", "inv_app", "public.o7_leak"), ("E5", "inv_app", "public.o7_leak")} <= rules
    assert receipt["observation"]["roles"]["inv_app"]["scopeUnset"]["public.o7_leak"] == {"rows": 3}
    assert receipt["observation"]["roles"]["inv_kernel"]["scopeUnset"]["public.o7_leak"] == {"denied": "42501"}
    assert row["metrics"]["scopeUnsetVisibleRows"] == 3
    assert "inv_app sees 3 rows with inv.tenant_id unset in 1 tenant-scoped tables: public.o7_leak" in row["reason"]
    assert row["mismatches"] == []  # the catalogue does not claim this table is protected
    tool.validate_o7_receipt(receipt)


@pytest.mark.postgres
def test_real_pg_a_forced_rls_table_whose_policy_opens_rows_is_a_mismatch(o7_db):
    import psycopg

    with psycopg.connect(o7_db["owner"], autocommit=True) as conn:
        conn.execute("CREATE POLICY o7_open ON public.projects FOR SELECT TO inv_app USING (true)")
        try:
            receipt = _receipt(_collect(o7_db))
        finally:
            conn.execute("DROP POLICY o7_open ON public.projects")
    row = receipt["observations"]["O7"]
    entry = receipt["observation"]["roles"]["inv_app"]["tables"]["public.projects"]
    assert entry["rls_enabled"] and entry["rls_forced"] and "o7_open" in [p["name"] for p in entry["policies"]]
    assert row["status"] == "MEASURED_FAIL"
    assert ({"role": "inv_app", "table": "public.projects",
             "detail": "catalogue reports enabled+forced RLS with policies, yet the rows show 2 rows with "
                      "inv.tenant_id unset; 1 rows of other tenants under tenant A; 2 rows under an unknown "
                      "tenant; a row set under tenant A that differs from the owner's tenant-A rows"}
            in row["mismatches"])
    assert {("E3", "inv_app", "public.projects"), ("E4", "inv_app", "public.projects")} <= {
        (v["rule"], v["role"], v["table"]) for v in row["violations"]}


@pytest.mark.postgres
def test_real_pg_inv_kernel_bypassrls_is_measured_fail(o7_db):
    import psycopg

    with psycopg.connect(o7_db["owner"], autocommit=True) as conn:
        conn.execute("ALTER ROLE inv_kernel BYPASSRLS")
        try:
            receipt = _receipt(_collect(o7_db))
        finally:
            conn.execute("ALTER ROLE inv_kernel NOBYPASSRLS")
    row = receipt["observations"]["O7"]
    assert row["status"] == "MEASURED_FAIL"
    assert "inv_kernel has superuser=False bypassrls=True" in row["reason"]
    assert ("E1", "inv_kernel") in {(v["rule"], v["role"]) for v in row["violations"]}


@pytest.mark.postgres
def test_real_pg_a_database_default_tenant_is_measured_fail(o7_db):
    import psycopg
    from psycopg import sql

    with psycopg.connect(o7_db["owner"], autocommit=True) as conn:
        db = sql.Identifier(conn.execute("SELECT current_database()").fetchone()[0])
        conn.execute(sql.SQL("ALTER DATABASE {} SET inv.tenant_id = {}").format(db, sql.Literal(o7_db["tenant_a"])))
        try:
            receipt = _receipt(_collect(o7_db))
        finally:
            conn.execute(sql.SQL("ALTER DATABASE {} RESET inv.tenant_id").format(db))
    row = receipt["observations"]["O7"]
    assert row["status"] == "MEASURED_FAIL"
    assert receipt["source"]["tenantGucDefaults"] == 1
    assert receipt["observation"]["roles"]["inv_app"]["scopeUnsetValueSet"] is True
    assert "1 pg_db_role_setting entries set inv.tenant_id by default" in row["reason"]
    assert o7_db["tenant_a"] not in json.dumps(receipt)


@pytest.mark.postgres
def test_real_pg_a_legacy_report_of_this_database_is_not_o7_evidence(o7_db, tmp_path):
    observation = tool.collect(o7_db["owner"], ("inv_app", "inv_kernel"), o7_db["tenant_a"])
    violations, accepted = tool.apply_baseline(tool.evaluate(observation), BASELINE)
    unmeasured, _ = tool.apply_baseline(tool.unverified_identities(observation), BASELINE)
    json_path, _ = tool.write_evidence(observation, violations, tmp_path, "legacy", o7_db["owner"], accepted,
                                       unmeasured)
    payload = tool.read_o7_input(json_path)
    assert payload["verdict"] == "PASS"
    row = tool.check_o7_input(payload)
    assert row["status"] == "NOT_OBSERVED" and "its own verdict: PASS, not re-scored" in row["reason"]


@pytest.mark.postgres
def test_real_pg_o7_cli_writes_a_valid_receipt_only_for_the_authorised_fixture(o7_db, tmp_path):
    env = {k: v for k, v in os.environ.items() if k != "INV_AUDIT_DSN"}
    env["PYTHONUTF8"] = "1"
    script = str(ROOT / "tools/collect_rls_evidence.py")
    result = subprocess.run([sys.executable, script, "--o7", "--disposable", "--authorize-catalogue-freeze",
                             "--out-dir", str(tmp_path), "--label", "o7-cli", "--executor", "claude-o7-cli"],
                            cwd=ROOT, env=env, capture_output=True, text=True)
    assert result.returncode == 3, result.stderr[-800:]
    assert result.stdout.startswith("O7 RECORDED_ONLY: verdict=NOT_OBSERVED readers=2 violations=0")
    text = (tmp_path / "o7-cli.json").read_text(encoding="utf-8") + (tmp_path / "o7-cli.md").read_text(encoding="utf-8")
    assert os.environ["INV_TEST_ADMIN_DSN"] not in text and "inv_rls_" not in text
    receipt = json.loads((tmp_path / "o7-cli.json").read_text(encoding="utf-8"))
    assert receipt["schemaVersion"] == "s08-o7-rls-receipt:2"
    assert receipt["source"]["targetClass"] == "disposable_fixture"
    assert receipt["source"]["dsnEnvironment"] == "INV_TEST_ADMIN_DSN"
    assert receipt["source"]["catalogueFreezeAuthority"] == "dedicated-disposable-cluster"
    assert receipt["source"]["sessionBounds"] == {"observer": BOUNDS, "latest": BOUNDS, "captureDeadlineSeconds": 120}
    assert receipt["provenance"]["executor"] == "claude-o7-cli"
    verify = subprocess.run([sys.executable, script, "--o7-verify", str(tmp_path / "o7-cli.json")], cwd=ROOT,
                            env=env, capture_output=True, text=True)
    assert verify.returncode == 3 and verify.stdout.startswith("O7 RECORDED_ONLY"), verify.stderr
    assert "input: s08-o7-rls-receipt:2, catalogue frozen within bounded sessions" in verify.stdout
    again = subprocess.run([sys.executable, script, "--o7", "--disposable", "--authorize-catalogue-freeze",
                            "--out-dir", str(tmp_path), "--label", "o7-cli"], cwd=ROOT, env=env,
                           capture_output=True, text=True)
    assert again.returncode == 2 and "refusing to overwrite" in again.stderr
    # an operator target with real credentials is refused before any connection
    operator = subprocess.run([sys.executable, script, "--o7", "--out-dir", str(tmp_path / "operator"),
                               "--dsn", o7_db["owner"]], cwd=ROOT, env=env, capture_output=True, text=True)
    assert operator.returncode == 2 and "is not authorised" in operator.stderr
    assert not (tmp_path / "operator").exists()


@pytest.mark.postgres
def test_real_pg_both_sessions_are_bounded_before_the_protected_read(o7_db, monkeypatch):
    """The reviewer's control at 59614919 found the second session unbounded (0, 0)."""
    import psycopg

    connect = psycopg.connect
    sessions: list = []

    def observe(*args, **kwargs):
        conn = connect(*args, **kwargs)
        sessions.append(conn)
        return conn

    monkeypatch.setattr(psycopg, "connect", observe)
    pids: list[int] = []
    seen: dict = {}

    def at_snapshot(name):
        if name != "snapshot-acquired":
            return
        observer, latest = sessions[-2:]
        pids.extend(c.info.backend_pid for c in (observer, latest))
        for label, conn in (("observer", observer), ("latest", latest)):
            seen[label] = conn.execute(
                "SELECT current_setting('lock_timeout'), current_setting('statement_timeout'), "
                "current_setting('idle_in_transaction_session_timeout')").fetchone()
        raise RuntimeError("fixture abort")

    with pytest.raises(RuntimeError, match="fixture abort"):
        _collect(o7_db, on_event=at_snapshot)
    assert seen == {"observer": ("10s", "30s", "30s"), "latest": ("10s", "30s", "30s")}
    assert all(c.closed for c in sessions[-2:])
    monkeypatch.undo()
    with psycopg.connect(o7_db["owner"]) as audit:
        assert audit.execute("SELECT count(*) FROM pg_catalog.pg_locks WHERE pid = ANY(%s)",
                             (pids,)).fetchone()[0] == 0
    receipt = _receipt(_collect(o7_db, lock_timeout="7s", statement_timeout="25s", capture_deadline_s=90))
    bounds = {"lockTimeout": "7s", "statementTimeout": "25s", "idleInTransactionSessionTimeout": "25s"}
    assert receipt["source"]["sessionBounds"] == {"observer": bounds, "latest": bounds, "captureDeadlineSeconds": 90}


class _QueuedCatalogueLock(threading.Thread):
    """ACCESS EXCLUSIVE on pg_policy, queued behind the read's SHARE lock.  Lock queues are
    fair, so the second session's end-of-read digest queues behind it in turn: a cycle
    PostgreSQL cannot see, which only the second session's bounds can break.  (pg_policy,
    not pg_proc: a queued request on pg_proc also stalls every new login.)"""

    def __init__(self, dsn: str):
        super().__init__(daemon=True)
        self.dsn, self.pid, self.granted_at, self.error = dsn, None, None, None
        self.ready, self.release = threading.Event(), threading.Event()

    def run(self):
        import psycopg

        try:
            with psycopg.connect(self.dsn) as conn:
                conn.execute("SET lock_timeout = '60s'")
                self.pid = conn.info.backend_pid
                self.ready.set()
                conn.execute("LOCK TABLE pg_catalog.pg_policy IN ACCESS EXCLUSIVE MODE")
                self.granted_at = time.monotonic()
                self.release.wait(30)
                conn.rollback()
        except BaseException as error:  # noqa: BLE001 - reported by the test
            self.error = error
            self.ready.set()


@pytest.mark.postgres
@pytest.mark.parametrize("bounds, sqlstate", [
    ({"lock_timeout": "1s", "statement_timeout": "30s"}, "55P03"),
    ({"lock_timeout": "20s", "statement_timeout": "3s"}, "57014"),
    # neither per-statement bound would end it in time; the capture deadline caps the digest
    ({"lock_timeout": "25s", "statement_timeout": "30s", "capture_deadline_s": 20}, "57014"),
], ids=["lock-timeout", "statement-timeout", "capture-deadline"])
def test_real_pg_a_timed_out_second_session_refuses_and_releases_every_lock(o7_db, bounds, sqlstate):
    import psycopg

    queued = _QueuedCatalogueLock(o7_db["owner"])
    observed = {}
    poll = psycopg.connect(o7_db["owner"], autocommit=True)

    def at_end(event):
        if event == "reader-measured:inv_kernel":
            queued.start()
            queued.ready.wait(10)
            observed["queued"] = _waits_on_a_lock(poll, queued.pid)

    try:
        started = time.monotonic()
        with pytest.raises(tool.O7Unavailable, match=rf"end-of-read catalogue digest did not finish within its "
                                                     rf"bounds \({sqlstate}\)") as refused:
            _collect(o7_db, on_event=at_end, **bounds)
        refused_at = time.monotonic()
        if "capture_deadline_s" in bounds:
            assert refused_at - started <= bounds["capture_deadline_s"] + 2
            assert "20s capture deadline having passed" in str(refused.value)
        deadline = refused_at + 10
        while queued.granted_at is None and queued.error is None and time.monotonic() < deadline:
            time.sleep(0.05)
    finally:
        queued.release.set()
        if queued.ident is not None:
            queued.join(40)
        poll.close()
    assert observed["queued"] is True and queued.error is None, repr(queued.error)
    # the queued writer got its lock only once the refused read had let go of the catalogue
    assert queued.granted_at is not None and queued.granted_at >= started
    assert queued.granted_at - refused_at < 5
    with psycopg.connect(o7_db["owner"], autocommit=True) as audit:
        assert audit.execute("SELECT count(*) FROM pg_stat_activity WHERE application_name LIKE 'inv-o7-%%'"
                             ).fetchone()[0] == 0
    assert _receipt(_collect(o7_db))["observations"]["O7"]["status"] == "RECORDED_ONLY"


class _SyntheticClock:
    """The capture budget's clock under test control: real monotonic time until ``set``;
    from then on it reads ``value`` plus the real time since.  A test can move it past the
    deadline while a statement runs, or, with ``short_by``, make it read just short of the
    end of the cancelled statement's bound when the budget classifies the cancellation --
    the d2f200b1 race (the server's cancellation reaching the client before the client's
    clock reached the deadline), made certain.  ``at_cause`` is its reading then."""

    def __init__(self):
        self.anchor: tuple[float, float, float] | None = None
        self.budgets: list = []
        self.at_cause: float | None = None
        self.short_by: float | None = None

    def set(self, value: float, rate: float = 1.0) -> None:
        self.anchor = (time.monotonic(), value, rate)

    def __call__(self) -> float:
        now = time.monotonic()
        if self.anchor is None:
            return now
        real, value, rate = self.anchor
        return value + (now - real) * rate


def _budget_on(monkeypatch, clock: _SyntheticClock) -> None:
    class Budget(tool._O7Budget):
        def __init__(self, *args):
            super().__init__(*args)
            self._clock = clock
            clock.budgets.append(self)

        def cause(self, error):
            if clock.short_by is not None and self.sent_at is not None:
                clock.set(self.sent_at + self.bound_ms / 1000 - clock.short_by)
            clock.at_cause = self._clock()
            return super().cause(error)

    monkeypatch.setattr(tool, "_O7Budget", Budget)


def _move_clock_while_waiting(clock: _SyntheticClock, poll, pid_of, value_of, seconds: float = 10.0):
    """Once the named session waits (on a lock or in pg_sleep), set the synthetic clock."""
    def run():
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            pid = pid_of()
            if pid is not None and poll.execute(
                    "SELECT wait_event_type IN ('Lock', 'Timeout') FROM pg_stat_activity WHERE pid = %s",
                    (pid,)).fetchone() == (True,):
                time.sleep(0.2)
                clock.set(value_of())
                return
            time.sleep(0.02)

    mover = threading.Thread(target=run, daemon=True)
    mover.start()
    return mover


def _o7_pid(poll, name: str):
    row = poll.execute("SELECT pid FROM pg_stat_activity WHERE application_name = %s", (name,)).fetchone()
    return row[0] if row else None


@pytest.mark.postgres
@pytest.mark.parametrize("path", ["aggregate-deadline", "independent-statement-timeout"])
def test_real_pg_the_end_of_read_digest_is_classified_by_what_cancelled_it(o7_db, monkeypatch, path):
    """The d2f200b1 Python 3.14 failure: the digest, cut by the deadline-capped
    statement_timeout, was reported without the deadline because the client clock had not
    quite reached it when the cancellation arrived.

    aggregate-deadline: 1.5s left (deadline 600s, statement 30s, lock 25s), and the clock
    reading 5ms short of the deadline when the cancellation arrives -- the race, made
    certain -- must still name the deadline.
    independent-statement-timeout: 600s left and a 3s statement timeout; the clock is moved
    past the deadline while the digest waits, yet its own bound ended it, so the deadline is
    not named."""
    import psycopg

    clock = _SyntheticClock()
    _budget_on(monkeypatch, clock)
    queued = _QueuedCatalogueLock(o7_db["owner"])
    poll = psycopg.connect(o7_db["owner"], autocommit=True)
    observed, mover = {}, None
    bounds = ({"lock_timeout": "25s", "statement_timeout": "30s", "capture_deadline_s": 600}
              if path == "aggregate-deadline" else
              {"lock_timeout": "20s", "statement_timeout": "3s", "capture_deadline_s": 600})

    def at_end(event):
        nonlocal mover
        if event != "reader-measured:inv_kernel":
            return
        deadline = clock.budgets[-1].deadline
        if path == "aggregate-deadline":
            clock.set(deadline - 1.5)
            clock.short_by = 0.005
        else:
            clock.set(deadline - 500)
            mover = _move_clock_while_waiting(clock, poll, lambda: _o7_pid(poll, "inv-o7-latest"),
                                              lambda: deadline + 5)
        queued.start()
        queued.ready.wait(10)
        observed["queued"] = _waits_on_a_lock(poll, queued.pid)
        observed["armed_at"] = time.monotonic()

    try:
        with pytest.raises(tool.O7Unavailable, match=r"end-of-read catalogue digest did not finish within its "
                                                     r"bounds \(57014\)") as refused:
            _collect(o7_db, on_event=at_end, **bounds)
        refused_at = time.monotonic()
        if mover is not None:
            mover.join(10)
        deadline = refused_at + 10
        while queued.granted_at is None and queued.error is None and time.monotonic() < deadline:
            time.sleep(0.05)
    finally:
        queued.release.set()
        if queued.ident is not None:
            queued.join(40)
        poll.close()
    message = str(refused.value)
    waited = refused_at - observed["armed_at"]
    if path == "aggregate-deadline":
        assert "600s capture deadline having passed" in message, message
        assert clock.at_cause < clock.budgets[-1].deadline  # the client clock had not reached it
        assert waited <= 1.5 + 1.0, waited  # cut at the 1.5s cap, not at the 25s/30s bounds
    else:
        assert "capture deadline" not in message, message
        assert clock.at_cause > clock.budgets[-1].deadline  # the clock said the deadline had passed
        assert 2.0 <= waited <= 3.0 + 1.0, waited  # its own 3s statement bound ended it
    assert observed["queued"] is True and queued.error is None, repr(queued.error)
    assert queued.granted_at is not None and queued.granted_at - refused_at < 5
    _no_o7_session_or_lock(o7_db["owner"])


@pytest.mark.postgres
@pytest.mark.parametrize("path", ["aggregate-deadline", "independent-statement-timeout"])
def test_real_pg_an_observer_statement_is_classified_by_what_cancelled_it(o7_db, monkeypatch, path):
    """The same distinction on the observer, outside any savepoint: a privilege query that
    sleeps 5s is cut either by the deadline cap (1s left, statement 30s) with the clock
    reading 5ms short of the deadline at the cancellation, or by its own 2s statement
    timeout with the clock moved past a 600s deadline while it sleeps."""
    import psycopg

    clock = _SyntheticClock()
    _budget_on(monkeypatch, clock)
    original = tool._privileges
    slept: list = []

    def slow_once(conn, role, table):
        if not slept:
            slept.append(time.monotonic())
            conn.execute("SELECT pg_sleep(5)")
        return original(conn, role, table)

    monkeypatch.setattr(tool, "_privileges", slow_once)
    poll = psycopg.connect(o7_db["owner"], autocommit=True)
    mover = None
    bounds = ({"lock_timeout": "25s", "statement_timeout": "30s", "capture_deadline_s": 600}
              if path == "aggregate-deadline" else
              {"lock_timeout": "2s", "statement_timeout": "2s", "capture_deadline_s": 600})

    def at_reader(event):
        nonlocal mover
        if event != "reader-started:inv_app":
            return
        deadline = clock.budgets[-1].deadline
        if path == "aggregate-deadline":
            clock.set(deadline - 1.0)
            clock.short_by = 0.005
        else:
            clock.set(deadline - 500)
            mover = _move_clock_while_waiting(clock, poll, lambda: _o7_pid(poll, "inv-o7-observer"),
                                              lambda: deadline + 5)

    try:
        with pytest.raises(tool.O7Unavailable) as refused:
            _collect(o7_db, on_event=at_reader, **bounds)
        refused_at = time.monotonic()
        if mover is not None:
            mover.join(10)
    finally:
        poll.close()
    message, waited = str(refused.value), refused_at - slept[0]
    if path == "aggregate-deadline":
        assert message.startswith("the O7 read passed its 600s capture deadline at a protected statement (57014)"), message
        assert clock.at_cause < clock.budgets[-1].deadline
        assert waited <= 1.0 + 1.0, waited
    else:
        assert message.startswith("a bounded statement of the O7 read did not finish (57014)"), message
        assert clock.at_cause > clock.budgets[-1].deadline
        assert 1.5 <= waited <= 2.0 + 1.0, waited
    _no_o7_session_or_lock(o7_db["owner"])


@pytest.mark.postgres
@pytest.mark.parametrize("deadline", [20, 120], ids=["deadline-capped", "own-bound"])
@pytest.mark.parametrize("where", ["observer", "second-session", "count-savepoint", "fingerprint-savepoint"])
def test_real_pg_an_explicit_cancellation_refuses_without_publication_or_deadline_claim(
        o7_db, monkeypatch, tmp_path, capsys, where, deadline):
    """87a68b1a review: a statement paused and cancelled by another session
    (pg_cancel_backend, 57014 "due to user request") inside a probe's savepoint was recorded
    as a denial and the CLI published a receipt; outside a savepoint it was refused but
    reported as an expired 20s deadline.  Now, on either session, in or out of a savepoint,
    under the deadline cap (20s) or the session's own 30s bound (120s deadline), the normal
    CLI refuses with exit 2, writes nothing, names the cancellation and its bound -- never
    the deadline -- and leaves no O7 session or lock."""
    import inspect

    import psycopg

    original = tool._O7Guarded.execute
    paused, seen = threading.Event(), {}

    def target(guarded, query) -> bool:
        if where == "observer":
            return query is tool.O7_CATALOGUE_SQL and not guarded._raw.autocommit
        if where == "second-session":
            return query is tool.O7_CATALOGUE_SQL and guarded._raw.autocommit
        caller = inspect.currentframe().f_back.f_back.f_code.co_name
        return caller == ("_count" if where == "count-savepoint" else "_fingerprint")

    def execute(self, query, params=None, **kwargs):
        if not paused.is_set() and target(self, query):
            seen["pid"] = self._raw.info.backend_pid
            paused.set()
            try:
                return original(self, "SELECT pg_sleep(8)")
            except psycopg.Error as error:
                seen["error"] = error.sqlstate
                raise
        return original(self, query, params, **kwargs)

    monkeypatch.setattr(tool._O7Guarded, "execute", execute)
    with psycopg.connect(o7_db["owner"], autocommit=True) as inspector:
        def cancel():
            if not paused.wait(60):
                return
            end = time.monotonic() + 10
            while time.monotonic() < end:
                if inspector.execute("SELECT wait_event FROM pg_stat_activity WHERE pid = %s",
                                     (seen["pid"],)).fetchone() == ("PgSleep",):
                    seen["cancelled"] = inspector.execute("SELECT pg_cancel_backend(%s)",
                                                          (seen["pid"],)).fetchone()[0]
                    return
                time.sleep(0.01)

        canceller = threading.Thread(target=cancel, daemon=True)
        canceller.start()
        try:
            rc = tool.main(["--o7", "--disposable", "--authorize-catalogue-freeze", "--o7-capture-deadline",
                            str(deadline), "--out-dir", str(tmp_path / "out"), "--label", "o7-cancel"])
        finally:
            paused.set()
            canceller.join(20)
        console = capsys.readouterr()
        locks = inspector.execute("SELECT count(*) FROM pg_catalog.pg_locks WHERE pid = %s",
                                  (seen.get("pid"),)).fetchone()[0]
    assert seen.get("cancelled") is True and seen.get("error") == "57014", seen
    assert rc == 2, console.err[-800:]
    assert not (tmp_path / "out").exists() or not any((tmp_path / "out").iterdir())
    assert console.out == ""
    assert "cancelled (57014) after " in console.err and "bound expired" in console.err, console.err
    import re

    bound = float(re.search(r"before its (\d+\.\d+)s bound expired", console.err).group(1))
    # the bound in force for the cancelled statement: what was left of a 20s deadline, or 30s
    assert (0 < bound < 20) if deadline == 20 else bound == 30.0, console.err
    if where == "second-session":
        assert "end-of-read catalogue digest was cancelled" in console.err, console.err
    assert "deadline" not in console.err, console.err
    assert locks == 0
    _no_o7_session_or_lock(o7_db["owner"])


@pytest.mark.postgres
def test_real_pg_the_capture_deadline_refuses_and_releases_waiting_writers(o7_db):
    attempt = _Attempt(o7_db["owner"], "GRANT SELECT ON public.approvals TO inv_kernel",
                       "REVOKE SELECT ON public.approvals FROM inv_kernel")
    observed = {}

    def slow(event):
        if event == "snapshot-acquired":
            attempt.start()
            attempt.ready.wait(10)
            observed["blocked"] = _waits_on_a_lock(o7_db["owner"], attempt.pid)
            attempt.undo_gate.set()
            time.sleep(2.5)

    try:
        with pytest.raises(tool.O7Unavailable, match="passed its 2s capture deadline at a protected statement"):
            _collect(o7_db, on_event=slow, capture_deadline_s=2)
    finally:
        attempt.undo_gate.set()
        if attempt.ident is not None:
            attempt.join(60)
    assert observed["blocked"] is True and attempt.error is None, repr(attempt.error)
    assert len(attempt.committed) == 2
    assert _receipt(_collect(o7_db))["observations"]["O7"]["status"] == "RECORDED_ONLY"


# A child process runs the capture with slowed probes; the test only waits for it under an
# external watchdog, so a capture that ignores its deadline fails the test instead of hanging it.
_WATCHDOG_CHILD = r'''
import json, os, sys, time
sys.path.insert(0, os.path.join(os.getcwd(), "tools"))
import psycopg
import collect_rls_evidence as tool

mode, delay = os.environ["O7_WATCHDOG_MODE"], float(os.environ["O7_WATCHDOG_DELAY"])
result = {"starts": [], "outcomes": [], "deadlineAt": None}
began = time.monotonic()
original_count, original_privileges, budget_start = tool._count, tool._privileges, tool._O7Budget.start


def start(self):
    budget_start(self)
    result["deadlineAt"] = self.deadline - began


def slow_count(conn, schema, name, where="", params=()):
    # each probe waits well under every per-statement bound; only their sum is long
    result["starts"].append(time.monotonic() - began)
    try:
        with conn.transaction():
            conn.execute("SELECT pg_sleep(%s)", (delay,))
    except psycopg.Error as error:
        result["outcomes"].append(error.sqlstate)
        return tool._probe_denial(error)  # as _count does: a cancellation is raised, not a denial
    except tool.O7Unavailable:
        result["outcomes"].append("refused")  # the guard refused before the probe ran a statement
        raise
    result["outcomes"].append("ok")
    return original_count(conn, schema, name, where, params)


def slow_privileges(conn, role, table):
    result["starts"].append(time.monotonic() - began)
    try:
        conn.execute("SELECT pg_sleep(%s)", (delay,))
    except tool.O7Unavailable:
        result["outcomes"].append("refused")
        raise
    except psycopg.Error as error:
        result["outcomes"].append(error.sqlstate)
        raise
    result["outcomes"].append("ok")
    return original_privileges(conn, role, table)


def pause(event):
    # client-side time inside the transaction, spent after the last statement that would
    # have lowered statement_timeout -- only a check on the catalogue cursor itself sees it
    if event == "reader-started:inv_app":
        time.sleep(2.0)


bounds = {"capture_deadline_s": 2, "lock_timeout": "1s", "statement_timeout": "1s"}
tool._O7Budget.start = start
if mode == "privileges":
    tool._privileges = slow_privileges
elif mode == "catalogue":
    # the reader's role query on the guarded catalogue cursor waits 3.5s
    tool.ROLE_QUERY = "SELECT q.* FROM (" + tool.ROLE_QUERY + ") q, pg_sleep(3.5) s"
    bounds = {"capture_deadline_s": 4, "lock_timeout": "3s", "statement_timeout": "3s", "on_event": pause}
else:
    tool._count = slow_count
if mode == "cli":
    result["rc"] = tool.main(["--o7", "--disposable", "--authorize-catalogue-freeze",
                              "--out-dir", os.environ["O7_WATCHDOG_OUT"], "--label", "o7-timeout",
                              "--o7-capture-deadline", "2"])
else:
    dsn = os.environ["O7_WATCHDOG_DSN"]
    authority = tool.authorize_o7_catalogue_freeze(dsn, dedicated_cluster=True)
    try:
        tool.collect_o7_snapshot(dsn, authority=authority, **bounds)
        result["refused"] = None
    except tool.O7Unavailable as error:
        result["refused"] = str(error)
result["elapsed"] = time.monotonic() - began
print("O7WATCHDOG " + json.dumps(result), flush=True)
'''


def _under_watchdog(mode: str, delay: float, extra_env: dict, seconds: float = 120) -> tuple[dict, str]:
    env = {k: v for k, v in os.environ.items() if k != "INV_AUDIT_DSN"}
    env.update(PYTHONUTF8="1", O7_WATCHDOG_MODE=mode, O7_WATCHDOG_DELAY=str(delay), **extra_env)
    try:
        child = subprocess.run([sys.executable, "-c", _WATCHDOG_CHILD], cwd=ROOT, env=env,
                               capture_output=True, text=True, timeout=seconds)
    except subprocess.TimeoutExpired:
        pytest.fail(f"the O7 capture was still running after the {seconds}s watchdog: its deadline did not hold")
    lines = [line for line in child.stdout.splitlines() if line.startswith("O7WATCHDOG ")]
    assert child.returncode == 0 and lines, child.stderr[-1500:]
    return json.loads(lines[-1][len("O7WATCHDOG "):]), child.stderr


def _probes_stop_at_the_deadline(result: dict) -> list[str]:
    """Every probe that ran a statement began before the deadline; once one is cut (57014)
    or refused, no probe runs again."""
    outcomes, starts = result["outcomes"], result["starts"]
    assert len(starts) == len(outcomes), result
    ran = [s for s, o in zip(starts, outcomes) if o != "refused"]
    assert ran and all(start < result["deadlineAt"] for start in ran), result
    stop = next((i for i, o in enumerate(outcomes) if o != "ok"), len(outcomes))
    assert outcomes[stop + 1:] == [] or outcomes[stop + 1:] == ["refused"] and outcomes[stop] == "57014", outcomes
    return outcomes


def _no_o7_session_or_lock(dsn: str) -> None:
    import psycopg

    with psycopg.connect(dsn, autocommit=True) as audit:
        assert audit.execute("SELECT count(*) FROM pg_stat_activity WHERE application_name LIKE 'inv-o7-%%'"
                             ).fetchone()[0] == 0
        assert audit.execute("SELECT count(*) FROM pg_catalog.pg_locks l JOIN pg_stat_activity a USING (pid) "
                             "WHERE a.application_name LIKE 'inv-o7-%%'").fetchone()[0] == 0


@pytest.mark.postgres
def test_real_pg_cumulative_short_probe_waits_cannot_outlast_the_capture_deadline(o7_db):
    """The reviewer's control at 3b77fff0: ground-truth probes that each wait 0.25s -- far
    under the 1s statement and lock bounds -- ran ~3.7s past a 1s deadline, because the
    deadline was only checked between readers.  Now every statement spends the one
    deadline: the probe that straddles it is cut at the deadline (57014, raised through its
    savepoint), no further probe starts, the read is refused and its locks are gone."""
    result, _ = _under_watchdog("probes", 0.25, {"O7_WATCHDOG_DSN": o7_db["owner"]})
    deadline_at = result["deadlineAt"]
    assert result["refused"] is not None and "passed its 2s capture deadline" in result["refused"], result
    outcomes = _probes_stop_at_the_deadline(result)
    # the straddling probe was cut by the lowered statement_timeout, not left to finish
    assert outcomes[-1] == "57014" and outcomes.count("57014") == 1 and outcomes.count("ok") >= 3, outcomes
    assert result["elapsed"] <= deadline_at + 0.75, result
    _no_o7_session_or_lock(o7_db["owner"])
    assert _receipt(_collect(o7_db))["observations"]["O7"]["status"] == "RECORDED_ONLY"


@pytest.mark.postgres
def test_real_pg_slow_privilege_queries_are_cut_at_the_capture_deadline(o7_db):
    """Outside a savepoint the straddling statement is cancelled at the deadline (57014) and
    the read is refused at once, naming the deadline."""
    result, _ = _under_watchdog("privileges", 0.25, {"O7_WATCHDOG_DSN": o7_db["owner"]})
    assert result["refused"] is not None, result
    assert "passed its 2s capture deadline at a protected statement" in result["refused"], result["refused"]
    _probes_stop_at_the_deadline(result)
    assert result["elapsed"] <= result["deadlineAt"] + 0.75, result
    _no_o7_session_or_lock(o7_db["owner"])


@pytest.mark.postgres
def test_real_pg_a_slow_catalogue_cursor_query_is_cut_at_the_capture_deadline(o7_db):
    """The catalogue cursor is guarded too.  With under 2s left when the role query starts
    and the 3s statement timeout still in force, only the cursor's own check lowers the
    timeout to what is left; unguarded, the query would run over a second past the deadline."""
    result, _ = _under_watchdog("catalogue", 0, {"O7_WATCHDOG_DSN": o7_db["owner"]})
    assert result["refused"] is not None and "passed its 4s capture deadline" in result["refused"], result
    assert result["elapsed"] <= result["deadlineAt"] + 0.6, result
    _no_o7_session_or_lock(o7_db["owner"])


@pytest.mark.postgres
def test_real_pg_a_timed_out_cli_capture_publishes_no_receipt(o7_db, tmp_path):
    out = tmp_path / "out"
    result, stderr = _under_watchdog("cli", 0.25, {"O7_WATCHDOG_OUT": str(out)})
    assert result["rc"] == 2, stderr[-800:]
    assert "O7 observation refused: the O7 read passed its 2s capture deadline" in stderr
    assert not out.exists() or not any(out.iterdir())
    _probes_stop_at_the_deadline(result)
    _no_o7_session_or_lock(o7_db["owner"])


@pytest.mark.postgres
def test_real_pg_a_vacuum_shaped_writer_does_not_deadlock_the_freeze(o7_db):
    """A vacuum of pg_policy holds it (SHARE UPDATE EXCLUSIVE) and updates pg_class when it
    ends.  With pg_class locked last the freeze waits for it holding no pg_class lock, so
    both finish; locked earlier, the two would form a deadlock."""
    import psycopg

    vacuum = psycopg.connect(o7_db["owner"])
    vacuum.execute("SET lock_timeout = '20s'")
    vacuum.execute("LOCK TABLE pg_catalog.pg_policy IN SHARE UPDATE EXCLUSIVE MODE")
    poll = psycopg.connect(o7_db["owner"], autocommit=True)
    outcome: dict = {}

    def finish_the_vacuum():
        try:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                if poll.execute("SELECT count(*) FROM pg_stat_activity WHERE application_name = 'inv-o7-observer' "
                                "AND wait_event_type = 'Lock'").fetchone()[0]:
                    break
                time.sleep(0.05)
            else:
                raise AssertionError("the freeze never waited for pg_policy")
            vacuum.execute("LOCK TABLE pg_catalog.pg_class IN ROW EXCLUSIVE MODE")
            time.sleep(1.5)  # past deadlock_timeout, still holding both
            vacuum.commit()
            outcome["finished"] = True
        except BaseException as error:  # noqa: BLE001 - reported by the test
            outcome["error"] = error
            vacuum.rollback()

    worker = threading.Thread(target=finish_the_vacuum, daemon=True)
    worker.start()
    try:
        receipt = _receipt(_collect(o7_db))
    finally:
        worker.join(40)
        vacuum.close()
        poll.close()
    assert outcome.get("error") is None and outcome.get("finished") is True, repr(outcome.get("error"))
    assert receipt["observations"]["O7"]["status"] == "RECORDED_ONLY"


@pytest.mark.postgres
def test_real_pg_the_freeze_authority_names_one_disposable_database(o7_db):
    from psycopg.conninfo import make_conninfo

    admin = os.environ["INV_TEST_ADMIN_DSN"]
    with pytest.raises(tool.O7Unavailable, match="only on a disposable fixture database"):
        tool.authorize_o7_catalogue_freeze(admin, dedicated_cluster=True)
    with pytest.raises(tool.O7Unavailable, match="explicit declaration"):
        tool.authorize_o7_catalogue_freeze(o7_db["owner"], dedicated_cluster=False)
    other = tool.O7FreezeAuthority("inv_rls_" + "f" * 32)
    with pytest.raises(tool.O7Unavailable, match="not the one the catalogue freeze was authorised for"):
        tool.collect_o7_snapshot(o7_db["owner"], o7_db["tenant_a"], authority=other)
    with pytest.raises(tool.O7Unavailable, match="not the one the catalogue freeze was authorised for"):
        tool.collect_o7_snapshot(make_conninfo(admin), None, authority=o7_db["authority"])
