"""Independent, synthetic three-revision producer comparison. Arguments: checkout and operations root."""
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


def documents(module, fixtures):
    docs = fixtures.synthetic_docs(module, "owner", "owner")
    s01 = docs["S01"]
    s01["businessUser"]["tenant_id"] = s01["tenant"]
    s01["kernelGrants"][0].update(can_request=True, can_approve=True, enabled=True)
    docs["S13"] = {
        "projectId": docs["S13"]["projectId"], "userId": docs["S13"]["userId"],
        "roleCode": "owner", "userStatus": "active", "projectStatus": "active",
        "canRequest": True, "canApprove": True, "canAdminister": True,
    }
    module.load = lambda _: ({}, docs, {})
    return docs


def observe(module, section, field, provenance_field, element):
    try:
        result = module.build("synthetic")
    except (SystemExit, ValueError, KeyError, AssertionError) as exc:
        return {"rejected": type(exc).__name__}
    value = next(b["value"] for b in result["provenance"]["bindings"] if b["field"] == provenance_field)
    if element is not None:
        value = value.get(element, "<missing>") if isinstance(value, dict) else value[element]
    return {"manifest": result["manifest"][section][0][field], "provenance": value}


def run(module, fixtures):
    flags, statuses = {}, {}
    missing = object()
    for field in ("can_request", "can_approve", "enabled", "kernel_enabled"):
        for case, value in [("true", True), ("false", False), ("missing", missing), ("null", None),
                            ("zero", 0), ("one", 1), ("text", "false"), ("empty", "")]:
            s01 = documents(module, fixtures)["S01"]
            if field == "kernel_enabled":
                target, key = s01["businessProjectLink"], "enabled"
                output = ("projects", field, "projects[0].status/kernel_link", 1)
            else:
                target, key = s01["kernelGrants"][0], field
                output = ("grants", field, "grants[0]", field)
            if value is missing:
                del target[key]
            else:
                target[key] = value
            flags[field + "/" + case] = observe(module, *output)

    for field, s01_key, s13_key, valid in [
        ("project", "businessProject", "projectStatus", ("active", "archived")),
        ("account", "businessUser", "userStatus", ("active", "suspended", "retired")),
    ]:
        for status in (*valid, "unknown", " active ", "", None, 1, True,
                       "retired" if field == "project" else "archived"):
            docs = documents(module, fixtures)
            docs["S01"][s01_key]["status"] = docs["S13"][s13_key] = status
            output = (("projects", "status", "projects[0].status/kernel_link", 0) if field == "project"
                      else ("accounts", "status", "accounts[0].status", None))
            statuses[field + "/" + repr(status)] = observe(module, *output)

    docs = documents(module, fixtures)
    docs["S01"]["projectMember"]["role_code"] = docs["S13"]["roleCode"] = "unlisted-role"
    sample = module.build("synthetic")["manifest"]
    return {"flags": flags, "statuses": statuses, "residuals": {
        "agreed_unlisted_role": sample["memberships"][0]["role_code"],
        "idp_enabled": sample["accounts"][0]["idp_enabled"],
    }}


if __name__ == "__main__":
    repo, ops = map(Path, sys.argv[1:])
    fixture = load(ops / "visible-kimi-restore-review/membership-role-behavior-r2/run_regression.py")
    evidence = repo / "docs/vault/30_Development/Evidence"
    report = {}
    for revision, folder, pin in [
        ("8db2b6bf", "in6-project-status-repair", "3906d3b907374e54e82c5b5d47f080051b3a457592be9d92934b4f285132334e"),
        ("7fdea0d2", "in6-flag-literals-review", "3eca0abcc479f346593d094dcfcad11d609b4783ce6173aad4b7e01ccb520967"),
        ("80b2bc08", "in6-status-domain", "ba1f3dbe16c3bb3e7b476b332e5dde004a91ab94830160d98c1b1101ab25f5d2"),
    ]:
        path = evidence / folder / "build_manifest.py"
        assert hashlib.sha256(path.read_bytes()).hexdigest() == pin
        report[revision] = run(load(path), fixture)
        report[revision]["producer_sha256"] = pin
    for revision in ("7fdea0d2", "80b2bc08"):
        for case, observed in report[revision]["flags"].items():
            kind = case.split("/")[-1]
            if kind in ("true", "false"):
                assert observed["manifest"] is (kind == "true") and observed["provenance"] is (kind == "true")
            else:
                assert "rejected" in observed
    valid = {"project/'active'", "project/'archived'", "account/'active'", "account/'suspended'", "account/'retired'"}
    for case, observed in report["80b2bc08"]["statuses"].items():
        if case in valid:
            assert repr(observed["manifest"]) == case.split("/")[1] and observed["manifest"] == observed["provenance"]
        else:
            assert "rejected" in observed
    print(json.dumps(report, indent=2))
