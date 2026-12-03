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

c517a4c7 also accepted ``--o2-seed`` with any string.  Its custom-seed receipts
are written twice: by ``build_evidence`` from reader-shaped inputs, and by that
revision's own ``main`` with its own ``read_context_reproducibility`` reading a
stub connection that returns no bundles (the database and provenance are the
only stubs).  ``originalO2Seed`` records the seed that run was given.  The
same ``main`` is also run with ``--o2-seed=``: its evaluator turns the empty
seed into the seed-not-recorded failure (exit 1).

Every writer imports tools/operational_evidence.py from the working copy; the
generator refuses to run if that module differs from the writer's revision.
Offline only: the inputs are disposable reader-shaped summaries; no database is
read.  Run from the repository root:

    python tests/core/fixtures/s09_s10_v1/generate_writer_receipts.py
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
from unittest import mock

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
    custom = "legitimate-sample-123"
    cases["o2-custom-seed-empty"] = {"context": module._context(0, 0, seed=custom)}
    cases["o2-custom-seed-below-minimum"] = {"context": module._context(5, 5, seed=custom)}
    cases["o2-custom-seed-mismatch"] = {
        "context": module._context(20, 19, mismatched=1, seed=custom)
    }
    cases["all-read"] = {
        "context": module._context(20, 20),
        "reverse": module._reverse(30, 30, excluded=2),
        "enforcement": module.ENFORCEMENT_PASS,
        "freshness": module._freshness(3),
    }
    return cases, module._database


CLI_WRITER = "c517a4c7249b61624b37a37bd36b8eef8460c599"
CLI_SEED = "legitimate-sample-123"


def _cli_receipt(writer, database, revision, seed):
    """c517a4c7's main with --o2-seed, its reader on a connection with no bundles."""

    provenance = {
        "commit_sha": revision,
        "branch": "disposable-v1-writer-receipt",
        "working_tree_clean_status": True,
        "content_clean_diff": True,
        "executor": "Claude",
    }

    def collect(dsn, **options):
        conn = mock.MagicMock()
        conn.execute.return_value.fetchall.return_value = []
        context = writer.read_context_reproducibility(
            None, conn, limit=options["o2_limit"], seed=options["o2_seed"]
        )
        return database({"context": context})

    out = Path(tempfile.mkdtemp())
    with (
        mock.patch.dict("os.environ", {"INV_AUDIT_DSN": "disposable-unused-dsn"}),
        mock.patch.object(writer, "collect_provenance_at_root", return_value=provenance),
        mock.patch.object(writer, "collect_database", side_effect=collect),
        contextlib.redirect_stdout(io.StringIO()),
    ):
        code = writer.main(
            [
                "--label",
                "receipt",
                "--out-dir",
                str(out),
                "--max-age-seconds",
                "86400",
                f"--o2-seed={seed}",
            ]
        )
    evidence = json.loads((out / "receipt.json").read_text(encoding="utf-8"))
    return code, evidence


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
    for entry in (ROOT, ROOT / "src"):  # c517a4c7's reader imports saintvision
        if str(entry) not in sys.path:
            sys.path.insert(0, str(entry))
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
            if name.startswith("o2-custom-seed") and revision != CLI_WRITER:
                continue  # only c517a4c7's CLI accepted a chosen seed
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
                {
                    "name": name,
                    "writerRevision": revision,
                    "via": "build_evidence",
                    "inputs": changes,
                    "originalO2Seed": (changes.get("context") or {}).get("sampleSeed"),
                    "evidence": evidence,
                }
            )
        if revision == CLI_WRITER:
            for name, seed in (("o2-custom-seed-cli-empty", CLI_SEED), ("o2-empty-seed-cli", "")):
                code, evidence = _cli_receipt(writer, database, revision, seed)
                baseline.validate_evidence(evidence)
                receipts.append(
                    {
                        "name": name,
                        "writerRevision": revision,
                        "via": f"main --o2-seed={seed} (exit {code})",
                        "inputs": {"context": "read_context_reproducibility over zero rows"},
                        "originalO2Seed": seed,
                        "evidence": evidence,
                    }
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
