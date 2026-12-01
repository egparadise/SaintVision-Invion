"""Independent IN-6 source review. Run with python -B replay.py REPO OPERATIONS."""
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


def sha(data):
    return hashlib.sha256(data).hexdigest()


def verify(module, fixture, repo, baseline):
    output = module.build(repo)
    digests = {}
    for section, name in (("manifest", "pre-incident-expected-manifest.json"), ("provenance", "provenance.json")):
        raw = module.dump(output[section])
        assert raw == (baseline / name).read_bytes()
        digests[section] = sha(raw)

    missing = object()
    fields = {
        "role": ("projectMember", "role_code", "roleCode", "memberships", "maintainer"),
        "account": ("businessUser", "status", "userStatus", "accounts", "disabled"),
    }
    checks = {}
    for field, (entity, column, source_key, collection, alternative) in fields.items():
        for case, left, right, accepted in [
            ("agree", alternative, alternative, True),
            ("missing_s01", missing, alternative, False),
            ("missing_s13", alternative, missing, False),
            ("missing_both", missing, missing, False),
            ("conflict", alternative, "different", False),
            ("null", None, None, False),
            ("blank", "  ", "  ", False),
            ("non_string", 1, 1, False),
        ]:
            docs = fixture.synthetic_docs(module, "owner", "owner")
            s01 = docs["S01"]
            s01["businessUser"]["tenant_id"] = s01["tenant"]
            docs["S13"] = {
                "projectId": docs["S13"]["projectId"], "userId": docs["S13"]["userId"],
                "roleCode": "owner", "userStatus": "active", "projectStatus": "active",
                "canRequest": True, "canApprove": True, "canAdminister": True,
            }
            for obj, key, value in ((s01[entity], column, left), (docs["S13"], source_key, right)):
                if value is missing:
                    del obj[key]
                else:
                    obj[key] = value
            module.load = lambda repo: ({}, docs, {})
            try:
                result = module.build(repo)
            except (SystemExit, KeyError, AssertionError, ValueError) as exc:
                checks[field + "/" + case] = {"rejected": type(exc).__name__, "pass": not accepted}
            else:
                binding = next(b for b in result["provenance"]["bindings"] if b["field"] == f"{collection}[0].{column}")
                value = result["manifest"][collection][0][column]
                checks[field + "/" + case] = {
                    "manifest": value, "provenance": binding["value"],
                    "pass": accepted and value == alternative == binding["value"] and binding["basis"] == ["S01", "S13"],
                }

    # Assess the sibling project field on clean, agreeing non-default evidence.
    docs = fixture.synthetic_docs(module, "owner", "owner")
    docs["S13"] = {
        "projectId": docs["S13"]["projectId"], "userId": docs["S13"]["userId"],
        "roleCode": "owner", "userStatus": "active", "projectStatus": "archived",
        "canRequest": True, "canApprove": True, "canAdminister": True,
    }
    docs["S01"]["businessProject"]["status"] = "archived"
    module.load = lambda repo: ({}, docs, {})
    projects = {}
    for s13_status in ("archived", "active"):
        docs["S13"]["projectStatus"] = s13_status
        result = module.build(repo)
        project = result["manifest"]["projects"][0]["status"]
        binding = next(b for b in result["provenance"]["bindings"] if b["field"] == "projects[0].status/kernel_link")
        projects[s13_status] = {
            "S01": "archived", "S13": s13_status, "manifest": project, "provenance": binding["value"][0],
        }
    return {"canonical_sha256": digests, "checks": checks, "project_cases": projects}


if __name__ == "__main__":
    repo, operations = map(Path, sys.argv[1:])
    baseline = operations / "visible-claude-db-acceptance/baseline"
    fixture = load(operations / "visible-kimi-restore-review/membership-role-behavior-r2/run_regression.py")
    candidate = Path(__file__).resolve().parents[1] / "in6-producer-role-status-repair/build_manifest.py"
    report = {}
    for label, path, pin in [
        ("prior", baseline / "build_manifest.py", "8053cef62e179a05fcdbf6aadb5e875592a84d69cfa51ada8aea83dbe0706774"),
        ("candidate", candidate, "8d27f9991f88b0dbccd9a2f7edd67ff249e631095acb8ed3ecf6567b5ad8adce"),
    ]:
        assert sha(path.read_bytes()) == pin
        report[label] = verify(load(path), fixture, repo, baseline)
        report[label]["producer_sha256"] = pin
    print(json.dumps(report, indent=2))
    assert all(v["pass"] for v in report["candidate"]["checks"].values())
    assert not all(v["pass"] for v in report["prior"]["checks"].values())
