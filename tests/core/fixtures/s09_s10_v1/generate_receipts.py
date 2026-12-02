"""Regenerate the version-1 S09/S10 receipts with the original writer.

The receipts in ``receipts_63123265.json`` were written by ``build_evidence``
of tools/collect_s09_s10_operational_evidence.py exactly as it stood at
63123265 (schema ``s09-s10-operational-evidence:1``), and each was accepted by
that revision's own ``validate_evidence`` before being stored.  The current
collector must keep accepting every one of them unchanged.

Offline only: the inputs are disposable reader-shaped summaries; no database is
read.  Run from the repository root:

    python tests/core/fixtures/s09_s10_v1/generate_receipts.py
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import types

BASE = "63123265405fdb2f3226222c2c637a0d2b4f4a3b"
SOURCE = "tools/collect_s09_s10_operational_evidence.py"
ROOT = Path(__file__).resolve().parents[4]
OUT = Path(__file__).with_name("receipts_63123265.json")
SEED = "s09-o2-context-reproducibility-v1"
DIGEST = "a" * 64


def _grantees_sha256(*names):
    """The 0054 reader's grantee digest: sorted names joined by NUL, sha256."""
    return hashlib.sha256("\0".join(sorted(names)).encode("utf-8")).hexdigest()


#: Migration 0054 grants UPDATE to inv_app only; this is the expected digest an
#: actual reader records.
DECLARED = _grantees_sha256("inv_app")

ENFORCEMENT_PASS = {
    "checkPresent": True,
    "checkMatchesExpected": True,
    "checkValidated": True,
    "fkPresent": True,
    "fkMatchesExpected": True,
    "fkValidated": True,
    "fkShapeElementCount": 10,
    "nonOwnerUpdateGrantCount": 1,
    "updateGranteesSha256": DECLARED,
    "expectedUpdateGranteesSha256": DECLARED,
    "updateGranteesMatchExpected": True,
    "publicUpdateGrant": False,
}


def _context(sampled, verified, mismatched=0, errored=0, seed=SEED):
    summary = {
        "sampled": sampled,
        "verified": verified,
        "mismatched": mismatched,
        "errored": errored,
        "sampleOrder": "md5(seed || bundle_id)",
    }
    if seed is not None:
        summary["sampleSeed"] = seed
    return summary


def _reverse(sampled, matched, mismatched=0, excluded=0):
    return {
        "sampled": sampled,
        "matched": matched,
        "mismatched": mismatched,
        "excludedTruncated": excluded,
    }


def _freshness(verified, stale=0, unmatched=0, max_age=86_400):
    return {
        "verifiedRows": verified,
        "staleRows": stale,
        "unmatchedRows": unmatched,
        "maxAgeSeconds": max_age,
    }


#: name -> reader-shaped inputs, one changed observation per receipt.
CASES = {
    "nothing-read": {},
    "o2-hash-mismatch": {"context": _context(20, 19, mismatched=1)},
    "o2-rebuild-error": {"context": _context(40, 39, errored=1)},
    "o2-accounting": {"context": _context(40, 10)},
    "o2-below-minimum": {"context": _context(19, 19)},
    "o2-empty-sample": {"context": _context(0, 0)},
    "o2-no-seed": {"context": _context(20, 20, seed=None)},
    "o2-chosen-seed": {"context": _context(20, 20, seed="chosen")},
    "o2-pass": {"context": _context(20, 20)},
    "o6-below-minimum-one": {"reverse": _reverse(1, 1)},
    "o6-empty": {"reverse": _reverse(0, 0)},
    "o6-mismatch": {"reverse": _reverse(100, 99, mismatched=1, excluded=3)},
    "o6-accounting": {"reverse": _reverse(40, 10)},
    "o6-pass": {"reverse": _reverse(30, 30, excluded=12)},
    "o11-pass": {"enforcement": ENFORCEMENT_PASS},
    "o11-check-missing": {
        "enforcement": {
            **ENFORCEMENT_PASS,
            "checkPresent": False,
            "checkMatchesExpected": False,
            "checkValidated": None,
        }
    },
    "o11-fk-not-validated": {
        "enforcement": {**ENFORCEMENT_PASS, "fkMatchesExpected": False, "fkValidated": False}
    },
    "o11-public-grant": {
        "enforcement": {
            **ENFORCEMENT_PASS,
            "nonOwnerUpdateGrantCount": 2,
            "updateGranteesSha256": _grantees_sha256("PUBLIC", "inv_app"),
            "updateGranteesMatchExpected": False,
            "publicUpdateGrant": True,
        }
    },
    "o11-wrong-grantee": {
        "enforcement": {
            **ENFORCEMENT_PASS,
            "updateGranteesSha256": _grantees_sha256("different_role"),
            "updateGranteesMatchExpected": False,
        }
    },
    "o14-pass": {"freshness": _freshness(3)},
    "o14-stale": {"freshness": _freshness(5, stale=1)},
    "o14-unmatched": {"freshness": _freshness(5, unmatched=2)},
    "o14-empty": {"freshness": _freshness(0)},
    "o14-no-bound": {"freshness": _freshness(5, max_age=None)},
    # Summaries that omit reader count fields.  The v1 writer read an absent
    # count as zero, so these receipts exist and serialize exactly like their
    # explicit-zero counterparts; the current writer refuses to build them.
    "o2-counts-omitted": {"context": {"sampleSeed": SEED}},
    "o2-failures-omitted": {"context": {"sampled": 20, "verified": 20, "sampleSeed": SEED}},
    "o6-counts-omitted": {"reverse": {}},
    "o6-excluded-omitted": {"reverse": {"sampled": 30, "matched": 30, "mismatched": 0}},
    "o14-counts-omitted": {"freshness": {"maxAgeSeconds": 86_400}},
    "o14-stale-omitted": {"freshness": {"verifiedRows": 3, "maxAgeSeconds": 86_400}},
}

#: The count fields each reader returns on every read; written out here, not
#: imported from the collector under test.
READER_COUNTS = {
    "context": ("sampled", "verified", "mismatched", "errored"),
    "reverse": ("sampled", "matched", "mismatched", "excludedTruncated"),
    "freshness": ("verifiedRows", "staleRows", "unmatchedRows"),
}


def _reader_counts_complete(changes):
    return all(
        changes[source] is None or all(name in changes[source] for name in fields)
        for source, fields in READER_COUNTS.items()
        if source in changes
    )


def _database(changes):
    database = {
        "identity": {
            "databaseIdentitySha256": DIGEST,
            "databaseNameSha256": "b" * 64,
            "systemIdentifierObserved": True,
            "databaseOid": "16384",
            "serverVersionNum": "160004",
            "migrationHead": "0054_model_version_measurements",
            "transactionIsolation": "repeatable read",
            "transactionReadOnly": "on",
            "snapshotSha256": "c" * 64,
            "observedAt": "2026-09-29T00:00:00Z",
        },
        "sourceStartedAt": "2026-09-29T00:00:00Z",
        "sourceFinishedAt": "2026-09-29T00:00:05Z",
        "context": None,
        "reverse": None,
        "enforcement": None,
        "freshness": None,
    }
    database.update(changes)
    return database


def _load_base():
    source = subprocess.run(
        ["git", "show", f"{BASE}:{SOURCE}"], cwd=ROOT, capture_output=True, check=True
    ).stdout
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    directory = Path(tempfile.mkdtemp())
    path = directory / "collect_s09_s10_operational_evidence_v1.py"
    path.write_bytes(source)
    module = types.ModuleType("_s09_s10_collector_v1")
    module.__file__ = str(path)
    exec(compile(source, str(path), "exec"), module.__dict__)
    return module, hashlib.sha256(source).hexdigest()


def main() -> int:
    base, source_sha = _load_base()
    receipts = []
    for name, changes in CASES.items():
        evidence = base.build_evidence(
            database=_database(changes),
            provenance={
                "commit_sha": BASE,
                "branch": "disposable-v1-receipt",
                "working_tree_clean_status": True,
                "content_clean_diff": True,
                "executor": "Claude",
            },
            source_env="INV_AUDIT_DSN",
        )
        base.validate_evidence(evidence)  # the writer's own acceptance
        receipts.append(
            {
                "name": name,
                "inputs": changes,
                "readerCountsComplete": _reader_counts_complete(changes),
                "evidence": evidence,
            }
        )
    document = {
        "generator": "tests/core/fixtures/s09_s10_v1/generate_receipts.py",
        "writerRevision": BASE,
        "writerPath": SOURCE,
        "writerSha256": source_sha,
        "acceptedBy": f"{BASE}:{SOURCE}::validate_evidence",
        "receipts": receipts,
    }
    OUT.write_bytes((json.dumps(document, indent=2, sort_keys=True) + "\n").encode())
    print(f"{len(receipts)} receipts written to {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
