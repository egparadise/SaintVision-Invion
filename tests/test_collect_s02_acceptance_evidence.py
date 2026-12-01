"""S02-DB AC-02 acceptance evidence collector: PG-free unit tests plus one real-PG run.

PG-free tests exercise the clause table, JUnit parsing, verdict rules, redaction and
stale-output handling with synthetic inputs.  The single ``postgres`` test runs the
whole collector once against a disposable database (skips without
``INV_TEST_ADMIN_DSN``; fails under CI).
"""

from __future__ import annotations

import ast
import json
import os
import re
from pathlib import Path

import pytest

from tools import collect_s02_acceptance_evidence as tool

REPO_ROOT = Path(__file__).resolve().parents[1]


def _junit(cases: dict[str, str], classname: str = tool.API_CLASSNAME) -> bytes:
    body = []
    for name, outcome in cases.items():
        inner = ""
        if outcome == "failed":
            inner = '<failure message="postgresql://u:secret-pass@h/db">boom</failure>'
        elif outcome == "error":
            inner = "<error>err</error>"
        elif outcome == "skipped":
            inner = '<skipped message="no dsn"/>'
        body.append(f'<testcase classname="{classname}" name="{name}" time="0.1">{inner}</testcase>')
    return (
        '<?xml version="1.0"?><testsuites><testsuite name="pytest" tests="%d">%s</testsuite></testsuites>'
        % (len(cases), "".join(body))
    ).encode()


def _all_passed() -> dict[str, str]:
    return {name: "passed" for spec in tool.AC02_CLAUSES.values() for name in spec["cases"]}


# --------------------------------------------------------------------------
# Reuse contract: every mapped case is a real test in tests/test_api.py
# --------------------------------------------------------------------------


def test_every_mapped_case_exists_in_test_api_and_is_unique():
    source = (REPO_ROOT / tool.API_SUITE).read_text(encoding="utf-8")
    defined = {
        node.name
        for node in ast.parse(source).body
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")
    }
    mapped = [name for spec in tool.AC02_CLAUSES.values() for name in spec["cases"]]
    assert len(mapped) == len(set(mapped)), "a case is mapped to two clauses"
    assert set(mapped) <= defined, sorted(set(mapped) - defined)
    assert len(mapped) == 16


# --------------------------------------------------------------------------
# JUnit parsing and clause rules
# --------------------------------------------------------------------------


def test_parse_junit_counts_and_strips_parameters_and_failure_text():
    raw = _junit({"test_a[postgresql://u:p@h/db]": "passed", "test_b": "failed", "test_c": "skipped"})
    parsed = tool.parse_junit(raw)
    assert parsed["counts"] == {"passed": 1, "failed": 1, "error": 0, "skipped": 1}
    assert parsed["outcomes"] == {
        f"{tool.API_CLASSNAME}::test_a": "passed",
        f"{tool.API_CLASSNAME}::test_b": "failed",
        f"{tool.API_CLASSNAME}::test_c": "skipped",
    }
    assert "secret-pass" not in json.dumps(parsed)


def test_unsafe_case_names_are_dropped_not_guessed():
    raw = _junit({"test x": "passed"}, classname="tests.test_api")
    assert tool.parse_junit(raw)["outcomes"] == {}
    with pytest.raises(ValueError):
        tool.parse_junit(b"<html/>")


@pytest.mark.parametrize(
    "mutate, expected",
    [
        ({}, "pass"),
        ({"test_bootstrap_token_cannot_be_used_twice": "failed"}, "fail"),
        ({"test_bootstrap_token_cannot_be_used_twice": "error"}, "fail"),
        ({"test_bootstrap_token_cannot_be_used_twice": "skipped"}, "not_run"),
        ({"test_bootstrap_token_cannot_be_used_twice": None}, "not_run"),
    ],
)
def test_clause_is_pass_only_when_every_case_passed(mutate, expected):
    cases = _all_passed()
    for name, outcome in mutate.items():
        if outcome is None:
            cases.pop(name)
        else:
            cases[name] = outcome
    outcomes = tool.parse_junit(_junit(cases))["outcomes"]
    clause = tool.clause_status(outcomes, tool.AC02_CLAUSES["bootstrap-token-replay-blocked"]["cases"])
    assert clause["status"] == expected
    if mutate and list(mutate.values())[0] is None:
        assert clause["cases"]["test_bootstrap_token_cannot_be_used_twice"] == "missing"


# --------------------------------------------------------------------------
# Verdict and honesty rules
# --------------------------------------------------------------------------


def _api(status="complete", outcomes=None, exit_code=0):
    return {"suite": tool.API_SUITE, "command": "pytest", "exitCode": exit_code, "elapsedSeconds": 1.0,
            "junitSha256": "0" * 64, "counts": {"passed": 16, "failed": 0, "error": 0, "skipped": 0},
            "outcomes": tool.parse_junit(_junit(outcomes or _all_passed()))["outcomes"], "status": status}


def _rls(verdict="PASS", status="complete"):
    return {"status": status, "verdict": verdict, "exitCode": {"PASS": 0, "VIOLATIONS": 1,
            "UNAVAILABLE": 2, "UNMEASURED": 3}[verdict], "roles": ["inv_app"], "violations": 0,
            "accepted": 0, "unmeasured": 0, "evidenceJson": "x.json"}


def _provenance():
    return {"commit_sha": "a" * 40, "branch": "b", "integration_ref": "origin/x", "integration_sha": "a" * 40,
            "integration_check_mode": "local", "working_tree_clean_status": True, "content_clean_diff": True,
            "modified_paths": [], "interpreter": "py", "runtime_python": "3.14", "timestamp_kst": "t",
            "executor": "Claude", "os_platform": "win"}


@pytest.mark.parametrize(
    "api_kwargs, rls_kwargs, expected",
    [
        ({}, {}, "PASS"),
        ({"outcomes": {**_all_passed(), "test_denials_are_recorded": "failed"}}, {}, "FAIL"),
        ({}, {"verdict": "VIOLATIONS"}, "FAIL"),
        ({"outcomes": {**_all_passed(), "test_denials_are_recorded": "skipped"}}, {}, "NOT_RUN"),
        ({}, {"verdict": "UNMEASURED", "status": "complete"}, "NOT_RUN"),
        ({"status": "unavailable"}, {}, "UNAVAILABLE"),
        ({}, {"verdict": "UNAVAILABLE", "status": "unavailable"}, "UNAVAILABLE"),
    ],
)
def test_overall_verdict_never_passes_on_skips_or_unmeasured(api_kwargs, rls_kwargs, expected):
    evidence = tool.build_evidence(provenance=_provenance(), api=_api(**api_kwargs), rls=_rls(**rls_kwargs))
    assert evidence["verdict"] == expected
    assert evidence["acceptanceClaim"] is False


def test_external_waits_are_unmeasured_without_values_and_outcomes_are_not_embedded():
    evidence = tool.build_evidence(provenance=_provenance(), api=_api(), rls=_rls())
    assert {item["id"] for item in evidence["externalWaits"]} == {"U2", "U3", "U4", "U5"}
    assert all(item["status"] == "UNMEASURED" and item["value"] is None for item in evidence["externalWaits"])
    assert evidence["browserAcceptance"]["status"] == "not_in_scope"
    assert "outcomes" not in evidence["apiSuite"]
    assert evidence["codeSha"] == "a" * 40
    assert evidence["provenance"]["working_tree_clean_status"] is True
    text = tool.render_markdown(evidence)
    assert "UNMEASURED" in text and "**PASS**" in text


def test_unmapped_api_failure_fails_the_bundle_even_when_every_clause_passes():
    """Codex F-R1 revival: 16 mapped pass + 1 unmapped failure + RLS PASS must not be PASS."""
    outcomes = {**_all_passed(), "test_traceparent_is_honoured_and_echoed": "failed"}
    api = _api(status="failed", outcomes=outcomes, exit_code=1)
    api["counts"] = {"passed": 16, "failed": 1, "error": 0, "skipped": 0}
    evidence = tool.build_evidence(provenance=_provenance(), api=api, rls=_rls())
    assert {c["status"] for c in evidence["clauses"].values()} == {"pass"}
    assert evidence["verdict"] == "FAIL"


@pytest.mark.parametrize("field, value", [("status", "failed"), ("exitCode", 1)])
def test_incomplete_api_suite_is_never_pass(field, value):
    api = _api()
    api[field] = value
    evidence = tool.build_evidence(provenance=_provenance(), api=api, rls=_rls())
    assert evidence["verdict"] == "FAIL"


# --------------------------------------------------------------------------
# Redaction and stale outputs
# --------------------------------------------------------------------------


def test_rls_artifacts_are_rewritten_with_placeholders(tmp_path):
    """Codex F-R3 regression: disposable DB name, tenant UUIDs and host:port never survive."""
    raw = {
        "database": {"name": "inv_rls_" + "a" * 32, "server_version": "16.15"},
        "tenant_guc": {"tenant_a": "ff5d8e54-3ac6-4fbb-924e-a7f2f88bbf53",
                       "random_tenant": "11111111-2222-4333-8444-555555555555"},
        "note": "listener 127.0.0.1:55432",
        "git_sha": "1e8baf04",
    }
    stage = tmp_path.parent / (tmp_path.name + "-stage"); stage.mkdir()
    (stage / "x.json").write_text(json.dumps(raw), encoding="utf-8")
    (stage / "x.md").write_text("- database: `inv_rls_" + "a" * 32 + "` · tenant A `ff5d8e54-3ac6-4fbb-924e-a7f2f88bbf53` at 127.0.0.1:55432\n",
                                encoding="utf-8")
    summary = tool.publish_rls_artifacts(stage, tmp_path, "x")
    assert summary["redacted"] is True and summary["jsonSha256"]
    for name in ("x.json", "x.md"):
        text = (tmp_path / name).read_text(encoding="utf-8")
        assert "inv_rls_" + "a" * 32 not in text and "ff5d8e54" not in text and "55555555" not in text
        assert "127.0.0.1:55432" not in text
        tool.assert_redacted(text)
    redacted = json.loads((tmp_path / "x.json").read_text(encoding="utf-8"))
    assert redacted["database"]["name"] == "inv_rls_<redacted>"
    assert redacted["tenant_guc"] == {"tenant_a": "<uuid:redacted>", "random_tenant": "<uuid:redacted>"}
    assert redacted["note"] == "listener <host:port:redacted>"
    assert redacted["git_sha"] == "1e8baf04"


def test_note_is_redacted_and_unredacted_text_refuses_write(tmp_path, monkeypatch):
    monkeypatch.setenv("INV_TEST_ADMIN_DSN", "postgresql://inv:stub-pw@127.0.0.1:1/postgres")
    monkeypatch.setattr(tool, "collect_provenance", lambda executor=None: _provenance())
    monkeypatch.setattr(tool, "run_api_suite", lambda junit_path, python=None: _api())
    monkeypatch.setattr(tool, "run_rls_collector", lambda out_dir, label: _rls())
    code = tool.main(["--out-dir", str(tmp_path), "--label", "n", "--junit-dir", str(tmp_path / "junit"),
                      "--note", "dev PG at 127.0.0.1:55432 tenant ff5d8e54-3ac6-4fbb-924e-a7f2f88bbf53 db inv_rls_" + "b" * 32])
    assert code == 0
    payload = json.loads((tmp_path / "n.json").read_text(encoding="utf-8"))
    assert payload["note"] == "dev PG at <host:port:redacted> tenant <uuid:redacted> db inv_rls_<redacted>"
    evidence = tool.build_evidence(provenance=_provenance(), api=_api(), rls=_rls(), note="raw 10.0.0.1:5432")
    with pytest.raises(ValueError, match="unredacted"):
        tool.write_evidence(evidence, tmp_path, "raw")


def test_secret_guard_rejects_dsn_and_password_from_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("INV_TEST_ADMIN_DSN", "postgresql://inv:top-secret-pw@127.0.0.1:55432/postgres")
    tool.assert_no_secrets("clean text")
    with pytest.raises(ValueError, match="INV_TEST_ADMIN_DSN"):
        tool.assert_no_secrets("dsn postgresql://inv:top-secret-pw@127.0.0.1:55432/postgres here")
    with pytest.raises(ValueError, match="password"):
        tool.assert_no_secrets("pw top-secret-pw leaked")
    evidence = tool.build_evidence(provenance=_provenance(), api=_api(), rls=_rls(), note="top-secret-pw")
    with pytest.raises(ValueError):
        tool.write_evidence(evidence, tmp_path, "x")
    assert not (tmp_path / "x.json").exists()


def test_existing_outputs_are_refused_never_deleted(tmp_path, monkeypatch):
    monkeypatch.setattr(tool, "collect_provenance", lambda executor=None: _provenance())
    monkeypatch.setenv("INV_TEST_ADMIN_DSN", "postgresql://inv:pw@127.0.0.1:1/postgres")
    for name in ("s-rls.md",):  # even a lone sibling artifact blocks the label
        (tmp_path / name).write_text("prior", encoding="utf-8")
    code = tool.main(["--out-dir", str(tmp_path), "--label", "s", "--junit-dir", str(tmp_path / "junit")])
    assert code == 2
    assert (tmp_path / "s-rls.md").read_text(encoding="utf-8") == "prior"
    assert not (tmp_path / "s.json").exists()


def test_dirty_tree_is_refused_by_default_and_recorded_when_allowed(tmp_path, monkeypatch):
    monkeypatch.setenv("INV_TEST_ADMIN_DSN", "postgresql://inv:pw@127.0.0.1:1/postgres")
    monkeypatch.setattr(tool, "collect_provenance",
                        lambda executor=None: {**_provenance(), "working_tree_clean_status": False})
    monkeypatch.setattr(tool, "run_api_suite", lambda junit_path, python=None: _api())
    monkeypatch.setattr(tool, "run_rls_collector", lambda out_dir, label: _rls())
    assert tool.main(["--out-dir", str(tmp_path), "--label", "d", "--junit-dir", str(tmp_path / "junit")]) == 2
    assert not (tmp_path / "d.json").exists()
    assert tool.main(["--out-dir", str(tmp_path), "--label", "d", "--junit-dir", str(tmp_path / "junit"),
                      "--allow-dirty-tree"]) == 0
    payload = json.loads((tmp_path / "d.json").read_text(encoding="utf-8"))
    assert payload["provenance"]["dirtyTreeAllowed"] is True
    assert payload["provenance"]["working_tree_clean_status"] is False


def test_default_label_carries_sha_and_utc_timestamp(tmp_path, monkeypatch):
    monkeypatch.setenv("INV_TEST_ADMIN_DSN", "postgresql://inv:pw@127.0.0.1:1/postgres")
    monkeypatch.setattr(tool, "collect_provenance", lambda executor=None: _provenance())
    monkeypatch.setattr(tool, "run_api_suite", lambda junit_path, python=None: _api())
    monkeypatch.setattr(tool, "run_rls_collector", lambda out_dir, label: _rls())
    assert tool.main(["--out-dir", str(tmp_path), "--junit-dir", str(tmp_path / "junit")]) == 0
    names = [p.name for p in tmp_path.glob("s02-acceptance-*.json")]
    assert len(names) == 1 and re.fullmatch(r"s02-acceptance-a{12}-\d{8}T\d{6}Z\.json", names[0]), names


@pytest.mark.parametrize("api_kwargs, rls_kwargs", [
    ({"outcomes": {**_all_passed(), "test_denials_are_recorded": "failed"}},
     {"verdict": "UNAVAILABLE", "status": "unavailable"}),
    ({"status": "unavailable", "exit_code": 1}, {"verdict": "VIOLATIONS"}),
])
def test_failure_outranks_unavailable(api_kwargs, rls_kwargs):
    evidence = tool.build_evidence(provenance=_provenance(), api=_api(**api_kwargs), rls=_rls(**rls_kwargs))
    assert evidence["verdict"] == "FAIL"


def test_provenance_is_computed_from_the_repo_root(tmp_path, monkeypatch):
    seen = {}

    def fake_collect(executor=None):
        seen["cwd"] = Path(os.getcwd()).resolve()
        return _provenance()
    monkeypatch.setattr(tool, "collect_provenance", fake_collect)
    monkeypatch.chdir(tmp_path)
    tool.collect_provenance_at_repo_root("Claude")
    assert seen["cwd"] == tool.REPO_ROOT.resolve()
    assert Path(os.getcwd()).resolve() == tmp_path.resolve()


def test_main_writes_bundle_from_stubbed_runners(tmp_path, monkeypatch):
    monkeypatch.setenv("INV_TEST_ADMIN_DSN", "postgresql://inv:stub-pw@127.0.0.1:1/postgres")
    monkeypatch.setattr(tool, "collect_provenance", lambda executor=None: _provenance())
    monkeypatch.setattr(tool, "run_api_suite", lambda junit_path, python=None: _api())
    monkeypatch.setattr(tool, "run_rls_collector", lambda out_dir, label: _rls())
    code = tool.main(["--out-dir", str(tmp_path), "--label", "bundle", "--junit-dir", str(tmp_path / "junit")])
    assert code == 0
    payload = json.loads((tmp_path / "bundle.json").read_text(encoding="utf-8"))
    assert payload["verdict"] == "PASS" and payload["schemaVersion"] == tool.SCHEMA_VERSION
    assert {k: v["status"] for k, v in payload["clauses"].items()} == {
        "allowed-node-registration-and-read": "pass",
        "bootstrap-token-replay-blocked": "pass",
        "cross-tenant-project-isolation": "pass",
        "denial-recorded": "pass",
    }
    text = (tmp_path / "bundle.json").read_text(encoding="utf-8") + (tmp_path / "bundle.md").read_text(encoding="utf-8")
    assert "stub-pw" not in text and "127.0.0.1:1" not in text


# --------------------------------------------------------------------------
# Real PostgreSQL: one full collector run against a disposable database
# --------------------------------------------------------------------------


@pytest.mark.postgres
def test_real_pg_collector_bundle_is_measured_and_redacted(tmp_path):
    admin = os.environ.get("INV_TEST_ADMIN_DSN")
    if not admin:
        if os.environ.get("CI"):
            pytest.fail("CI requires INV_TEST_ADMIN_DSN; DB tests must not be skipped")
        pytest.skip("Set INV_TEST_ADMIN_DSN to a disposable PostgreSQL 16+ test server")
    code = tool.main(["--out-dir", str(tmp_path), "--label", "real", "--junit-dir", str(tmp_path / "junit"),
                      "--note", "collector self-test"])
    payload = json.loads((tmp_path / "real.json").read_text(encoding="utf-8"))
    assert payload["apiSuite"]["status"] in ("complete", "failed"), payload["apiSuite"]
    assert payload["apiSuite"]["counts"]["passed"] + payload["apiSuite"]["counts"]["failed"] >= 16
    assert payload["rlsBoundary"]["status"] == "complete"
    assert payload["verdict"] in ("PASS", "FAIL", "NOT_RUN")
    assert code == tool.EXIT_BY_VERDICT[payload["verdict"]]
    assert payload["acceptanceClaim"] is False
    text = (tmp_path / "real.json").read_text(encoding="utf-8") + (tmp_path / "real.md").read_text(encoding="utf-8")
    assert admin not in text
    assert not any(k for k in os.environ if k.endswith("_PASSWORD") and os.environ[k] and os.environ[k] in text)
    assert (tmp_path / "real-rls.json").is_file()
    # The audit seed makes the cancel-bridge identity comparison non-vacuous: without it the
    # collector compares zero rows and reports that pair as unmeasured (card 225).
    seed = payload["rlsBoundary"]["auditSeed"]
    assert (seed["table"], seed["role"], seed["tenants"], seed["rowsPerTenant"]) == (
        "public.audit_events", "inv_app", 2, 2)
    assert seed["crossTenantWriteRefused"] is True
    rls_payload = json.loads((tmp_path / "real-rls.json").read_text(encoding="utf-8"))
    assert not [u for u in rls_payload["unmeasured"]
                if (u["role"], u["table"]) == ("inv_cancel_bridge_owner", "public.audit_events")]
    identity = rls_payload["roles"]["inv_cancel_bridge_owner"]["tables"]["public.audit_events"]["visible"]["identity"]
    assert identity["method"] == "owner-verified-key" and identity["match"] is True
    assert identity["ownerDistinctness"]["rows"] == 2


class _FakeDisposable:
    """Stands in for ``collect_rls_evidence.disposable_database``; records enter/exit order."""

    def __init__(self, calls: list[str], fail: Exception | None = None, exit_fail: Exception | None = None):
        self.calls, self.fail, self.exit_fail = calls, fail, exit_fail

    def __call__(self, admin_dsn):
        self.calls.append("create")
        return self

    def __enter__(self):
        if self.fail is not None:
            raise self.fail
        return "postgresql://owner:pw@127.0.0.1:1/inv_rls_x", "00000000-0000-4000-8000-00000000000a"

    def __exit__(self, *exc):
        self.calls.append("drop")
        if self.exit_fail is not None:
            raise self.exit_fail
        return False


_SEED = {"table": "public.audit_events", "role": "inv_app", "path": "record_denial_out_of_band + record_event",
         "tenants": ["a", "b"], "rowsPerTenant": 2,
         "crossTenantWriteRefusedWith": 'new row violates row-level security policy for table "audit_events"'}
_RLS_PAYLOAD = {"roles": {"inv_app": {}}, "violations": [], "accepted": [], "unmeasured": [],
                "provenance": {"collector_sha256": "c", "baseline_sha256": "b"}, "verdict": "PASS"}


def _fake_rls_main(calls: list[str], argvs: list[list[str]], code: int = 0):
    def fake_main(argv):
        calls.append("measure")
        argvs.append(list(argv))
        out = Path(argv[argv.index("--out-dir") + 1]); label = argv[argv.index("--label") + 1]
        (out / f"{label}.json").write_text(json.dumps(_RLS_PAYLOAD), encoding="utf-8")
        (out / f"{label}.md").write_text("md", encoding="utf-8")
        return code
    return fake_main


def test_rls_lane_seeds_audit_rows_on_the_disposable_database_before_measuring(tmp_path, monkeypatch):
    from tools import collect_rls_evidence as rls
    from tools import run_ac11_security_threat_reports as ac11
    calls: list[str] = []; argvs: list[list[str]] = []
    monkeypatch.setenv("INV_TEST_ADMIN_DSN", "postgresql://inv:pw@127.0.0.1:1/postgres")
    monkeypatch.setattr(rls, "disposable_database", _FakeDisposable(calls))
    monkeypatch.setattr(ac11, "seed_audit_rows", lambda dsn: calls.append("seed:" + dsn.rsplit("/", 1)[1]) or _SEED)
    monkeypatch.setattr(rls, "main", _fake_rls_main(calls, argvs))
    summary = tool.run_rls_collector(tmp_path, "x-rls")
    # One database: seeded, then measured, then dropped -- the measurement is on the seeded rows.
    assert calls == ["create", "seed:inv_rls_x", "measure", "drop"]
    argv = argvs[0]
    assert "--disposable" not in argv
    assert argv[argv.index("--dsn") + 1].endswith("/inv_rls_x")
    assert argv[argv.index("--tenant") + 1] == "00000000-0000-4000-8000-00000000000a"
    assert summary["status"] == "complete" and summary["verdict"] == "PASS"
    assert summary["auditSeed"] == {"table": "public.audit_events", "path": _SEED["path"], "role": "inv_app",
                                    "tenants": 2, "rowsPerTenant": 2, "crossTenantWriteRefused": True}


def test_rls_lane_refused_seed_is_unavailable_and_never_measured(tmp_path, monkeypatch):
    from tools import collect_rls_evidence as rls
    from tools import run_ac11_security_threat_reports as ac11
    calls: list[str] = []; argvs: list[list[str]] = []
    monkeypatch.setenv("INV_TEST_ADMIN_DSN", "postgresql://inv:pw@127.0.0.1:1/postgres")
    monkeypatch.setattr(rls, "disposable_database", _FakeDisposable(calls))

    def refuse(dsn):
        raise ac11.ProducerError("the seed wrote {'3f1c0e2a-0000-4000-8000-000000000001': 3} rows")
    monkeypatch.setattr(ac11, "seed_audit_rows", refuse)
    monkeypatch.setattr(rls, "main", _fake_rls_main(calls, argvs))
    summary = tool.run_rls_collector(tmp_path, "x-rls")
    assert calls == ["create", "drop"] and argvs == []
    assert summary["status"] == "unavailable" and summary["verdict"] == "UNAVAILABLE"
    assert summary["reason"].startswith("audit seed refused: ")
    tool.assert_redacted(summary["reason"])  # the tenant UUID in the refusal is a placeholder
    assert "auditSeed" not in summary
    # An unavailable RLS lane never lets the bundle pass.
    clauses = {k: {"status": "pass"} for k in tool.AC02_CLAUSES}
    api = {"status": "complete", "exitCode": 0, "counts": {"passed": 20, "failed": 0, "error": 0}}
    assert tool.overall_verdict(clauses, api, summary) == "UNAVAILABLE"


def test_rls_lane_disposable_database_failure_records_only_the_error_type(tmp_path, monkeypatch):
    from tools import collect_rls_evidence as rls
    calls: list[str] = []
    monkeypatch.setenv("INV_TEST_ADMIN_DSN", "postgresql://inv:secret-pass@127.0.0.1:1/postgres")
    monkeypatch.setattr(rls, "disposable_database",
                        _FakeDisposable(calls, fail=RuntimeError("postgresql://inv:secret-pass@127.0.0.1:1")))
    summary = tool.run_rls_collector(tmp_path, "x-rls")
    assert summary == {"status": "unavailable", "verdict": "UNAVAILABLE",
                       "reason": "disposable database unavailable: RuntimeError"}


# Synthetic identifiers a raw collector artifact carries before redaction (never real values).
_MARK_DB = "inv_rls_" + "c" * 32
_MARK_UUID = "5ca1ab1e-0000-4000-8000-00000000c0de"
_MARK_HOST = "127.0.0.1:55499"
_DROP_FAILURE = RuntimeError(f"DROP DATABASE {_MARK_DB} failed at postgresql://inv:secret-pass@{_MARK_HOST}")


def _raw_rls_main(calls: list[str], code: int, *, violations: int = 0, json_text: str | None = None,
                  md_bytes: bytes | None = None, raise_after_write: Exception | None = None):
    """A collector CLI stand-in that writes RAW (unredacted) artifacts with synthetic markers."""
    def fake_main(argv):
        calls.append("measure")
        out = Path(argv[argv.index("--out-dir") + 1]); label = argv[argv.index("--label") + 1]
        payload = {"database": {"name": _MARK_DB}, "tenant_guc": {"tenant_a": _MARK_UUID}, "note": _MARK_HOST,
                   "roles": {"inv_app": {}}, "accepted": [], "unmeasured": [],
                   "violations": [{"rule": "E4", "role": "inv_app", "table": "public.audit_events",
                                   "detail": f"tenant {_MARK_UUID}"}] * violations,
                   "provenance": {"collector_sha256": "c", "baseline_sha256": "b"}}
        (out / f"{label}.json").write_text(json_text if json_text is not None else json.dumps(payload),
                                           encoding="utf-8")
        (out / f"{label}.md").write_bytes(md_bytes if md_bytes is not None
                                          else f"- db `{_MARK_DB}` tenant {_MARK_UUID} at {_MARK_HOST}\n".encode())
        if raise_after_write is not None:
            raise raise_after_write
        return code
    return fake_main


def _patch_lane(monkeypatch, calls, fake_main, *, exit_fail=None, seed=lambda dsn: _SEED):
    from tools import collect_rls_evidence as rls
    from tools import run_ac11_security_threat_reports as ac11
    monkeypatch.setenv("INV_TEST_ADMIN_DSN", "postgresql://inv:secret-pass@127.0.0.1:1/postgres")
    monkeypatch.setattr(rls, "disposable_database", _FakeDisposable(calls, exit_fail=exit_fail))
    monkeypatch.setattr(ac11, "seed_audit_rows", seed)
    monkeypatch.setattr(rls, "main", fake_main)


def _assert_no_marker_exposed(out_dir: Path, summary: dict) -> None:
    texts = [json.dumps(summary)] + [p.read_bytes().decode("utf-8", "replace") for p in out_dir.iterdir()]
    for text in texts:
        for marker in (_MARK_DB, _MARK_UUID, _MARK_HOST, "secret-pass"):
            assert marker not in text
        tool.assert_redacted(text)


_PASSING_API = {"status": "complete", "exitCode": 0, "counts": {"passed": 20, "failed": 0, "error": 0}}


def test_observed_violation_survives_a_failed_teardown_and_artifacts_are_sanitized(tmp_path, monkeypatch):
    """Codex 79c55176: exit 1 then a DROP failure stayed VIOLATIONS/FAIL, not UNAVAILABLE."""
    calls: list[str] = []
    _patch_lane(monkeypatch, calls, _raw_rls_main(calls, 1, violations=1), exit_fail=_DROP_FAILURE)
    summary = tool.run_rls_collector(tmp_path, "x-rls")
    assert calls == ["create", "measure", "drop"]
    assert (summary["status"], summary["verdict"], summary["exitCode"]) == ("complete", "VIOLATIONS", 1)
    assert summary["violations"] == 1
    assert summary["cleanupError"] == "disposable database cleanup failed: RuntimeError"
    assert summary["redacted"] is True and "withheld" not in summary
    _assert_no_marker_exposed(tmp_path, summary)
    clauses = {k: {"status": "pass"} for k in tool.AC02_CLAUSES}
    assert tool.overall_verdict(clauses, _PASSING_API, summary) == "FAIL"
    md = tool.render_markdown(tool.build_evidence(provenance=_provenance(), api=_api(), rls=summary, note=None))
    assert "cleanup (recorded separately from the measurement): disposable database cleanup failed" in md


def test_successful_measurement_survives_a_failed_teardown_with_the_cleanup_error_recorded(tmp_path, monkeypatch):
    calls: list[str] = []
    _patch_lane(monkeypatch, calls, _raw_rls_main(calls, 0), exit_fail=_DROP_FAILURE)
    summary = tool.run_rls_collector(tmp_path, "x-rls")
    assert (summary["status"], summary["verdict"], summary["exitCode"]) == ("complete", "PASS", 0)
    assert summary["cleanupError"] == "disposable database cleanup failed: RuntimeError"
    assert summary["auditSeed"]["tenants"] == 2
    _assert_no_marker_exposed(tmp_path, summary)
    redacted = json.loads((tmp_path / "x-rls.json").read_text(encoding="utf-8"))
    assert redacted["database"]["name"] == "inv_rls_<redacted>"


def test_collector_raising_after_writing_still_tears_down_and_sanitizes(tmp_path, monkeypatch):
    calls: list[str] = []
    _patch_lane(monkeypatch, calls, _raw_rls_main(calls, 0, raise_after_write=RuntimeError(_MARK_UUID)),
                exit_fail=_DROP_FAILURE)
    summary = tool.run_rls_collector(tmp_path, "x-rls")
    assert calls == ["create", "measure", "drop"]
    assert (summary["status"], summary["verdict"]) == ("unavailable", "UNAVAILABLE")
    assert summary["reason"] == "RLS collector raised RuntimeError"
    assert summary["cleanupError"] == "disposable database cleanup failed: RuntimeError"
    _assert_no_marker_exposed(tmp_path, summary)


def test_seed_failure_of_any_kind_is_unavailable_and_still_tears_down(tmp_path, monkeypatch):
    calls: list[str] = []

    def broken(dsn):
        raise ConnectionError(f"postgresql://inv:secret-pass@{_MARK_HOST}")
    _patch_lane(monkeypatch, calls, _raw_rls_main(calls, 0), exit_fail=_DROP_FAILURE, seed=broken)
    summary = tool.run_rls_collector(tmp_path, "x-rls")
    assert calls == ["create", "drop"]
    assert summary["reason"] == "audit seed failed: ConnectionError"
    assert summary["cleanupError"] == "disposable database cleanup failed: RuntimeError"
    assert summary["verdict"] == "UNAVAILABLE" and "auditSeed" not in summary
    _assert_no_marker_exposed(tmp_path, summary)


@pytest.mark.parametrize("code, lane_verdict, bundle", [(0, "UNAVAILABLE", "UNAVAILABLE"),
                                                        (1, "VIOLATIONS", "FAIL")])
def test_artifacts_that_cannot_be_sanitized_are_withheld(tmp_path, monkeypatch, code, lane_verdict, bundle):
    """Invalid JSON and undecodable Markdown both carry markers: neither may stay on disk."""
    calls: list[str] = []
    _patch_lane(monkeypatch, calls, _raw_rls_main(
        calls, code, json_text='{"database": "' + _MARK_DB + '", truncated',
        md_bytes=b"\xff\xfe " + _MARK_UUID.encode()))
    summary = tool.run_rls_collector(tmp_path, "x-rls")
    assert sorted((w["artifact"], w["reason"], w["published"]) for w in summary["withheld"]) == [
        ("x-rls.json", "JSONDecodeError", False), ("x-rls.md", "UnicodeDecodeError", False)]
    assert list(tmp_path.iterdir()) == []
    assert summary["evidenceJson"] is None and summary["verdict"] == lane_verdict
    if code == 0:
        assert summary["collectorVerdict"] == "PASS"
        assert summary["reason"] == "RLS evidence withheld: it could not be sanitized and published"
    _assert_no_marker_exposed(tmp_path, summary)
    clauses = {k: {"status": "pass"} for k in tool.AC02_CLAUSES}
    assert tool.overall_verdict(clauses, _PASSING_API, summary) == bundle


# --- Codex review a92a9b33: staged publication, digest guard, configured secrets -------------

class _StageRoot:
    """Redirects the collector's private staging directory to a known disposable place."""

    def __init__(self, root: Path):
        self.root, self.made, self.dirs = root, [], []
        root.mkdir()

    def mkdtemp(self, prefix="", dir=None):
        self.dirs.append(dir)
        path = (Path(dir) if dir is not None else self.root) / f"{prefix}{len(self.made)}"
        path.mkdir()
        self.made.append(path)
        return str(path)


def _staged(monkeypatch, tmp_path) -> tuple[Path, _StageRoot]:
    import types
    out = tmp_path / "out"
    stages = _StageRoot(tmp_path / "stage")
    monkeypatch.setattr(tool, "tempfile", types.SimpleNamespace(mkdtemp=stages.mkdtemp))
    return out, stages


def _readonly_bad_md_main(calls, code, violations=0):
    """Valid JSON plus a READ-ONLY Markdown file with invalid UTF-8 and a synthetic DB marker."""
    inner = _raw_rls_main(calls, code, violations=violations, md_bytes=b"\xff\xfe db " + _MARK_DB.encode())

    def fake_main(argv):
        result = inner(argv)
        out = Path(argv[argv.index("--out-dir") + 1]); label = argv[argv.index("--label") + 1]
        os.chmod(out / f"{label}.md", 0o444)
        return result
    return fake_main


@pytest.mark.parametrize("code, violations, lane_verdict, bundle", [(0, 0, "UNAVAILABLE", "UNAVAILABLE"),
                                                                    (1, 1, "VIOLATIONS", "FAIL")])
def test_read_only_malformed_artifact_never_reaches_the_publication_directory(
        tmp_path, monkeypatch, code, violations, lane_verdict, bundle):
    """Finding 1: the raw file is only ever in staging; only the sanitized JSON is published."""
    calls: list[str] = []
    out, stages = _staged(monkeypatch, tmp_path)
    _patch_lane(monkeypatch, calls, _readonly_bad_md_main(calls, code, violations))
    summary = tool.run_rls_collector(out, "x-rls")
    assert calls == ["create", "measure", "drop"]
    assert sorted(p.name for p in out.iterdir()) == ["x-rls.json"]
    assert summary["withheld"] == [{"artifact": "x-rls.md", "reason": "UnicodeDecodeError", "published": False}]
    assert summary["verdict"] == lane_verdict
    assert not stages.made[0].exists() and "stagingCleanupError" not in summary  # read-only staged file removed
    _assert_no_marker_exposed(out, summary)
    clauses = {k: {"status": "pass"} for k in tool.AC02_CLAUSES}
    assert tool.overall_verdict(clauses, _PASSING_API, summary) == bundle


def test_staging_that_cannot_be_removed_is_reported_and_still_never_published(tmp_path, monkeypatch):
    calls: list[str] = []
    out, stages = _staged(monkeypatch, tmp_path)
    _patch_lane(monkeypatch, calls, _readonly_bad_md_main(calls, 1, violations=1))
    monkeypatch.setattr(tool, "_remove_staging", lambda stage, out_dir: "PermissionError")
    summary = tool.run_rls_collector(out, "x-rls")
    assert summary["stagingCleanupError"] == "RLS staging directory not removed: PermissionError"
    assert (summary["verdict"], summary["exitCode"]) == ("VIOLATIONS", 1)
    assert sorted(p.name for p in out.iterdir()) == ["x-rls.json"]  # the raw md stayed in staging only
    assert (stages.made[0] / "x-rls.md").exists()
    _assert_no_marker_exposed(out, summary)


def test_raw_digest_failure_keeps_the_violation_cleanup_and_publication(tmp_path, monkeypatch):
    """Finding 2: PermissionError from the initial raw JSON read after exit 1."""
    calls: list[str] = []
    out, stages = _staged(monkeypatch, tmp_path)
    _patch_lane(monkeypatch, calls, _raw_rls_main(calls, 1, violations=1))
    real_read_bytes = Path.read_bytes

    def flaky_read_bytes(self):
        if self.parent.parent == stages.root and self.suffix == ".json":
            raise PermissionError("synthetic digest failure")
        return real_read_bytes(self)
    monkeypatch.setattr(Path, "read_bytes", flaky_read_bytes)
    summary = tool.run_rls_collector(out, "x-rls")
    assert calls == ["create", "measure", "drop"]
    assert (summary["status"], summary["verdict"], summary["exitCode"]) == ("complete", "VIOLATIONS", 1)
    assert summary["rawDigestError"] == "raw RLS JSON digest unavailable: PermissionError"
    assert "rawJsonSha256" not in summary and summary["violations"] == 1
    assert sorted(p.name for p in out.iterdir()) == ["x-rls.json", "x-rls.md"]
    assert not stages.made[0].exists()
    _assert_no_marker_exposed(out, summary)
    clauses = {k: {"status": "pass"} for k in tool.AC02_CLAUSES}
    assert tool.overall_verdict(clauses, _PASSING_API, summary) == "FAIL"


@pytest.mark.parametrize("password", ["Synth-Audit-Pw-7f3", 'Synth"Quote\\Pw-7f3'])
def test_configured_credentials_in_child_artifacts_are_redacted_before_publication(tmp_path, monkeypatch, password):
    """Finding 3: a configured INV_AUDIT_DSN password in valid child JSON and Markdown."""
    calls: list[str] = []
    out, stages = _staged(monkeypatch, tmp_path)
    dsn = f"postgresql://auditor:{password}@db.invalid:5432/audit"
    child = {"roles": {"inv_app": {}}, "violations": [], "accepted": [], "unmeasured": [],
             "note": f"audit login {password}", "detail": {f"key {password}": f"dsn {dsn}"},
             "provenance": {"collector_sha256": "c", "baseline_sha256": "b"}}
    _patch_lane(monkeypatch, calls, _raw_rls_main(calls, 0, json_text=json.dumps(child),
                                                 md_bytes=f"- audit `{password}` via {dsn}\n".encode()))
    monkeypatch.setenv("INV_AUDIT_DSN", dsn)
    summary = tool.run_rls_collector(out, "x-rls")
    assert (summary["status"], summary["verdict"]) == ("complete", "PASS")
    assert "withheld" not in summary
    published = {p.name: p.read_text(encoding="utf-8") for p in out.iterdir()}
    assert sorted(published) == ["x-rls.json", "x-rls.md"]
    for text in published.values():
        assert password not in text and json.dumps(password)[1:-1] not in text and dsn not in text
        assert tool.CREDENTIAL_PLACEHOLDER in text
        tool.assert_no_secrets(text)
    document = json.loads(published["x-rls.json"])
    assert document["note"] == "audit login <credential:redacted>"
    assert document["detail"] == {"key <credential:redacted>": "dsn <credential:redacted>"}
    assert not stages.made[0].exists()


def test_child_artifact_that_still_carries_a_secret_is_withheld(tmp_path, monkeypatch):
    """If redaction cannot remove a configured secret, the artifact is not published."""
    calls: list[str] = []
    out, _stages = _staged(monkeypatch, tmp_path)
    child = {"roles": {}, "violations": [], "accepted": [], "unmeasured": [], "note": "login Synth-Pw-9",
             "provenance": {}}
    _patch_lane(monkeypatch, calls, _raw_rls_main(calls, 0, json_text=json.dumps(child),
                                                 md_bytes=b"- login Synth-Pw-9\n"))
    monkeypatch.setenv("INV_AUDIT_DSN", "postgresql://auditor:Synth-Pw-9@db.invalid:5432/audit")
    monkeypatch.setattr(tool, "redact_secrets", lambda text: text)  # a redactor that misses it
    summary = tool.run_rls_collector(out, "x-rls")
    assert sorted((w["artifact"], w["reason"]) for w in summary["withheld"]) == [
        ("x-rls.json", "ValueError"), ("x-rls.md", "ValueError")]
    assert list(out.iterdir()) == [] and summary["verdict"] == "UNAVAILABLE"
    assert summary["collectorVerdict"] == "PASS"


# --- Codex review 030afb1b: credential order/encoding, label and staging containment ---------

# Synthetic only: a documentation-range IPv4 with a port, and a percent-encoded password written
# with lowercase hex, which no canonical re-encoding reproduces -- only the as-written form matches.
_ENC_PW = "Synth%40Enc%2fPw%3a9"
_DEC_PW = "Synth@Enc/Pw:9"
_ENC_DSN = f"postgresql://auditor:{_ENC_PW}@203.0.113.7:6543/audit"


def test_encoded_credentials_in_a_uri_with_host_port_are_removed_before_identifier_substitution(
        tmp_path, monkeypatch):
    """Identifier substitution rewrites ``IPv4:port``; the credential must already be gone by then."""
    calls: list[str] = []
    out, _stages = _staged(monkeypatch, tmp_path)
    child = {"roles": {"inv_app": {}}, "violations": [], "accepted": [], "unmeasured": [],
             "uri": _ENC_DSN, "encoded": f"pw={_ENC_PW}", "decoded": f"pw={_DEC_PW}",
             "provenance": {"collector_sha256": "c", "baseline_sha256": "b"}}
    _patch_lane(monkeypatch, calls, _raw_rls_main(calls, 0, json_text=json.dumps(child),
                                                 md_bytes=f"- {_ENC_DSN} / {_ENC_PW} / {_DEC_PW}\n".encode()))
    monkeypatch.setenv("INV_AUDIT_DSN", _ENC_DSN)
    summary = tool.run_rls_collector(out, "x-rls")
    assert (summary["status"], summary["verdict"]) == ("complete", "PASS") and "withheld" not in summary
    published = {p.name: p.read_text(encoding="utf-8") for p in out.iterdir()}
    assert sorted(published) == ["x-rls.json", "x-rls.md"]
    for text in published.values():
        for secret in (_ENC_PW, _DEC_PW, _ENC_DSN, "203.0.113.7:6543"):
            assert secret not in text
        tool.assert_no_secrets(text)
    document = json.loads(published["x-rls.json"])
    assert document["uri"] == tool.CREDENTIAL_PLACEHOLDER
    assert document["encoded"] == document["decoded"] == "pw=" + tool.CREDENTIAL_PLACEHOLDER


def test_encoded_credentials_are_redacted_in_the_bundle_note_and_every_password_form_is_a_secret(monkeypatch):
    monkeypatch.setenv("INV_AUDIT_DSN", _ENC_DSN)
    forms = {value for key, kind, value in tool.configured_secrets() if key == "INV_AUDIT_DSN"}
    assert {_ENC_DSN, _ENC_PW, _DEC_PW} <= forms
    note = tool.sanitize_text(f"audit at {_ENC_DSN}; pw {_ENC_PW}")
    assert _ENC_PW not in note and _DEC_PW not in note and "203.0.113.7" not in note
    tool.assert_no_secrets(note)
    with pytest.raises(ValueError, match="password"):
        tool.assert_no_secrets(tool.redact_text(f"pw {_ENC_PW} at 203.0.113.7:6543"))  # old order leaks


@pytest.mark.parametrize("label", ["../escape", "..", "a/b", "a\\b", "C:\\x", "", ".hidden", "a..b", "-x", "x y"])
def test_unsafe_labels_are_rejected_before_any_database_or_file(tmp_path, monkeypatch, label):
    calls: list[str] = []
    out, stages = _staged(monkeypatch, tmp_path)
    _patch_lane(monkeypatch, calls, _raw_rls_main(calls, 0))
    summary = tool.run_rls_collector(out, label)
    assert calls == [] and stages.made == []
    assert summary["status"] == "unavailable" and summary["reason"].startswith("RLS staging rejected: ")
    assert list(out.iterdir()) == [] and sorted(p.name for p in tmp_path.iterdir()) == ["out", "stage"]


def test_cli_refuses_an_unsafe_label_before_measuring(tmp_path, monkeypatch):
    monkeypatch.setenv("INV_TEST_ADMIN_DSN", "postgresql://inv:pw@127.0.0.1:1/postgres")
    monkeypatch.setattr(tool, "collect_provenance", lambda executor=None: _provenance())
    ran: list[str] = []
    monkeypatch.setattr(tool, "run_api_suite", lambda junit_path, python=None: ran.append("api") or _api())
    monkeypatch.setattr(tool, "run_rls_collector", lambda out_dir, label: ran.append("rls") or _rls())
    code = tool.main(["--out-dir", str(tmp_path / "out"), "--label", "../outside",
                      "--junit-dir", str(tmp_path / "junit")])
    assert code == 2 and ran == []
    assert sorted(p.name for p in tmp_path.iterdir()) == []


def test_staging_inside_the_publication_root_falls_back_beside_it(tmp_path, monkeypatch):
    """A temporary directory inside the output root is rejected; staging moves beside the root."""
    calls: list[str] = []
    out, stages = _staged(monkeypatch, tmp_path)
    out.mkdir()
    stages.root = out  # the "system temporary directory" is inside the publication root
    _patch_lane(monkeypatch, calls, _raw_rls_main(calls, 1, violations=1))
    summary = tool.run_rls_collector(out, "x-rls")
    first, second = stages.made
    assert stages.dirs == [None, str(out.resolve().parent)]
    assert not first.exists()  # the empty rejected candidate
    assert second.parent == out.resolve().parent and not second.exists()
    assert (summary["verdict"], summary["exitCode"]) == ("VIOLATIONS", 1)
    assert sorted(p.name for p in out.iterdir()) == ["x-rls.json", "x-rls.md"]
    _assert_no_marker_exposed(out, summary)


def test_no_disjoint_staging_means_no_measurement(tmp_path, monkeypatch):
    calls: list[str] = []
    out, stages = _staged(monkeypatch, tmp_path)
    out.mkdir()
    keep = out / "existing-evidence.json"; keep.write_text("{}", encoding="utf-8")

    def always_inside(prefix="", dir=None):  # every candidate lands inside the publication root
        path = out / f"{prefix}{len(stages.made)}"
        path.mkdir(); stages.made.append(path)
        return str(path)
    monkeypatch.setattr(tool.tempfile, "mkdtemp", always_inside)
    _patch_lane(monkeypatch, calls, _raw_rls_main(calls, 0))
    summary = tool.run_rls_collector(out, "x-rls")
    assert calls == [] and summary["status"] == "unavailable"
    assert summary["reason"].startswith("RLS staging rejected: no staging directory disjoint")
    assert sorted(p.name for p in out.iterdir()) == ["existing-evidence.json"]


def test_a_non_empty_or_ancestor_candidate_is_never_deleted(tmp_path, monkeypatch):
    calls: list[str] = []
    out, stages = _staged(monkeypatch, tmp_path)
    out.mkdir()
    keep = out / "existing-evidence.json"; keep.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(tool.tempfile, "mkdtemp", lambda prefix="", dir=None: str(tmp_path))  # an ancestor
    _patch_lane(monkeypatch, calls, _raw_rls_main(calls, 0))
    summary = tool.run_rls_collector(out, "x-rls")
    assert calls == [] and summary["status"] == "unavailable"
    assert keep.is_file() and tmp_path.is_dir()


def _reject_publication_children(monkeypatch, out):
    """Child validation refuses every name under the publication root (as a redirecting link would)."""
    real_child = tool._child

    def child(root, name):
        if root == out.resolve():
            raise tool.StagingError("an artifact name does not resolve inside its directory")
        return real_child(root, name)
    monkeypatch.setattr(tool, "_child", child)


def test_child_rejection_removes_the_empty_candidate_it_created(tmp_path, monkeypatch):
    calls: list[str] = []
    out, stages = _staged(monkeypatch, tmp_path)
    out.mkdir()
    keep = out / "existing-evidence.json"; keep.write_text("{}", encoding="utf-8")
    _reject_publication_children(monkeypatch, out)
    _patch_lane(monkeypatch, calls, _raw_rls_main(calls, 1, violations=1))
    summary = tool.run_rls_collector(out, "x-rls")
    assert calls == [] and summary["status"] == "unavailable"
    assert summary["reason"] == "RLS staging rejected: an artifact name does not resolve inside its directory"
    assert summary["verdict"] == "UNAVAILABLE" and "finalized" not in summary
    assert len(stages.made) == 1 and not stages.made[0].exists()
    assert sorted(p.name for p in out.iterdir()) == ["existing-evidence.json"]
    assert stages.root.is_dir() and list(stages.root.iterdir()) == []


def test_child_rejection_never_removes_a_candidate_that_is_not_empty_or_not_owned(tmp_path, monkeypatch):
    out, stages = _staged(monkeypatch, tmp_path)
    out.mkdir()
    _reject_publication_children(monkeypatch, out)
    returned = iter([
        (stages.root / (tool.STAGING_PREFIX + "busy"), "occupied.txt"),  # not empty
        (stages.root / "unprefixed-candidate", None),                    # not a staging name
    ])

    def mkdtemp(prefix="", dir=None):
        path, filler = next(returned)
        path.mkdir()
        if filler:
            (path / filler).write_text("synthetic", encoding="utf-8")
        stages.made.append(path)
        return str(path)
    monkeypatch.setattr(tool.tempfile, "mkdtemp", mkdtemp)
    for _ in range(2):
        with pytest.raises(tool.StagingError):
            tool.make_staging(out, "x-rls")
    busy, unprefixed = stages.made
    assert (busy / "occupied.txt").is_file() and unprefixed.is_dir()
    assert list(out.iterdir()) == []


def test_child_rejection_from_a_redirecting_publication_link_leaves_no_staging(tmp_path, monkeypatch):
    """The real trigger: a pre-existing link at the publication name pointing outside the root."""
    out, stages = _staged(monkeypatch, tmp_path)
    out.mkdir()
    target = tmp_path / "elsewhere.json"; target.write_text("{}", encoding="utf-8")
    try:
        os.symlink(target, out / "x-rls.json")
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links are not available to this user")
    with pytest.raises(tool.StagingError):
        tool.make_staging(out, "x-rls")
    assert len(stages.made) == 1 and not stages.made[0].exists()
    assert target.read_text(encoding="utf-8") == "{}"


def test_publication_resolves_every_child_inside_its_directory(tmp_path):
    """Defence in depth below label validation: a traversing name is never read or written."""
    stage = tmp_path / (tool.STAGING_PREFIX + "x"); stage.mkdir()
    out = tmp_path / "out"; out.mkdir()
    (tmp_path / "escape.json").write_text('{"secret": "' + _MARK_DB + '"}', encoding="utf-8")
    with pytest.raises(tool.StagingError):
        tool._child(stage.resolve(), "../escape.json")
    result = tool.publish_rls_artifacts(stage, out, "../escape")
    assert sorted((w["artifact"], w["reason"]) for w in result["withheld"]) == [
        ("../escape.json", "StagingError"), ("../escape.md", "StagingError")]
    assert list(out.iterdir()) == [] and (tmp_path / "escape.json").is_file()


def test_staging_removal_refuses_anything_but_a_disjoint_staging_directory(tmp_path):
    out = tmp_path / "out"; out.mkdir()
    (out / "evidence.json").write_text("{}", encoding="utf-8")
    inside = out / (tool.STAGING_PREFIX + "inside"); inside.mkdir()
    unprefixed = tmp_path / "not-staging"; unprefixed.mkdir()
    assert tool._remove_staging(out, out) == "StagingContainmentError"
    assert tool._remove_staging(inside, out) == "StagingContainmentError"
    assert tool._remove_staging(unprefixed, out) == "StagingContainmentError"
    assert tool._remove_staging(tmp_path, out) == "StagingContainmentError"
    assert (out / "evidence.json").is_file() and inside.is_dir() and unprefixed.is_dir()


def test_rls_evidence_outside_repo_is_recorded_as_placeholder_not_relative_to(tmp_path, monkeypatch):
    """Hosted CI writes to /tmp: relative_to(REPO_ROOT) must never raise or leak the absolute path."""
    from tools import collect_rls_evidence as rls
    from tools import run_ac11_security_threat_reports as ac11
    calls: list[str] = []
    monkeypatch.setattr(rls, "disposable_database", _FakeDisposable(calls))
    monkeypatch.setattr(ac11, "seed_audit_rows", lambda dsn: _SEED)
    monkeypatch.setattr(rls, "main", _fake_rls_main(calls, []))
    monkeypatch.setenv("INV_TEST_ADMIN_DSN", "postgresql://inv:pw@127.0.0.1:1/postgres")
    outside = tmp_path / "outside"
    summary = tool.run_rls_collector(outside, "x-rls")
    assert summary["evidenceJson"] == "<outside-repo>/x-rls.json"
    assert str(outside) not in json.dumps(summary)
    assert tool.evidence_ref(REPO_ROOT / "docs" / "x.json") == "docs/x.json"
