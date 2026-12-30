"""Database-side fencing for an operator transition. Use the control database only."""
from contextlib import contextmanager
from hashlib import sha256
import json


def plan_digest(doc):
    fixed = {k: v for k, v in doc.items() if k not in {"expires", "operation", "succession", "batch"}}
    # Enrollment material can be bound exactly once by a signed successor.
    # The separate reservation rows retain all previously approved pins.
    fixed["enrollments"] = {role: {key: value for key, value in slot.items()
                                   if key not in {"csr", "leaf"}}
                            for role, slot in doc["enrollments"].items()}
    return sha256(json.dumps(fixed, sort_keys=True, separators=(",", ":")).encode()).hexdigest()



@contextmanager
def operation(connection, doc, raw, *, resume):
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
            if "succession" in doc:
                raise ValueError("successor requires explicit supersede")
            if row:
                raise ValueError("operation already consumed")
            connection.execute("INSERT INTO sv_transition.operations(operation,scope,digest,plan_digest,batch,phase) VALUES(%s,%s,%s,%s,%s,'prepared')",
                               (doc["operation"],scope,checksum,plan_digest(doc),doc["batch"]))
        yield row[1] if row else "prepared"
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
