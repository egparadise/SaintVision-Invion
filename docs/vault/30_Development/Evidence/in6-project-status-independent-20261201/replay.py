"""Replay with synthetic documents. Arguments: checkout and operations package parent."""
import hashlib
import importlib.util
import json
import sys
from pathlib import Path


def load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(producer, fixtures):
    absent = object()
    checks = {}
    for name, left, right in [
        ("active", "active", "active"), ("archived", "archived", "archived"),
        ("conflict_forward", "active", "archived"), ("conflict_reverse", "archived", "active"),
        ("missing_S01", absent, "active"), ("missing_S13", "active", absent),
        ("missing_both", absent, absent), ("null", None, None), ("blank", "", ""),
        ("whitespace", "  ", "  "), ("numeric", 1, 1), ("boolean", True, True),
        ("unknown_enum", "unknown", "unknown"), ("padded_enum", " active ", " active "),
    ]:
        docs = fixtures.synthetic_docs(producer, "owner", "owner")
        s01 = docs["S01"]
        s01["businessUser"]["tenant_id"] = s01["tenant"]
        docs["S13"] = {
            "projectId": docs["S13"]["projectId"], "userId": docs["S13"]["userId"],
            "roleCode": "owner", "userStatus": "active", "projectStatus": "active",
            "canRequest": True, "canApprove": True, "canAdminister": True,
        }
        for obj, key, value in ((s01["businessProject"], "status", left), (docs["S13"], "projectStatus", right)):
            if value is absent:
                del obj[key]
            else:
                obj[key] = value
        producer.load = lambda _: ({}, docs, {})
        try:
            bundle = producer.build("synthetic")
        except (SystemExit, ValueError, KeyError, AssertionError) as exc:
            checks[name] = {"rejected": type(exc).__name__}
        else:
            binding = next(b for b in bundle["provenance"]["bindings"] if b["field"] == "projects[0].status/kernel_link")
            checks[name] = {"manifest": bundle["manifest"]["projects"][0]["status"], "binding": binding}
    return checks


if __name__ == "__main__":
    repo, ops = map(Path, sys.argv[1:])
    fixture = load(ops / "visible-kimi-restore-review/membership-role-behavior-r2/run_regression.py")
    evidence = repo / "docs/vault/30_Development/Evidence"
    result = {}
    for version, folder, pin in [
        ("parent", "in6-producer-role-status-repair", "8d27f9991f88b0dbccd9a2f7edd67ff249e631095acb8ed3ecf6567b5ad8adce"),
        ("candidate", "in6-project-status-repair", "3906d3b907374e54e82c5b5d47f080051b3a457592be9d92934b4f285132334e"),
    ]:
        path = evidence / folder / "build_manifest.py"
        assert hashlib.sha256(path.read_bytes()).hexdigest() == pin
        result[version] = {"producer_sha256": pin, "cases": run(load(path), fixture)}
    print(json.dumps(result, indent=2))
