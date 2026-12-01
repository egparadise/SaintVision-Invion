"""Synthetic regression for the IN-6 restore-manifest producer: membership role, account status and project status.

argv: <producer build_manifest.py> <kimi membership-role-behavior-r2/run_regression.py> <result.json>

The producer's load() is replaced with synthetic in-memory documents. Kimi's R2 fixture
generator supplies the unrelated prerequisites; S13 is then rebuilt in the shape the real
pre-incident permission.json has at 44af9eff (top-level roleCode and userStatus, which the
Kimi fixtures modelled as projectMember.role_code and businessUser.status). No real evidence,
clone, live host or private receipt is read.
"""
import copy
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

PRODUCER, FIXTURES, OUT = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])


def imp(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


producer = imp(PRODUCER, "in6_producer_under_test")
fx = imp(FIXTURES, "in6_kimi_r2_fixtures")
MISSING = object()


def docs(role1="owner", role13="owner", st1="active", st13="active", pj1="active", pj13="active"):
    d = fx.synthetic_docs(producer, "owner", "owner")
    pm, bu, bp = d["S01"]["projectMember"], d["S01"]["businessUser"], d["S01"]["businessProject"]
    pm.pop("role_code"); bu.pop("status"); bp.pop("status")
    if pj1 is not MISSING:
        bp["status"] = pj1
    if role1 is not MISSING:
        pm["role_code"] = role1
    if st1 is not MISSING:
        bu["status"] = st1
    s13 = {"projectId": d["S13"]["projectId"], "userId": d["S13"]["userId"],
           "canRequest": True, "canApprove": True, "canAdminister": True}
    if pj13 is not MISSING:
        s13["projectStatus"] = pj13
    if role13 is not MISSING:
        s13["roleCode"] = role13
    if st13 is not MISSING:
        s13["userStatus"] = st13
    d["S13"] = s13
    return d


def build(d):
    producer.load = lambda _repo: ({}, d, {})
    return producer.build("synthetic-load-replaced")


def binding(out, field):
    return next(b["value"] for b in out["provenance"]["bindings"] if b["field"] == field)


def strip(out):
    m = copy.deepcopy(out["manifest"])
    m["accounts"][0].pop("status"); m["memberships"][0].pop("role_code"); m["projects"][0].pop("status")
    return m


control = build(docs())
CASES = [  # name, docs kwargs, expected ("REJECT" | (role, account status, project status))
    ("control", {}, ("owner", "active", "active")),
    ("role-missing-both", {"role1": MISSING, "role13": MISSING}, "REJECT"),
    ("role-missing-s13", {"role13": MISSING}, "REJECT"),
    ("role-null-both", {"role1": None, "role13": None}, "REJECT"),
    ("role-empty-both", {"role1": "", "role13": ""}, "REJECT"),
    ("role-blank-both", {"role1": "  ", "role13": "  "}, "REJECT"),
    ("role-nonstring-both", {"role1": 1, "role13": 1}, "REJECT"),
    ("role-disagreeing-s01", {"role1": "maintainer"}, "REJECT"),
    ("role-disagreeing-s13", {"role13": "maintainer"}, "REJECT"),
    ("role-agreed-non-control", {"role1": "maintainer", "role13": "maintainer"}, ("maintainer", "active", "active")),
    ("status-missing-both", {"st1": MISSING, "st13": MISSING}, "REJECT"),
    ("status-missing-s13", {"st13": MISSING}, "REJECT"),
    ("status-null-both", {"st1": None, "st13": None}, "REJECT"),
    ("status-empty-both", {"st1": "", "st13": ""}, "REJECT"),
    ("status-conflicting", {"st1": "suspended"}, "REJECT"),
    ("status-agreed-non-control", {"st1": "suspended", "st13": "suspended"}, ("owner", "suspended", "active")),
    ("project-missing-both", {"pj1": MISSING, "pj13": MISSING}, "REJECT"),
    ("project-missing-s13", {"pj13": MISSING}, "REJECT"),
    ("project-null-both", {"pj1": None, "pj13": None}, "REJECT"),
    ("project-empty-both", {"pj1": "", "pj13": ""}, "REJECT"),
    ("project-disagreeing-s01-archived", {"pj1": "archived"}, "REJECT"),
    ("project-disagreeing-s13-archived", {"pj13": "archived"}, "REJECT"),
    ("project-agreed-archived", {"pj1": "archived", "pj13": "archived"}, ("owner", "active", "archived")),
    ("all-agreed-non-control", {"role1": "viewer", "role13": "viewer", "st1": "suspended", "st13": "suspended", "pj1": "archived", "pj13": "archived"},
     ("viewer", "suspended", "archived")),
]
results = []
for name, kw, want in CASES:
    try:
        out = build(docs(**kw))
    except (KeyError, ValueError, AssertionError, SystemExit) as exc:
        got = {"observed": "REJECT", "error_type": type(exc).__name__}
        ok = want == "REJECT"
    else:
        man = [out["manifest"]["memberships"][0]["role_code"], out["manifest"]["accounts"][0]["status"],
               out["manifest"]["projects"][0]["status"]]
        prov = [binding(out, "memberships[0].role_code"), binding(out, "accounts[0].status"),
                binding(out, "projects[0].status/kernel_link")[0]]
        got = {"observed": "EMIT", "manifest": man, "provenance": prov,
               "rest_of_manifest_equals_control": strip(out) == strip(control)}
        ok = want != "REJECT" and man == list(want) == prov and got["rest_of_manifest_equals_control"]
    results.append({"case": name, "expected": want if want == "REJECT" else list(want), **got, "pass": ok})
    print(("PASS " if ok else "FAIL ") + name + " :: " + got["observed"])

fails = [r["case"] for r in results if not r["pass"]]
report = {"schema": "in6-role-status-project-provenance-regression:2", "synthetic": True, "real_evidence_read": False,
          "producer_sha256": hashlib.sha256(PRODUCER.read_bytes()).hexdigest(),
          "fixture_generator_sha256": hashlib.sha256(FIXTURES.read_bytes()).hexdigest(),
          "runner_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
          "s13_shape": "top-level roleCode/userStatus/projectStatus as in the pre-incident permission.json",
          "python": sys.version.split()[0], "cases": results, "failed": fails, "status": "FAIL" if fails else "PASS"}
with OUT.open("xb") as f:
    f.write((json.dumps(report, indent=2) + "\n").encode("utf-8"))
print(f"{len(results) - len(fails)}/{len(results)} passed; STATUS={report['status']}")
sys.exit(1 if fails else 0)
