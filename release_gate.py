"""Verify independently pinned review materials. Inputs contain only opaque inventory digests."""
import hashlib
import json
from pathlib import Path
import re
import sys


class Refused(ValueError):
    pass


def need(condition):
    if not condition:
        raise Refused("release evidence rejected")


def unique(pairs):
    out = {}
    for key, value in pairs:
        need(key not in out)
        out[key] = value
    return out


def sha(value):
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value) is not None


def pinned(path, expected):
    need(sha(expected))
    raw = path.read_bytes()
    need(hashlib.sha256(raw).hexdigest() == expected)
    return json.loads(raw, object_pairs_hook=unique)


# These are logical objects in the independently approved, complete offline inventory.
# Each value is a digest over the entire object including all child fields/relations.
ADDITIONS = {"client", "client-role", "service-user", "service-role-binding",
             "client-mappers", "client-scopes"}
CHECKS = {"full-inventory", "observer-drift-zero", "own-project-read", "other-project-denied",
          "human-access-unchanged", "service-mutation-denied", "login-logout-refresh",
          "freeze-rejects-account-write", "restore-original-login", "source-fenced"}


def verify(folder, approved_hash, candidate_db):
    a = pinned(folder/"approval.json", approved_hash)
    need(set(a) == {"version","source","candidate","validation","approvedAdditions","backup","database"})
    need(type(a["version"]) is int and a["version"] == 1 and sha(a["backup"]))
    need(sha(candidate_db) and candidate_db == a["database"])
    old, new = [pinned(folder/(name+".json"),a[name]) for name in ("source","candidate")]
    for obj in (old,new):
        need(set(obj) == {"backup","database","protected","observer"})
        need(obj["backup"] == a["backup"] and sha(obj["database"]))
        need(isinstance(obj["protected"],dict) and bool(obj["protected"]))
        need(all(sha(k) and sha(v) for k,v in obj["protected"].items()))
    need(old["database"] != new["database"] == candidate_db)
    need(old["protected"] == new["protected"] and old["observer"] == {})
    approved = a["approvedAdditions"]
    need(isinstance(approved,dict) and set(approved) == ADDITIONS and all(map(sha,approved.values())))
    need(new["observer"] == approved)
    validation = pinned(folder/"validation.json",a["validation"])
    need(set(validation) == {"backup","source","candidate","checks"})
    need(all(validation[k] == a[k] for k in ("backup","source","candidate")))
    checks = validation["checks"]
    need(isinstance(checks,dict) and set(checks) == CHECKS)
    # Each entry references an independently reviewed retained test record.
    need(all(isinstance(v,dict) and set(v) == {"result","record"} and
             v["result"] == "PASS" and sha(v["record"]) and
             hashlib.sha256((folder/"records"/v["record"]).read_bytes()).hexdigest() == v["record"]
             for v in checks.values()))


if __name__ == "__main__":
    try:
        verify(Path(sys.argv[1]), sys.argv[2].lower(), sys.argv[3].lower())
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        sys.exit("RELEASE_EVIDENCE_REFUSED")
    print("RELEASE_EVIDENCE_VERIFIED")
