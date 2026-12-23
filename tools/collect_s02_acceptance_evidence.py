"""S02-DB AC-02 acceptance evidence collector (API <-> PostgreSQL auth/isolation).

Runs, at one fixed code SHA and in one invocation, the existing evidence that the
S02-DB review package maps to AC-02 and bundles it into a redacted JSON/Markdown
pair:

* ``tests/test_api.py`` (TestClient -> API -> real PostgreSQL) for the four AC-02
  clauses: allowed Node registration/readback, bootstrap token replay blocking,
  cross-tenant/project isolation, and denial recording;
* ``tools/collect_rls_evidence.py`` for the row-level-security boundary of every
  measured database role, on that collector's own disposable database after
  ``public.audit_events`` has been seeded by the product's own writers
  (``run_ac11_security_threat_reports.seed_audit_rows``, card 236).  Without the
  seed the ``inv_cancel_bridge_owner`` identity comparison runs over zero rows,
  which the collector correctly reports as UNMEASURED (card 225), so the bundle
  could never measure that boundary.  A seed that cannot be written, writes the
  wrong rows or is not policy-enforced makes the RLS lane unavailable, never a pass.

Nothing here re-implements a check.  The clause table below is the card-5 review
package's "AC-02 clause <-> evidence" table; the tests are reused unchanged, and a
PG-free test asserts every listed case still exists in ``tests/test_api.py``.

Honesty rules baked into the output:

* a clause is ``pass`` only if every mapped case passed in THIS run; a skipped or
  missing case makes the clause ``not_run`` (never ``pass``);
* items that need user inputs U2..U5 (real IdP issuer/JWKS, CA, DNS, physical
  Node mTLS/heartbeat) are always ``UNMEASURED`` and carry no numbers;
* ``acceptanceClaim`` is always ``false``: this bundle feeds the S02-DB review, it
  does not close AC-02;
* the verdict is fail-closed on the WHOLE API suite: any failed/error case in
  ``tests/test_api.py`` (mapped or not), a non-zero pytest exit, or a suite status
  other than ``complete`` makes the bundle FAIL; a failure anywhere outranks an
  unavailable sibling (FAIL, never UNAVAILABLE), and UNAVAILABLE only when nothing failed;
* provenance is computed with the repository root as cwd; a dirty working tree is
  refused by default (``--allow-dirty-tree`` is an explicit, recorded opt-out); the
  default label carries the SHA and a UTC timestamp and an existing output with the
  same label is refused rather than deleted or overwritten;
* redaction contract (checked before every write, violations refuse the write):
  - DSN values and their passwords from ``INV_TEST_ADMIN_DSN`` / ``INV_AUDIT_DSN`` /
    ``INV_DATABASE_URL`` / ``INV_TEST_DATABASE_URL`` are never written;
  - ephemeral identifiers are replaced by placeholders in every produced file,
    including the RLS collector's JSON/Markdown: disposable database names
    (``inv_rls_<hex>``, ``inv_backend_test_<hex>``), UUIDs (tenant ids, GUC probe
    values), and ``IPv4:port`` pairs;
  - ``--note`` is free text: it passes through the same placeholder redaction and
    the same DSN/password refusal, nothing else in it is inspected;
  - pytest failure messages are never kept (only parameter-free case ids and counts).

Exit codes: 0 measured clauses and RLS all pass; 1 a measured clause or any API
case failed, or the RLS collector found violations; 2 observation unavailable (no
DSN, pytest could not run); 3 nothing measured / UNMEASURED only.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any
import xml.etree.ElementTree as ET

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.provenance import collect as collect_provenance  # noqa: E402

SCHEMA_VERSION = "s02-db-acceptance-evidence:1"
API_SUITE = "tests/test_api.py"
API_CLASSNAME = "tests.test_api"
DEFAULT_OUT_DIR = REPO_ROOT / "docs/vault/30_Development/Evidence/s02-db-acceptance"

# Card-5 review package, table A-1 (AC-02 clause <-> evidence), reused verbatim.
AC02_CLAUSES: dict[str, dict[str, Any]] = {
    "allowed-node-registration-and-read": {
        "title": "허용 Node 등록·조회 성공",
        "cases": [
            "test_enrolled_node_is_registered_and_readable",
            "test_node_enrollment_db_route_rejects_invalid_response_shape",
            "test_heartbeat_advances_and_replays_are_ignored",
            "test_heartbeat_observations_land_in_the_right_partition",
        ],
    },
    "bootstrap-token-replay-blocked": {
        "title": "토큰 재사용 차단",
        "cases": [
            "test_bootstrap_token_cannot_be_used_twice",
            "test_unknown_bootstrap_token_is_rejected",
            "test_missing_credential_is_refused",
            "test_unknown_credential_is_refused",
        ],
    },
    "cross-tenant-project-isolation": {
        "title": "다른 project/tenant 정보 접근 차단",
        "cases": [
            "test_another_tenants_node_is_not_listed",
            "test_another_tenants_node_is_not_readable_by_id",
            "test_project_scope_is_checked_separately_from_tenancy",
            "test_another_tenant_cannot_see_the_contribution",
            "test_a_tokens_tenant_is_binding",
            "test_a_heartbeat_for_a_node_you_are_not_is_refused",
            "test_liveness_sweep_does_not_cross_tenants",
        ],
    },
    "denial-recorded": {
        "title": "인증 실패 기록",
        "cases": ["test_denials_are_recorded"],
    },
}

# User inputs the S02 checklist still owes; values are never recorded here.
EXTERNAL_WAITS: list[dict[str, str]] = [
    {"id": "U2", "item": "실 IdP(OIDC issuer/JWKS) 경유 로그인", "owner": "user decision; S02-BE"},
    {"id": "U3", "item": "실 CA 발급 Node 인증서", "owner": "user; S01-BE"},
    {"id": "U4", "item": "DNS/endpoint 확정", "owner": "user; S01-BE"},
    {"id": "U5", "item": "물리 Node mTLS/heartbeat 실장비", "owner": "user hardware; S02-BE"},
]

RLS_EXIT_VERDICT = {0: "PASS", 1: "VIOLATIONS", 2: "UNAVAILABLE", 3: "UNMEASURED"}
_SAFE_NAME = re.compile(r"[A-Za-z0-9_]+")
_SAFE_CLASS = re.compile(r"[A-Za-z0-9_.]+")


def evidence_ref(path: Path) -> str:
    """Repo-relative POSIX path, or a placeholder for outputs outside the repository (e.g. CI tmp)."""
    try:
        return path.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
    except ValueError:
        return f"<outside-repo>/{path.name}"


def safe_case_id(case: ET.Element) -> str | None:
    """classname::name without parameter values; None when it cannot be made safe."""
    classname = case.get("classname") or ""
    name = (case.get("name") or "").split("[", 1)[0]
    if not _SAFE_CLASS.fullmatch(classname) or not _SAFE_NAME.fullmatch(name):
        return None
    return f"{classname}::{name}"


def parse_junit(raw: bytes) -> dict[str, Any]:
    """Counts plus per-case outcome keyed by safe id.  Failure text is never kept."""
    root = ET.fromstring(raw)
    if root.tag not in ("testsuites", "testsuite"):
        raise ValueError("not JUnit")
    outcomes: dict[str, str] = {}
    counts = {"passed": 0, "failed": 0, "error": 0, "skipped": 0}
    for case in root.findall(".//testcase"):
        if case.find("failure") is not None:
            outcome = "failed"
        elif case.find("error") is not None:
            outcome = "error"
        elif case.find("skipped") is not None:
            outcome = "skipped"
        else:
            outcome = "passed"
        counts[outcome] += 1
        case_id = safe_case_id(case)
        if case_id is not None:
            outcomes[case_id] = outcome
    return {"counts": counts, "outcomes": outcomes}


def clause_status(outcomes: dict[str, str], cases: list[str]) -> dict[str, Any]:
    """pass only when every mapped case passed in this run."""
    per_case = {}
    for name in cases:
        per_case[name] = outcomes.get(f"{API_CLASSNAME}::{name}", "missing")
    values = set(per_case.values())
    if values == {"passed"}:
        status = "pass"
    elif values & {"failed", "error"}:
        status = "fail"
    else:
        status = "not_run"
    return {"status": status, "cases": per_case}


def evaluate_clauses(outcomes: dict[str, str]) -> dict[str, Any]:
    return {
        key: {"title": spec["title"], **clause_status(outcomes, spec["cases"])}
        for key, spec in AC02_CLAUSES.items()
    }


def run_api_suite(junit_path: Path, *, python: str = sys.executable) -> dict[str, Any]:
    """Run tests/test_api.py once with JUnit output; credentials stay in the env."""
    junit_path.parent.mkdir(parents=True, exist_ok=True)
    junit_path.unlink(missing_ok=True)
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    python_paths = [str(REPO_ROOT / "src"), str(REPO_ROOT / "services" / "control-plane" / "src")]
    if env.get("PYTHONPATH"):
        python_paths.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(python_paths)
    command = [python, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rs", API_SUITE,
               f"--junitxml={junit_path}"]
    started = dt.datetime.now(dt.timezone.utc)
    completed = subprocess.run(command, cwd=REPO_ROOT, env=env, capture_output=True, text=True)
    elapsed = (dt.datetime.now(dt.timezone.utc) - started).total_seconds()
    result: dict[str, Any] = {
        "suite": API_SUITE,
        "command": "pytest -q -p no:cacheprovider -rs tests/test_api.py --junitxml=<junit>",
        "exitCode": completed.returncode,
        "elapsedSeconds": round(elapsed, 3),
        "junitSha256": None,
        "counts": None,
        "outcomes": {},
        "status": "unavailable",
    }
    if not junit_path.is_file():
        return result
    raw = junit_path.read_bytes()
    result["junitSha256"] = hashlib.sha256(raw).hexdigest()
    try:
        parsed = parse_junit(raw)
    except (ET.ParseError, ValueError):
        result["status"] = "invalid-junit"
        return result
    result["counts"] = parsed["counts"]
    result["outcomes"] = parsed["outcomes"]
    executed = parsed["counts"]["passed"] + parsed["counts"]["failed"] + parsed["counts"]["error"]
    if executed == 0:
        result["status"] = "not_run"
    elif completed.returncode == 0 and not (parsed["counts"]["failed"] or parsed["counts"]["error"]):
        result["status"] = "complete"
    else:
        result["status"] = "failed"
    return result


def run_rls_collector(out_dir: Path, label: str) -> dict[str, Any]:
    """Run the existing RLS boundary collector against a disposable database with seeded audit rows.

    The database, the seed and the measurement are the existing tools' own: the collector's
    ``disposable_database`` (migrated, two tenants with a project each, dropped on exit), the
    AC-11 producer's ``seed_audit_rows`` (two rows per tenant through the product's audit writers
    as ``inv_app``, proven policy-enforced and counted by the owner), then the collector's CLI on
    that database.  Nothing about the measurement or the baseline changes.

    Outcomes are kept apart and none overwrites another (Codex reviews 79c55176 and a92a9b33):

    * the measurement -- the collector's exit code once it has returned.  A teardown, digest or
      publication error after that never turns an observed VIOLATIONS into anything but a FAIL;
    * the seed -- refused or failed means nothing was measured (unavailable, never a pass);
    * the teardown -- recorded as ``cleanupError`` with the exception type only;
    * the raw digest -- recorded as ``rawDigestError`` when the staged JSON cannot be hashed;
    * publication -- the collector writes into a private staging directory outside ``out_dir``
      and only validated, sanitized copies are published (:func:`publish_rls_artifacts`).  The
      staging directory is removed afterwards; a removal failure is ``stagingCleanupError``.

    Every step after the measurement runs in its own guard, so each one happens even when an
    earlier one fails.
    """
    from tools import collect_rls_evidence as rls
    from tools import run_ac11_security_threat_reports as ac11

    admin = os.environ.get("INV_TEST_ADMIN_DSN")
    if not admin:
        return {"status": "unavailable", "verdict": "UNAVAILABLE", "reason": "INV_TEST_ADMIN_DSN is absent"}
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"{label}.json"
    # Staging is created and verified before any raw evidence exists or any database is made:
    # the label is a plain file stem, every child name resolves inside its own directory, and the
    # staging directory and the publication directory are disjoint (Codex review 030afb1b).
    try:
        stage = make_staging(out_dir, label)
    except StagingError as error:
        return {"status": "unavailable", "verdict": "UNAVAILABLE", "reason": f"RLS staging rejected: {error}"}
    except Exception as error:  # noqa: BLE001
        return {"status": "unavailable", "verdict": "UNAVAILABLE",
                "reason": f"RLS staging unavailable: {type(error).__name__}"}
    try:
        database = rls.disposable_database(admin)
        dsn, tenant_a = database.__enter__()
    except Exception as error:  # noqa: BLE001 - creation messages can carry the admin DSN
        summary = {"status": "unavailable", "verdict": "UNAVAILABLE",
                   "reason": f"disposable database unavailable: {type(error).__name__}"}
        removal = _remove_staging(stage, out_dir)
        if removal is not None:
            summary["stagingCleanupError"] = f"RLS staging directory not removed: {removal}"
        return summary
    code: int | None = None
    seed: dict[str, Any] | None = None
    reason: str | None = None
    diagnostics: dict[str, str] = {}
    raw_sha: str | None = None
    finalized: dict[str, Any] = {"redacted": False}
    try:
        try:
            seed = ac11.seed_audit_rows(dsn)
        except ac11.ProducerError as refused:
            # A seed that is not exactly the policy-enforced rows it meant to write leaves the
            # comparison unproven: unavailable, never a pass over an empty or wrong table.
            print(f"audit seed refused: {refused}", file=sys.stderr)
            reason = "audit seed refused: " + sanitize_text(str(refused))
        except Exception as error:  # noqa: BLE001 - driver messages can carry the DSN
            reason = f"audit seed failed: {type(error).__name__}"
        if seed is not None:
            try:
                code = rls.main(["--dsn", dsn, "--tenant", tenant_a, "--out-dir", str(stage),
                                 "--label", label])
            except Exception as error:  # noqa: BLE001 - the CLI maps its own failures to exit 2
                reason = f"RLS collector raised {type(error).__name__}"
    except Exception as error:  # noqa: BLE001
        reason = f"RLS lane could not run: {type(error).__name__}"
    finally:
        staged_json = stage / f"{label}.json"
        try:
            if staged_json.is_file():
                raw_sha = hashlib.sha256(staged_json.read_bytes()).hexdigest()
        except Exception as error:  # noqa: BLE001 - a digest failure must not skip what follows
            diagnostics["rawDigestError"] = f"raw RLS JSON digest unavailable: {type(error).__name__}"
        try:
            database.__exit__(None, None, None)
        except Exception as error:  # noqa: BLE001 - DROP/connection messages can carry the DSN
            diagnostics["cleanupError"] = f"disposable database cleanup failed: {type(error).__name__}"
        try:
            finalized = publish_rls_artifacts(stage, out_dir, label)
        except Exception as error:  # noqa: BLE001 - nothing raw is ever written to out_dir
            finalized = {"redacted": False, "publicationError": type(error).__name__}
        removal = _remove_staging(stage, out_dir)
        if removal is not None:
            diagnostics["stagingCleanupError"] = f"RLS staging directory not removed: {removal}"
    if code is None:
        summary: dict[str, Any] = {"status": "unavailable", "verdict": "UNAVAILABLE", "reason": reason}
    else:
        summary = {"status": "complete" if code in (0, 1, 3) else "unavailable",
                   "verdict": RLS_EXIT_VERDICT.get(code, "UNAVAILABLE"), "exitCode": code}
    if seed is not None:
        summary["auditSeed"] = {"table": seed["table"], "path": seed["path"], "role": seed["role"],
                                "tenants": len(seed["tenants"]), "rowsPerTenant": seed["rowsPerTenant"],
                                "crossTenantWriteRefused": bool(seed["crossTenantWriteRefusedWith"])}
    summary.update(diagnostics)
    summary["evidenceJson"] = evidence_ref(json_path) if json_path.is_file() else None
    if raw_sha is not None:
        summary["rawJsonSha256"] = raw_sha
    summary.update(finalized)
    if code is not None and (finalized.get("withheld") or finalized.get("publicationError")):
        # A measured violation stays a FAIL even without its artifact.  Anything else cannot be
        # shown, so it is not reported as measured.
        if summary["verdict"] != "VIOLATIONS":
            summary["collectorVerdict"] = summary["verdict"]
            summary["status"], summary["verdict"] = "unavailable", "UNAVAILABLE"
            summary["reason"] = "RLS evidence withheld: it could not be sanitized and published"
    if json_path.is_file():
        try:
            payload = json.loads(json_path.read_text(encoding="utf-8"))
        except Exception as error:  # noqa: BLE001 - the published copy was validated; be safe anyway
            summary["publishedReadError"] = type(error).__name__
        else:
            summary["roles"] = sorted(payload.get("roles", {}).keys())
            summary["violations"] = len(payload.get("violations", []))
            summary["accepted"] = len(payload.get("accepted", []))
            summary["unmeasured"] = len(payload.get("unmeasured", []))
            summary["collectorSha256"] = (payload.get("provenance") or {}).get("collector_sha256")
            summary["baselineSha256"] = (payload.get("provenance") or {}).get("baseline_sha256")
    return summary


def overall_verdict(clauses: dict[str, Any], api: dict[str, Any], rls: dict[str, Any]) -> str:
    statuses = {c["status"] for c in clauses.values()}
    counts = api.get("counts") or {}
    # Fail closed first, on the whole API suite (mapped or not) and the RLS lane: any
    # observed failure outranks an unavailable sibling, so failed+unavailable is FAIL.
    observed_failure = (
        counts.get("failed", 0) > 0
        or counts.get("error", 0) > 0
        or "fail" in statuses
        or rls.get("verdict") == "VIOLATIONS"
        or (api["status"] == "complete" and api.get("exitCode") != 0)
    )
    if observed_failure:
        return "FAIL"
    if api["status"] in ("unavailable", "invalid-junit") or rls["status"] == "unavailable":
        return "UNAVAILABLE"
    if api["status"] == "not_run":
        return "NOT_RUN"
    if api["status"] != "complete":
        return "FAIL"
    if statuses == {"pass"} and rls["verdict"] == "PASS":
        return "PASS"
    return "NOT_RUN"


EXIT_BY_VERDICT = {"PASS": 0, "FAIL": 1, "UNAVAILABLE": 2, "NOT_RUN": 3}


def build_evidence(*, provenance: dict[str, Any], api: dict[str, Any], rls: dict[str, Any],
                   note: str | None = None) -> dict[str, Any]:
    clauses = evaluate_clauses(api.get("outcomes") or {})
    verdict = overall_verdict(clauses, api, rls)
    api_public = {k: v for k, v in api.items() if k != "outcomes"}
    return {
        "schemaVersion": SCHEMA_VERSION,
        "task": "S02-DB",
        "acceptance": "AC-02",
        "acceptanceClaim": False,
        "acceptanceScope": ("measured: API<->PostgreSQL clauses and RLS boundary at one code SHA; "
                            "UNMEASURED: real IdP/CA/DNS/physical Node (U2..U5); browser acceptance "
                            "belongs to the browser lane"),
        "codeSha": provenance.get("commit_sha"),
        "provenance": {
            **{
                key: provenance.get(key)
                for key in ("commit_sha", "branch", "integration_ref", "integration_sha",
                            "integration_check_mode", "working_tree_clean_status",
                            "content_clean_diff", "modified_paths", "interpreter",
                            "runtime_python", "timestamp_kst", "executor", "os_platform")
            },
            # The content hash identifies the collector that ran even when it was
            # still uncommitted (working_tree_clean_status false) at run time.
            "collectorSha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "dirtyTreeAllowed": bool(provenance.get("dirtyTreeAllowed", False)),
        },
        "environment": {
            "database": "disposable PostgreSQL database per pytest session / per collector run, "
                        "created from INV_TEST_ADMIN_DSN (DSN, host, port and password not recorded)",
            "ci": bool(os.environ.get("CI")),
        },
        "apiSuite": api_public,
        "clauses": clauses,
        "rlsBoundary": rls,
        "externalWaits": [{**item, "status": "UNMEASURED", "value": None} for item in EXTERNAL_WAITS],
        "browserAcceptance": {"status": "not_in_scope", "lane": "browser (Gemini/Codex)"},
        "verdict": verdict,
        "note": note,
    }


def render_markdown(evidence: dict[str, Any]) -> str:
    lines = [
        f"# S02-DB AC-02 acceptance evidence — `{(evidence.get('codeSha') or 'nogit')[:12]}`",
        "",
        f"- verdict (measured part): **{evidence['verdict']}** · acceptanceClaim: `false`",
        f"- captured: {evidence['provenance'].get('timestamp_kst')} · executor: {evidence['provenance'].get('executor')}"
        f" · clean tree: {evidence['provenance'].get('working_tree_clean_status')}",
        f"- API suite `{evidence['apiSuite']['suite']}`: status `{evidence['apiSuite']['status']}`,"
        f" exit {evidence['apiSuite']['exitCode']}, counts {evidence['apiSuite'].get('counts')},"
        f" junit sha256 `{(evidence['apiSuite'].get('junitSha256') or '')[:16]}`",
        "",
        "| AC-02 clause | status | cases |",
        "|---|---|---|",
    ]
    for key, clause in evidence["clauses"].items():
        cases = ", ".join(f"{name}={state}" for name, state in clause["cases"].items())
        lines.append(f"| {clause['title']} (`{key}`) | **{clause['status']}** | {cases} |")
    rls = evidence["rlsBoundary"]
    lines += [
        "",
        f"- RLS boundary: **{rls.get('verdict')}** (exit {rls.get('exitCode')}), roles {rls.get('roles')},"
        f" violations {rls.get('violations')}, accepted {rls.get('accepted')}, unmeasured {rls.get('unmeasured')}"
        f" → `{rls.get('evidenceJson')}`",
    ]
    seed = rls.get("auditSeed")
    if seed:
        lines.append(f"- audit seed before measuring: {seed['tenants']} tenants x {seed['rowsPerTenant']} rows"
                     f" in `{seed['table']}` as `{seed['role']}`, cross-tenant write refused:"
                     f" {seed['crossTenantWriteRefused']}")
    if rls.get("reason"):
        lines.append(f"- RLS lane reason: {rls['reason']}")
    if rls.get("cleanupError"):
        lines.append(f"- RLS lane cleanup (recorded separately from the measurement): {rls['cleanupError']}")
    for key in ("rawDigestError", "stagingCleanupError"):
        if rls.get(key):
            lines.append(f"- RLS lane diagnostic (recorded separately from the measurement): {rls[key]}")
    if rls.get("publicationError"):
        lines.append(f"- RLS artifact publication failed: {rls['publicationError']}; nothing was published")
    for item in rls.get("withheld") or []:
        lines.append(f"- RLS artifact withheld (not published): `{item['artifact']}` ({item['reason']})")
    lines += [
        "",
        "| external wait | status | value |",
        "|---|---|---|",
    ]
    for item in evidence["externalWaits"]:
        lines.append(f"| {item['id']} {item['item']} ({item['owner']}) | UNMEASURED | — |")
    lines += ["", f"- browser acceptance: `{evidence['browserAcceptance']['status']}`"
                  f" ({evidence['browserAcceptance']['lane']})"]
    if evidence.get("note"):
        lines += ["", f"- note: {evidence['note']}"]
    return "\n".join(lines) + "\n"


_REDACTIONS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\binv_rls_[0-9a-f]{32}\b"), "inv_rls_<redacted>"),
    (re.compile(r"\binv_backend_test_[0-9a-f]{32}\b"), "inv_backend_test_<redacted>"),
    (re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"),
     "<uuid:redacted>"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}:\d{2,5}\b"), "<host:port:redacted>"),
]


def redact_text(text: str) -> str:
    """Replace ephemeral identifiers (disposable DB names, UUIDs, IPv4:port) by placeholders."""
    for pattern, placeholder in _REDACTIONS:
        text = pattern.sub(placeholder, text)
    return text


def assert_redacted(text: str) -> None:
    """Refuse to write evidence that still carries an ephemeral identifier."""
    for pattern, placeholder in _REDACTIONS:
        if pattern.search(text):
            raise ValueError(f"evidence would embed an unredacted identifier ({placeholder})")


def publish_rls_artifacts(stage_dir: Path, out_dir: Path, label: str) -> dict[str, Any]:
    """Publish sanitized copies of the RLS collector's JSON/Markdown from ``stage_dir`` into ``out_dir``.

    The collector writes into a private staging directory outside the publication directory, so
    a raw artifact never sits at a publishable name (Codex review a92a9b33).  Each artifact is
    validated on its own: identifiers become placeholders, configured credential values become
    ``<credential:redacted>``, the JSON must still parse, and the final text must pass both the
    identifier check and the configured-secret check.  Only then is the sanitized text written to
    ``out_dir``.  An artifact that fails any step is not published; it is listed under ``withheld``
    with the error type, and its raw form stays in the staging directory, which the caller removes.
    """
    result: dict[str, Any] = {"redacted": False}
    withheld: list[dict[str, Any]] = []
    for suffix in (".json", ".md"):
        name = f"{label}{suffix}"
        try:
            staged = _child(stage_dir.resolve(), name)
            published = _child(out_dir.resolve(), name)
        except StagingError as error:
            withheld.append({"artifact": name, "reason": type(error).__name__, "published": False})
            continue
        if not staged.is_file():
            continue
        try:
            text = sanitize_text(staged.read_text(encoding="utf-8"))
            if suffix == ".json":
                document = json.loads(text)  # placeholders never break the document
                cleaned = _redact_secrets_in_json(document)
                if cleaned != document:
                    # A credential inside a JSON string can be escaped in the text; redact the values.
                    text = json.dumps(cleaned, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
                    json.loads(text)
            assert_redacted(text)
            assert_no_secrets(text)
        except Exception as error:  # noqa: BLE001 - the content is not echoed
            withheld.append({"artifact": staged.name, "reason": type(error).__name__, "published": False})
            continue
        try:
            published.write_text(text, encoding="utf-8")
        except Exception as error:  # noqa: BLE001 - only sanitized text could have been written
            withheld.append({"artifact": staged.name, "reason": type(error).__name__, "published": False})
            try:
                published.unlink(missing_ok=True)  # a partial sanitized copy is not evidence either
            except OSError:
                pass
            continue
        result["redacted"] = True
        if suffix == ".json":
            result["jsonSha256"] = hashlib.sha256(published.read_bytes()).hexdigest()
    if withheld:
        result["withheld"] = withheld
    return result


#: A label is a plain file stem: it names files, never directories (Codex review 030afb1b).
LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}")
STAGING_PREFIX = "s02-rls-stage-"


class StagingError(ValueError):
    """The staging or publication layout is unsafe; the message never carries a path."""


def validate_label(label: str) -> str:
    if not LABEL_RE.fullmatch(label) or ".." in label:
        raise StagingError("the label must be a plain file stem of letters, digits, '.', '_' or '-'")
    return label


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _disjoint(stage: Path, out_root: Path) -> bool:
    return not _inside(stage, out_root) and not _inside(out_root, stage)


def _child(root: Path, name: str) -> Path:
    """``root / name`` only when it resolves to a direct child of ``root``."""
    path = (root / name).resolve()
    if path.parent != root:
        raise StagingError("an artifact name does not resolve inside its directory")
    return path


def make_staging(out_dir: Path, label: str) -> Path:
    """A fresh, verified private staging directory for the RLS collector's raw output.

    It is created in the system temporary directory; when that lies inside the publication
    directory, a fresh directory beside the publication root is used instead.  Before it is
    returned: the label is a plain file stem, both child names resolve directly inside staging and
    inside the publication root, and the two directories are disjoint after resolving links.
    A rejected candidate is removed only if it is the empty directory just created here.
    """
    validate_label(label)
    out_root = out_dir.resolve()
    for parent in (None, out_root.parent):
        made = Path(tempfile.mkdtemp(prefix=STAGING_PREFIX, dir=None if parent is None else str(parent)))
        stage = made.resolve()
        if not _disjoint(stage, out_root):
            os.rmdir(stage)  # empty: created on the line above, nothing else has used it
            continue
        try:
            for name in (f"{label}.json", f"{label}.md"):
                _child(stage, name)
                _child(out_root, name)
        except StagingError:
            _discard_empty_candidate(made, stage, out_root)
            raise
        return stage
    raise StagingError("no staging directory disjoint from the publication directory was available")


def _discard_empty_candidate(made: Path, stage: Path, out_root: Path) -> None:
    """Remove a staging candidate this invocation just created, only while it is still empty.

    Ownership and containment are confirmed first: the resolved path is the prefixed directory the
    temporary-directory call returned (not a link to somewhere else), a direct child of the
    directory it was created in, and disjoint from the publication root.  Removal is the
    non-recursive ``os.rmdir``, so a directory that is no longer empty is left in place; the
    caller's refusal stands either way.
    """
    try:
        owned = (
            stage.name.startswith(STAGING_PREFIX)
            and stage.name == made.name
            and stage.parent == made.parent.resolve()
            and not made.is_symlink()
            and stage.is_dir()
            and _disjoint(stage, out_root)
        )
        if owned:
            os.rmdir(stage)
    except OSError:
        pass


def _remove_staging(stage_dir: Path, out_dir: Path) -> str | None:
    """Remove the private staging directory, read-only files included; the error type or None.

    The layout is checked again first: a directory that is not a verified staging directory
    disjoint from the publication root is never deleted.
    """
    import shutil
    import stat

    stage = stage_dir.resolve()
    if not stage.name.startswith(STAGING_PREFIX) or not _disjoint(stage, out_dir.resolve()):
        return "StagingContainmentError"

    def _retry(func, path, *_):  # read-only files (Windows) are made writable once, then retried
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        func(path)

    try:
        if sys.version_info >= (3, 12):
            shutil.rmtree(stage_dir, onexc=_retry)
        else:  # pragma: no cover - the supported interpreters are 3.12 and 3.14
            shutil.rmtree(stage_dir, onerror=_retry)
    except Exception as error:  # noqa: BLE001
        return type(error).__name__
    return None


SECRET_ENV_KEYS = ("INV_TEST_ADMIN_DSN", "INV_AUDIT_DSN", "INV_DATABASE_URL", "INV_TEST_DATABASE_URL")
CREDENTIAL_PLACEHOLDER = "<credential:redacted>"


def _dsn_passwords(dsn: str) -> set[str]:
    """Every form the DSN's password can take in text: decoded, as written in the URI, re-encoded.

    A URI may carry a percent-encoded password (``p%40ss``) while libpq reports the decoded one
    (``p@ss``); evidence can contain either, so both -- and the canonical re-encodings -- are
    secrets (Codex review 030afb1b).
    """
    from urllib.parse import quote, unquote

    from psycopg.conninfo import conninfo_to_dict

    forms: set[str] = set()
    try:
        decoded = conninfo_to_dict(dsn).get("password")
    except Exception:
        decoded = None
    if decoded:
        forms.add(decoded)
    match = re.search(r"://[^:/@]+:([^@]+)@", dsn)
    if match:
        written = match.group(1)
        forms.update({written, unquote(written)})
    for value in list(forms):
        forms.update({quote(value, safe=""), quote(value)})
    return {value for value in forms if value}


def configured_secrets() -> list[tuple[str, str, str]]:
    """``(env key, kind, value)`` for every configured DSN and every form of its password, longest first."""
    found: list[tuple[str, str, str]] = []
    for key in SECRET_ENV_KEYS:
        dsn = os.environ.get(key)
        if not dsn:
            continue
        found.append((key, "dsn", dsn))
        found.extend((key, "password", value) for value in sorted(_dsn_passwords(dsn)))
    return sorted(found, key=lambda item: len(item[2]), reverse=True)


def redact_secrets(text: str) -> str:
    """Replace every configured DSN and DSN password in ``text`` by a placeholder."""
    for _key, _kind, value in configured_secrets():
        text = text.replace(value, CREDENTIAL_PLACEHOLDER)
    return text


def sanitize_text(text: str) -> str:
    """Credentials first, then ephemeral identifiers.

    The order matters: identifier substitution rewrites ``IPv4:port`` and UUIDs, which can change a
    configured URI so that the exact-DSN match no longer finds it.  Removing credentials first means
    nothing a later substitution does can hide them (Codex review 030afb1b).
    """
    return redact_text(redact_secrets(text))


def _redact_secrets_in_json(value: Any) -> Any:
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, list):
        return [_redact_secrets_in_json(item) for item in value]
    if isinstance(value, dict):
        return {redact_secrets(k): _redact_secrets_in_json(v) for k, v in value.items()}
    return value


def assert_no_secrets(text: str) -> None:
    """Refuse to write evidence that embeds a DSN or a password from the environment."""
    for key, kind, value in configured_secrets():
        if value in text:
            raise ValueError(f"evidence would embed {key}" if kind == "dsn"
                             else f"evidence would embed the password of {key}")


def write_evidence(evidence: dict[str, Any], out_dir: Path, label: str) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    json_text = json.dumps(evidence, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    md_text = render_markdown(evidence)
    for text in (json_text, md_text):
        assert_no_secrets(text)
        assert_redacted(text)
    json_path, md_path = out_dir / f"{label}.json", out_dir / f"{label}.md"
    json_path.write_text(json_text, encoding="utf-8")
    md_path.write_text(md_text, encoding="utf-8")
    return json_path, md_path


def existing_outputs(out_dir: Path, label: str, extra: tuple[str, ...] = ()) -> list[Path]:
    """Outputs that already exist for this label; they are never deleted or overwritten."""
    names = [f"{label}.json", f"{label}.md", *extra]
    return [out_dir / name for name in names if (out_dir / name).exists()]


def collect_provenance_at_repo_root(executor: str | None) -> dict[str, Any]:
    """Provenance must describe the repository, not whatever cwd the caller happened to use."""
    previous = os.getcwd()
    os.chdir(REPO_ROOT)
    try:
        return collect_provenance(executor=executor)
    finally:
        os.chdir(previous)


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    result.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    result.add_argument("--label", default=None, help="file stem (default: s02-acceptance-<sha12>-<utc timestamp>)")
    result.add_argument("--allow-dirty-tree", action="store_true",
                        help="explicit opt-out: run on a dirty working tree (recorded in provenance); "
                             "by default a dirty tree is refused because the evidence would not be reachable")
    result.add_argument("--executor", default=os.environ.get("INV_S02_EXECUTOR") or "Claude")
    result.add_argument("--note", default=None, help="free-text run condition recorded in the evidence")
    result.add_argument("--junit-dir", type=Path, default=REPO_ROOT / ".work" / "s02-acceptance",
                        help="private directory for the raw JUnit (never committed)")
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    provenance = collect_provenance_at_repo_root(args.executor)
    provenance["dirtyTreeAllowed"] = bool(args.allow_dirty_tree)
    sha12 = (provenance.get("commit_sha") or "nogit")[:12]
    label = args.label or f"s02-acceptance-{sha12}-{dt.datetime.now(dt.timezone.utc):%Y%m%dT%H%M%SZ}"
    out_dir = args.out_dir
    try:
        validate_label(label)
        validate_label(f"{label}-rls")
    except StagingError as error:
        print(f"refusing the label: {error}", file=sys.stderr)
        return 2
    if existing := existing_outputs(out_dir, label, (f"{label}-rls.json", f"{label}-rls.md")):
        print(f"refusing to overwrite existing evidence: {[p.name for p in existing]}", file=sys.stderr)
        return 2
    if not provenance.get("working_tree_clean_status") and not args.allow_dirty_tree:
        print("working tree is not clean; evidence must come from a committed, reachable head "
              "(pass --allow-dirty-tree to record an explicit opt-out)", file=sys.stderr)
        return 2
    if not os.environ.get("INV_TEST_ADMIN_DSN"):
        print("INV_TEST_ADMIN_DSN is required (disposable PostgreSQL); nothing measured", file=sys.stderr)
        return 2
    api = run_api_suite(args.junit_dir / f"{label}-api.xml")
    rls = run_rls_collector(out_dir, f"{label}-rls")
    note = sanitize_text(args.note) if args.note else None  # free text: placeholders only, see docstring
    evidence = build_evidence(provenance=provenance, api=api, rls=rls, note=note)
    try:
        json_path, md_path = write_evidence(evidence, out_dir, label)
    except ValueError as error:
        print(f"refused to write evidence: {error}", file=sys.stderr)
        return 2
    print(json.dumps({
        "verdict": evidence["verdict"],
        "clauses": {k: v["status"] for k, v in evidence["clauses"].items()},
        "rls": rls.get("verdict"),
        "json": str(json_path),
        "markdown": str(md_path),
    }, ensure_ascii=False))
    return EXIT_BY_VERDICT[evidence["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
