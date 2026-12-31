"""Public synthetic observation only. Never import this as field acceptance."""
import hashlib
import json
import os
import subprocess
from pathlib import Path
from xml.etree import ElementTree

CASES = (
    "test_initializes_browser_compatible_chain_with_separated_passphrases",
    "test_https_cannot_be_created_with_an_online_root",
    "test_issues_exact_cp_dns_and_private_ip_without_printing_key",
    "test_revocation_registry_and_crl_bind_the_issued_certificate",
    "test_rejects_a_certificate_from_another_issuer",
    "test_cli_accepts_root_password_after_init_subcommand",
    "test_node_and_https_cas_do_not_recognise_each_other",
    "test_observe_logs_only_counts_and_retries_failures[lan]",
    "test_observe_logs_only_counts_and_retries_failures[worker]",
    "test_continuous_cli_excludes_second_observer_and_releases",
    "test_prepare_verify_roundtrip_uses_real_psql_variable_semantics",
)
FILES = (
    ".github/workflows/card150-synthetic.yml",
    "tools/lan_pilot.py", "tools/intranet_pki.py", "tools/lan_pki.py",
    "deploy/lan/prepare-pilot-database.sh", "deploy/lan/verify-pilot-database.sh",
    "services/control-plane/src/inv/observer_release.py",
    "services/control-plane/src/inv/observer_worker.py",
    "tests/test_intranet_pki.py", "tests/card150_rehearsal.py", "tools/card150_synthetic.py",
    "tests/test_lan_pilot_multinode.py", "tests/test_intranet_pki_crl.py",
    "tests/integration/test_lan_pilot_database_real_pg.py",
)
LIMITS = [
    "historical operator state and stopped databases",
    "physical workers, network reachability, real snapshots and fifth-worker readiness",
    "deployed TLS chains, client trust and CRL distribution",
    "remote image build and installed agent identity",
    "real heartbeat, disconnection and 24-hour observation",
]


def binding(revision, path):
    oid = subprocess.check_output(["git", "rev-parse", f"{revision}:{path}"], text=True).strip()
    data = subprocess.check_output(["git", "cat-file", "blob", oid])
    return {"blob": oid, "sha256": hashlib.sha256(data).hexdigest()}


def record(revision, run_id):
    return {
        "schema": "card150-synthetic-v1", "scope": "github-disposable-linux-pg16",
        "fieldObservation": "historical-only", "currentFieldVerification": "unverified",
        "fieldAcceptance": False, "notReproduced": LIMITS,
        "observerInput": "simulated-results-and-clock", "lock": "postgres-advisory",
        "runId": run_id, "commit": revision, "passedCases": sorted(CASES),
        "inputs": {p: binding(revision, p) for p in FILES},
    }


if __name__ == "__main__":
    root = ElementTree.parse("card150.xml")
    cases = list(root.iter("testcase"))
    if sorted(c.get("name") for c in cases) != sorted(CASES) or any(
        c.find(tag) is not None for c in cases for tag in ("failure", "error", "skipped")
    ):
        raise SystemExit("Incomplete Card150 synthetic rehearsal")
    result = record(os.environ["GITHUB_SHA"], int(os.environ["GITHUB_RUN_ID"]))
    Path("card150-synthetic.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
