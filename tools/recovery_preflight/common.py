"""Read-only preflight input and output contracts. No ambient discovery."""
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import PurePosixPath

API_SOURCE = "96afd799d49717fd40e4ddabd538d82accbe1958"
# Exact Alembic head of integration/all-agents-unified. The collector refuses every
# other revision (DATABASE_REVISION_UNKNOWN), including 0068_first_workspace_intent:
# this unified candidate does not authorize observing a 0068 database. 0068 adds only
# a writer role, two inv functions and public-schema grants/policies, none of which
# the queries below read; a 0068 target needs its own reviewed retarget.
# 0072_slo_reader adds nullable observation columns, views, and a reader role with its own
# policies; the queries name their columns, and the policy check covers every policy that
# can apply to the collecting login.
# 0073_failure_evidence adds two nullable columns to inv.evidence and re-creates one view.
# 0074_device_withdrawal changes only the delivery guard, its index and its phase check.
# 0075_long_running_executions adds three tables no query reads and gate columns on
# inv.tenant_controls; the queries name their columns.
# 0076 adds three renewal tables without changing the preflight projections.
# 0077 to 0079 retain the columns read by preflight: operator quarantine, stop proof, fixed function paths.
# 0080 adds one insert-only role with its own policies; the reading login must not hold it.
# 0081 adds one table no query reads; 0083 and 0084 add three each and 0085 one; 0082, 0086, 0087 and 0088 change no column these queries read.
SCHEMA = "0091_single_operator_approval"


class Hold(ValueError):
    pass


def require(value, code):
    if not value:
        raise Hold(code)


def now():
    return datetime.now(timezone.utc).isoformat()


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "DUPLICATE_FIELD")
        result[key] = value
    return result


def decode(raw):
    require(len(raw) <= 65536, "INPUT_LIMIT")
    return json.loads(raw, object_pairs_hook=unique)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def scope(d):
    require(set(d) == {"schema", "sourceSHA", "tenant", "epoch", "project", "nodes", "caDER", "cpDER",
                       "ownerLabel", "ownerValue", "databaseRole", "maxAgeSeconds"}, "DESCRIPTOR_SHAPE")
    require(d["schema"] == "sv-readonly-cohort:1" and re.fullmatch("[0-9a-f]{40}", d["sourceSHA"]), "DESCRIPTOR_VERSION")
    require(all(re.fullmatch("[0-9a-f]{64}", d[k]) for k in ("caDER", "cpDER")), "DESCRIPTOR_CERTIFICATES")
    import uuid
    for key in ("tenant", "epoch"):
        require(str(uuid.UUID(d[key])) == d[key], "DESCRIPTOR_SCOPE")
    require(re.fullmatch("prj_[0-9A-HJKMNP-TV-Z]{26}", d["project"]), "DESCRIPTOR_PROJECT")
    require(type(d["maxAgeSeconds"]) is int and 0 < d["maxAgeSeconds"] <= 300, "DESCRIPTOR_AGE")
    require(re.fullmatch("[a-zA-Z0-9_.-]{1,100}", d["ownerLabel"]) and
            re.fullmatch("[a-zA-Z0-9_.-]{1,100}", d["ownerValue"]), "DESCRIPTOR_LABEL")
    require(re.fullmatch("[a-zA-Z_][a-zA-Z0-9_]{0,62}", d["databaseRole"]), "DESCRIPTOR_ROLE")
    require(type(d["nodes"]) is dict and len(d["nodes"]) == 3, "DESCRIPTOR_MEMBERS")
    for node, member in d["nodes"].items():
        require(re.fullmatch("nod_[0-9A-HJKMNP-TV-Z]{26}", node), "DESCRIPTOR_MEMBER")
        require(set(member) == {"cid","image","config","state","argv"}, "DESCRIPTOR_MEMBER_SHAPE")
        require(all(re.fullmatch("[0-9a-f]{64}",member[k]) for k in ("cid","image")), "DESCRIPTOR_IMAGE")
        require(type(member["argv"]) is list and 0 < len(member["argv"]) <= 64 and
                all(type(arg) is str and len(arg) <= 512 for arg in member["argv"]), "DESCRIPTOR_ARGV")
        for key in ("config","state"):
            p=PurePosixPath(member[key])
            require(p.is_absolute() and len(p.parts)>1 and p.parts[0]=="/" and ".." not in p.parts and str(p)==member[key], "DESCRIPTOR_PATH")
        require(member["config"] != member["state"], "DESCRIPTOR_PATH")
    require(len({m["cid"] for m in d["nodes"].values()})==3,"DESCRIPTOR_MEMBERS")
    return d


def report(d, kind):
    return {"schema":"sv-readonly-observation:1","sourceSHA":d["sourceSHA"],"apiSource":API_SOURCE,
            "descriptorSHA256":digest(json.dumps(d,sort_keys=True,separators=(",",":")).encode()),
            "source":kind,"startedAt":now(),"observedAt":None,"observationComplete":False,
            "recoveryReady":False,"activationAllowed":False,"release":False,"facts":{},"holds":[]}
