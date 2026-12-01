"""Synthetic regression for the IN-6 restore-manifest producer: evidence-derived fields, flags and status domains.

argv: <producer build_manifest.py> <kimi membership-role-behavior-r2/run_regression.py> <result.json>

The producer's load() is replaced with synthetic in-memory documents. Kimi's R2 fixture generator
supplies unrelated prerequisites. S01 and S13 are then given the shape the real pre-incident
records have at 44af9eff: S01 kernelGrants[0] carries can_request/can_approve/enabled,
S01 businessProjectLink carries enabled, and S13 carries top-level roleCode, userStatus and
projectStatus. No real evidence, clone, live host or private receipt is read.
"""
import copy
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

PRODUCER, FIXTURES, OUT = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
MISSING = object()


def imp(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


producer = imp(PRODUCER, "in6_producer_under_test")
fx = imp(FIXTURES, "in6_kimi_r2_fixtures")


def put(obj, key, value):
    obj.pop(key, None)
    if value is not MISSING:
        obj[key] = value


def docs(role1="owner", role13="owner", st1="active", st13="active", pj1="active", pj13="active",
         can_request=True, can_approve=True, grant_enabled=True, link_enabled=True, mapping_enabled=True):
    d = fx.synthetic_docs(producer, "owner", "owner")
    s01 = d["S01"]
    put(s01["projectMember"], "role_code", role1)
    put(s01["businessUser"], "status", st1)
    put(s01["businessProject"], "status", pj1)
    put(s01["businessProjectLink"], "enabled", link_enabled)
    put(s01["issuerQualifiedSubjectMappings"][0], "enabled", mapping_enabled)
    g = s01["kernelGrants"][0]
    put(g, "can_request", can_request); put(g, "can_approve", can_approve); put(g, "enabled", grant_enabled)
    s13 = {"projectId": d["S13"]["projectId"], "userId": d["S13"]["userId"],
           "canRequest": True, "canApprove": True, "canAdminister": True}
    put(s13, "roleCode", role13); put(s13, "userStatus", st13); put(s13, "projectStatus", pj13)
    d["S13"] = s13
    return d


def build(d):
    producer.load = lambda _repo: ({}, d, {})
    return producer.build("synthetic-load-replaced")


def binding(out, field):
    return next(b["value"] for b in out["provenance"]["bindings"] if b["field"] == field)


# Each observed field: (manifest getter, provenance getter or None when no binding exists).
FIELDS = {
    "role_code": (lambda m: m["memberships"][0]["role_code"], lambda o: binding(o, "memberships[0].role_code")),
    "account_status": (lambda m: m["accounts"][0]["status"], lambda o: binding(o, "accounts[0].status")),
    "project_status": (lambda m: m["projects"][0]["status"], lambda o: binding(o, "projects[0].status/kernel_link")[0]),
    "project_kernel_enabled": (lambda m: m["projects"][0]["kernel_enabled"],
                               lambda o: binding(o, "projects[0].status/kernel_link")[1]),
    "grant_can_request": (lambda m: m["grants"][0]["can_request"], lambda o: binding(o, "grants[0]")["can_request"]),
    "grant_can_approve": (lambda m: m["grants"][0]["can_approve"], lambda o: binding(o, "grants[0]")["can_approve"]),
    "grant_enabled": (lambda m: m["grants"][0]["enabled"], lambda o: binding(o, "grants[0]")["enabled"]),
    # Recorded for classification; these have no per-field provenance binding.
    "project_kernel_linked": (lambda m: m["projects"][0]["kernel_linked"], None),
    "account_kernel_subject": (lambda m: m["accounts"][0]["kernel_subject"], None),
    "account_kernel_enabled": (lambda m: m["accounts"][0]["kernel_enabled"], None),
    "account_idp_enabled": (lambda m: m["accounts"][0]["idp_enabled"], None),
    "account_user_external_subject_recorded": (lambda m: m["accounts"][0]["user_external_subject_recorded"], None),
}
CONTROL = {"role_code": "owner", "account_status": "active", "project_status": "active", "project_kernel_enabled": True,
           "grant_can_request": True, "grant_can_approve": True, "grant_enabled": True, "project_kernel_linked": True,
           "account_kernel_subject": True, "account_kernel_enabled": True, "account_idp_enabled": True,
           "account_user_external_subject_recorded": False}


def safe(getter, arg):
    try:
        return getter(arg)
    except (KeyError, IndexError, StopIteration, TypeError):
        return "<absent>"


def observe(out):
    return {k: (safe(mg, out["manifest"]), safe(pg, out) if pg else None) for k, (mg, pg) in FIELDS.items()}


def strip(out):
    m = copy.deepcopy(out["manifest"])
    m["memberships"][0].pop("role_code"); m["accounts"][0].pop("status")
    m["projects"][0].pop("status"); m["projects"][0].pop("kernel_enabled")
    for k in ("can_request", "can_approve", "enabled"):
        m["grants"][0].pop(k)
    return m


R = "REJECT"
CASES = [("control", {}, {})]
for prefix, a, b, bad in (("role", "role1", "role13", "maintainer"), ("status", "st1", "st13", "suspended"),
                          ("project", "pj1", "pj13", "archived")):
    field = {"role": "role_code", "status": "account_status", "project": "project_status"}[prefix]
    CASES += [
        (f"{prefix}-missing-both", {a: MISSING, b: MISSING}, R),
        (f"{prefix}-missing-s13", {b: MISSING}, R),
        (f"{prefix}-null-both", {a: None, b: None}, R),
        (f"{prefix}-empty-both", {a: "", b: ""}, R),
        (f"{prefix}-blank-both", {a: "  ", b: "  "}, R),
        (f"{prefix}-nonstring-both", {a: 1, b: 1}, R),
        (f"{prefix}-disagreeing-s01", {a: bad}, R),
        (f"{prefix}-disagreeing-s13", {b: bad}, R),
        (f"{prefix}-agreed-non-control", {a: bad, b: bad}, {field: bad}),
    ]
for key, field in (("can_request", "grant_can_request"), ("can_approve", "grant_can_approve"),
                   ("grant_enabled", "grant_enabled"), ("link_enabled", "project_kernel_enabled")):
    CASES += [
        (f"{key}-false", {key: False}, {field: False}),
        (f"{key}-missing", {key: MISSING}, R),
        (f"{key}-null", {key: None}, R),
        (f"{key}-string", {key: "true"}, R),
        (f"{key}-int", {key: 1}, R),
    ]
# Status domains enforced by the deployed schema at 96afd799 (migration 0001 CHECK constraints, unchanged to 0068).
for name, kw, want in (
    ("project-agreed-active-explicit", {"pj1": "active", "pj13": "active"}, {}),
    ("project-matching-unknown", {"pj1": "closed", "pj13": "closed"}, R),
    ("project-matching-padded-trailing", {"pj1": "active ", "pj13": "active "}, R),
    ("project-matching-padded-leading", {"pj1": " archived", "pj13": " archived"}, R),
    ("project-matching-case-variant", {"pj1": "Archived", "pj13": "Archived"}, R),
    ("project-padded-vs-plain", {"pj1": "archived ", "pj13": "archived"}, R),
    ("status-agreed-retired", {"st1": "retired", "st13": "retired"}, {"account_status": "retired"}),
    ("status-matching-unknown", {"st1": "disabled", "st13": "disabled"}, R),
    ("status-matching-padded", {"st1": "active ", "st13": "active "}, R),
    ("status-matching-case-variant", {"st1": "Suspended", "st13": "Suspended"}, R),
    # Role: the database column is unconstrained VARCHAR(64); only the write API closes the set.
    # These pin the current evidence-only behaviour, which is an open decision, not an endorsement.
    ("role-matching-unknown-evidence-only", {"role1": "superuser", "role13": "superuser"}, {"role_code": "superuser"}),
    ("role-matching-padded-evidence-only", {"role1": "owner ", "role13": "owner "}, {"role_code": "owner "}),
):
    CASES.append((name, kw, want))
CASES += [
    ("grant-all-false", {"can_request": False, "can_approve": False, "grant_enabled": False},
     {"grant_can_request": False, "grant_can_approve": False, "grant_enabled": False}),
    # Existing guard: the producer asserts the single subject mapping is enabled, so a disabled or
    # unrecorded mapping stops the build instead of emitting kernel_enabled true.
    ("mapping-enabled-false", {"mapping_enabled": False}, R),
    ("mapping-enabled-missing", {"mapping_enabled": MISSING}, R),
    ("all-non-control", {"role1": "viewer", "role13": "viewer", "st1": "suspended", "st13": "suspended",
                         "pj1": "archived", "pj13": "archived", "can_request": False, "can_approve": False,
                         "grant_enabled": False, "link_enabled": False},
     {"role_code": "viewer", "account_status": "suspended", "project_status": "archived", "project_kernel_enabled": False,
      "grant_can_request": False, "grant_can_approve": False, "grant_enabled": False}),
]

control_out = build(docs())
results = []
for name, kw, want in CASES:
    try:
        out = build(docs(**kw))
    except (KeyError, ValueError, AssertionError, SystemExit) as exc:
        got = {"observed": "REJECT", "error_type": type(exc).__name__}
        ok = want == R
    else:
        exp = {**CONTROL, **want} if want != R else None
        obs = observe(out)
        mismatched = sorted(k for k, (mv, pv) in obs.items()
                            if exp is not None and (mv != exp[k] or (FIELDS[k][1] and pv != exp[k])))
        got = {"observed": "EMIT", "mismatched_fields": mismatched,
               "rest_of_manifest_equals_control": strip(out) == strip(control_out)}
        ok = want != R and not mismatched and got["rest_of_manifest_equals_control"]
    results.append({"case": name, "expected": want if want == R else "EMIT " + json.dumps(want, sort_keys=True),
                    **got, "pass": ok})
    print(("PASS " if ok else "FAIL ") + name + " :: " + got["observed"]
          + (" " + str(got.get("mismatched_fields")) if got.get("mismatched_fields") else ""))

fails = [r["case"] for r in results if not r["pass"]]
report = {"schema": "in6-manifest-evidence-fields-regression:4", "synthetic": True, "real_evidence_read": False,
          "producer_sha256": hashlib.sha256(PRODUCER.read_bytes()).hexdigest(),
          "fixture_generator_sha256": hashlib.sha256(FIXTURES.read_bytes()).hexdigest(),
          "runner_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
          "python": sys.version.split()[0], "cases": results, "failed": fails,
          "status": "FAIL" if fails else "PASS"}
with OUT.open("xb") as f:
    f.write((json.dumps(report, indent=2) + "\n").encode("utf-8"))
print(f"{len(results) - len(fails)}/{len(results)} passed; STATUS={report['status']}")
sys.exit(1 if fails else 0)
