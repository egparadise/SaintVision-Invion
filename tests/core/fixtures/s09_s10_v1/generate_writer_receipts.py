"""Regenerate S09/S10 receipts with every writer of schema version 1.

``receipts_writers.json`` holds receipts written by ``build_evidence`` of
tools/collect_s09_s10_operational_evidence.py exactly as it stood at each
revision that wrote ``s09-s10-operational-evidence:1`` (c92f1471 through
4308cc50).  Writers differ in how they bind the O2 seed and O14 bound:
c92f1471 hashes no seed, and c517a4c7 through 5f1a2cd1 omit the seed from
failure and below-minimum records while still hashing it.  A receipt is kept
only if its own writer's ``validate_evidence`` accepted it (inside
``build_evidence``) and the 4308cc50 validator accepted it too, which is the
compatibility baseline the input-binding check must preserve.

Every writer imports tools/operational_evidence.py from the working copy; the
generator refuses to run if that module differs from the writer's revision.
Offline only: the inputs are disposable reader-shaped summaries; no database is
read.  Run from the repository root:

    python tests/core/fixtures/s09_s10_v1/generate_writer_receipts.py
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types

WRITERS = (
    "c92f1471602db0b4a54051f228fe592583a7ece2",
    "c517a4c7249b61624b37a37bd36b8eef8460c599",
    "14b133f8982479120096f65169f45b645711fd27",
    "5f1a2cd147cc355a68978032f0da7543938b5235",
    "65f330a896fa6bad94ef09c19c494370f8c6bf3e",
    "2c2e4aedff4b308656f647297f1d07ff040702e2",
    "d1f54bb8c00a76208a6a21bb82b424b75f4eed0a",
    "13c9069ac681571f7ec6e6aa4de578f5b937132a",
    "896d4d814b28c5e44a96a8a325dfda0dec9681f5",
    "4308cc5072381f324b58e46af5989e109636df28",
)
BASELINE = "4308cc5072381f324b58e46af5989e109636df28"
SOURCE = "tools/collect_s09_s10_operational_evidence.py"
SHARED = "tools/operational_evidence.py"
MIGRATION = "migrations/versions/0054_model_version_measurements.py"
ROOT = Path(__file__).resolve().parents[4]
OUT = Path(__file__).with_name("receipts_writers.json")


def _cases():
    spec = importlib.util.spec_from_file_location(
        "_s09_s10_v1_cases", Path(__file__).with_name("generate_receipts.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    names = (
        "nothing-read",
        "o2-no-seed",
        "o2-hash-mismatch",
        "o2-below-minimum",
        "o2-chosen-seed",
        "o14-no-bound",
        "o14-stale",
    )
    cases = {name: module.CASES[name] for name in names}
    cases["all-read"] = {
        "context": module._context(20, 20),
        "reverse": module._reverse(30, 30, excluded=2),
        "enforcement": module.ENFORCEMENT_PASS,
        "freshness": module._freshness(3),
    }
    return cases, module._database


def _show(revision, path):
    return subprocess.run(
        ["git", "show", f"{revision}:{path}"], cwd=ROOT, capture_output=True, check=True
    ).stdout


def _load(revision, tree):
    # Later writers read migration 0054 relative to their own file, so each runs
    # from a scratch tree that carries that migration at the same relative path.
    if _show(revision, SHARED) != (ROOT / SHARED).read_bytes():
        raise SystemExit(f"{SHARED} at {revision[:8]} differs from the working copy")
    source = _show(revision, SOURCE)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    path = tree / "tools" / f"collect_s09_s10_{revision[:8]}.py"
    path.write_bytes(source)
    module = types.ModuleType(f"_s09_s10_collector_{revision[:8]}")
    module.__file__ = str(path)
    exec(compile(source, str(path), "exec"), module.__dict__)
    return module, hashlib.sha256(source).hexdigest()


def main() -> int:
    cases, database = _cases()
    tree = Path(tempfile.mkdtemp())
    (tree / "tools").mkdir()
    (tree / MIGRATION).parent.mkdir(parents=True)
    shutil.copyfile(ROOT / MIGRATION, tree / MIGRATION)
    baseline, _ = _load(BASELINE, tree)
    writers, receipts, skipped = [], [], []
    for revision in WRITERS:
        writer, source_sha = _load(revision, tree)
        writers.append({"revision": revision, "writerSha256": source_sha})
        for name, changes in cases.items():
            try:
                evidence = writer.build_evidence(
                    database=database(changes),
                    provenance={
                        "commit_sha": revision,
                        "branch": "disposable-v1-writer-receipt",
                        "working_tree_clean_status": True,
                        "content_clean_diff": True,
                        "executor": "Claude",
                    },
                    source_env="INV_AUDIT_DSN",
                )
                baseline.validate_evidence(evidence)
            except ValueError as error:
                skipped.append({"writerRevision": revision, "name": name, "why": str(error)})
                continue
            receipts.append(
                {"name": name, "writerRevision": revision, "inputs": changes, "evidence": evidence}
            )
    document = {
        "generator": "tests/core/fixtures/s09_s10_v1/generate_writer_receipts.py",
        "writerPath": SOURCE,
        "writers": writers,
        "acceptedBy": f"each writer's own validate_evidence and {BASELINE[:8]}'s",
        "skipped": skipped,
        "receipts": receipts,
    }
    OUT.write_bytes((json.dumps(document, indent=1, sort_keys=True) + "\n").encode())
    print(f"{len(receipts)} receipts ({len(skipped)} skipped) written to {OUT.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
