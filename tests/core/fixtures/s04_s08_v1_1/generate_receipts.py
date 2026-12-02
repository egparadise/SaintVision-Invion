"""Regenerate S04/S08 receipts with every writer of the current schema.

``receipts.json`` holds receipts written by ``build_evidence`` of
tools/collect_s04_s08_operational_evidence.py exactly as it stood at each
revision that emits schema ``s04-s08-operational-evidence:1.1`` under criteria
1.3.1 (3434ba25 through 19c095c7).  Each receipt was accepted by its own
writer's ``validate_evidence`` before being stored.  Earlier writers
(0d37a610..6e2039c2) bind schema 1 or criteria 1.3.0, which the current
validator already refuses for that reason alone.

Every writer runs against tools/operational_evidence.py as it stood at that
writer's revision; the generator refuses to run if that differs from the
working copy, because the shared module is imported from the repository.

Offline only: the inputs are disposable reader-shaped summaries; no database is
read.  Run from the repository root:

    python tests/core/fixtures/s04_s08_v1_1/generate_receipts.py
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import types

WRITERS = (
    "3434ba251560dce9c2192bc9ccf3554c819e3e56",
    "a98b520845b486030358814a5eb78ca1aaf9fcea",
    "a4cca755c7edb2d8dd30c8755ee9a7772b6b727e",
    "75939b99698c963c187a772abd0691e8fa58afc2",
    "19c095c7c6d967dfc52efaea5aeaa1a8463fc87a",
)
SOURCE = "tools/collect_s04_s08_operational_evidence.py"
SHARED = "tools/operational_evidence.py"
ROOT = Path(__file__).resolve().parents[4]
OUT = Path(__file__).with_name("receipts.json")
DIGEST = "a" * 64


def _c1(**changes):
    summary = {
        "attempt_count": 1,
        "valid_count": 1,
        "violation_count": 0,
        "no_approved_before_attempt": 0,
        "approval_expired": 0,
        "approval_digest_mismatch": 0,
        "cancelled_before_attempt": 0,
    }
    summary.update(changes)
    return summary


#: name -> (database changes, DSN environment), covering both measured rows.
CASES = {
    "c1-clean": ({}, "INV_AUDIT_DSN"),
    "c1-violation": (
        {"c1": _c1(valid_count=0, violation_count=1, approval_expired=1)},
        "INV_AUDIT_DSN",
    ),
    "c1-empty": ({"c1": _c1(attempt_count=0, valid_count=0)}, "INV_AUDIT_DSN"),
    "outbox-failed": (
        {"outbox": {"event_count": 10, "published_count": 8, "failed_count": 2}},
        "INV_AUDIT_DSN",
    ),
    "outbox-clean-window": (
        {
            "outbox": {"event_count": 120, "published_count": 120},
            "windowStartedAt": "2026-09-28T00:00:00Z",
        },
        "INV_AUDIT_DSN",
    ),
    "test-dsn-no-migration-head": ({"migrationHead": None}, "INV_TEST_DATABASE_URL"),
    # Appended after the first 30 receipts: the windowed failure the reader
    # actually writes.  "outbox-failed" above carries outbox counts with a null
    # window, which ``collect_database`` never produces; the current validator
    # refuses it (see test_windowless_outbox_receipts_are_refused).
    "outbox-failed-window": (
        {
            "outbox": {"event_count": 10, "published_count": 8, "failed_count": 2},
            "windowStartedAt": "2026-09-28T00:00:00Z",
        },
        "INV_AUDIT_DSN",
    ),
}


def _database(changes):
    changes = dict(changes)
    identity = {
        "databaseIdentitySha256": DIGEST,
        "databaseNameSha256": "b" * 64,
        "systemIdentifierObserved": True,
        "databaseOid": "16384",
        "serverVersionNum": "160004",
        "migrationHead": "0055_example",
        "transactionIsolation": "repeatable read",
        "transactionReadOnly": "on",
        "snapshotSha256": "c" * 64,
        "observedAt": "2026-09-29T00:00:00Z",
    }
    if "migrationHead" in changes:
        identity["migrationHead"] = changes.pop("migrationHead")
    database = {
        "identity": identity,
        "sourceStartedAt": "2026-09-29T00:00:00Z",
        "sourceFinishedAt": "2026-09-29T00:00:01Z",
        "windowStartedAt": None,
        "c1": _c1(),
        "outbox": None,
    }
    database.update(changes)
    return database


def _show(revision, path):
    return subprocess.run(
        ["git", "show", f"{revision}:{path}"], cwd=ROOT, capture_output=True, check=True
    ).stdout


def _load(revision):
    if _show(revision, SHARED) != (ROOT / SHARED).read_bytes():
        raise SystemExit(f"{SHARED} at {revision[:8]} differs from the working copy")
    source = _show(revision, SOURCE)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    path = Path(tempfile.mkdtemp()) / f"collect_s04_s08_{revision[:8]}.py"
    path.write_bytes(source)
    module = types.ModuleType(f"_s04_s08_collector_{revision[:8]}")
    module.__file__ = str(path)
    exec(compile(source, str(path), "exec"), module.__dict__)
    return module, hashlib.sha256(source).hexdigest()


def main() -> int:
    writers = []
    receipts = []
    for revision in WRITERS:
        writer, source_sha = _load(revision)
        writers.append({"revision": revision, "writerSha256": source_sha})
        for name, (changes, source_env) in CASES.items():
            evidence = writer.build_evidence(
                database=_database(changes),
                provenance={
                    "commit_sha": revision,
                    "branch": "disposable-v1.1-receipt",
                    "working_tree_clean_status": True,
                    "content_clean_diff": True,
                    "executor": "Claude",
                },
                source_env=source_env,
            )
            writer.validate_evidence(evidence)  # the writer's own acceptance
            receipts.append(
                {"name": name, "writerRevision": revision, "inputs": changes, "evidence": evidence}
            )
    document = {
        "generator": "tests/core/fixtures/s04_s08_v1_1/generate_receipts.py",
        "writerPath": SOURCE,
        "writers": writers,
        "acceptedBy": "each writer revision's own validate_evidence",
        "receipts": receipts,
    }
    OUT.write_bytes((json.dumps(document, indent=2, sort_keys=True) + "\n").encode())
    print(f"{len(receipts)} receipts written to {OUT.relative_to(ROOT).as_posix()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
