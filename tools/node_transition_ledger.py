"""Database-side fencing for an operator transition. Use the control database only."""
from contextlib import contextmanager
from hashlib import sha256
import json


def admission_contract(doc):
    fixed = {key: value for key, value in doc.items() if key not in {"operation", "expires", "succession"}}
    return sha256(json.dumps(fixed, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def plan_digest(doc):
    fixed = {k: v for k, v in doc.items() if k not in {"expires", "operation", "succession", "batch"}}
    # Enrollment material can be bound exactly once by a signed successor.
    # The separate reservation rows retain all previously approved pins.
    fixed["enrollments"] = {role: {key: value for key, value in slot.items()
                                   if key not in {"csr", "leaf"}}
                            for role, slot in doc["enrollments"].items()}
    return sha256(json.dumps(fixed, sort_keys=True, separators=(",", ":")).encode()).hexdigest()



@contextmanager
def operation(connection, doc, raw, *, resume, verify_admission=None):
    scope = doc["tenant"] + "/" + doc["epoch"]
    with connection.transaction():
        owned = connection.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))", (scope,)).fetchone()[0]
        if not owned:
            raise ValueError("another transition writer is active")
        row = connection.execute(
            "SELECT digest, phase FROM sv_transition.operations WHERE operation=%s FOR UPDATE",
            (doc["operation"],)).fetchone()
        checksum = sha256(raw).hexdigest()
        if resume:
            if not row or row[0] != checksum or row[1] in ("complete", "superseded"):
                raise ValueError("no matching incomplete operation")
        else:
            if row:
                raise ValueError("operation already consumed")
            if "succession" in doc:
                if doc["succession"]["checkpoint"].get("phase") != "admitted":
                    raise ValueError("successor requires explicit supersede")
                source = "SELECT f.scope,s.authority,f.batch FROM sv_transition.admission_successions s JOIN sv_transition.first_records f ON f.operation=s.root WHERE s.operation=%s"
            else:
                source = "SELECT scope,authority,batch FROM sv_transition.first_records WHERE operation=%s"
            admission = connection.execute(source, (doc["operation"],)).fetchone()
            consumed = connection.execute("SELECT 1 FROM sv_transition.admission_successions WHERE predecessor=%s",
                                          (doc["operation"],)).fetchone()
            if consumed or admission != (scope, checksum, doc["batch"]):
                raise ValueError("matching first-record backup admission required")
            if "succession" in doc:
                if verify_admission is None:
                    raise ValueError("signed first-record checkpoint verification required")
                verify_admission()
            connection.execute("INSERT INTO sv_transition.operations(operation,scope,digest,plan_digest,batch,phase) VALUES(%s,%s,%s,%s,%s,'prepared')",
                               (doc["operation"],scope,checksum,plan_digest(doc),doc["batch"]))
        yield row[1] if row else "prepared"
def bind_renewal_layouts(conn,doc,raw):
    """Persist the verified admission's device-specific dispatch choice without a fallback."""
    scope=doc["tenant"]+"/"+doc["epoch"]
    for role,entry in (doc["nodes"]|doc["enrollments"]).items():
        fixed="policyDirectory" in doc["deviceFiles"][role]
        conn.execute("INSERT INTO sv_transition.renewal_layouts VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                     (scope,entry["id"],fixed,sha256(raw).hexdigest()))
        row=conn.execute("SELECT fixed FROM sv_transition.renewal_layouts WHERE scope=%s AND node_id=%s",
                         (scope,entry["id"])).fetchone()
        if row!=(fixed,):
            raise ValueError("signed device renewal layout differs")


def reserve(connection, doc):
    """Reserve the complete enrollment set as part of the initial claim transaction."""
    scope = doc["tenant"] + "/" + doc["epoch"]
    connection.execute("LOCK TABLE inv.nodes IN SHARE ROW EXCLUSIVE MODE")
    for slot, identity in doc["enrollments"].items():
        existing = connection.execute(
            "SELECT 1 FROM inv.nodes WHERE tenant_id=%s AND node_id=%s FOR SHARE",
            (doc["tenant"],identity["id"])).fetchone()
        if existing:
            raise ValueError("reserved identity already registered")
        connection.execute(
            "INSERT INTO sv_transition.reservations(operation,scope,slot,node_id,csr_digest,leaf_digest) "
            "VALUES(%s,%s,%s,%s,%s,%s)", (doc["operation"],scope,slot,identity["id"],
                                          identity["csr"],identity["leaf"]))
