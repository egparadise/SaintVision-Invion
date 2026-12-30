"""Database-side fencing for an operator transition. Use the control database only."""
from contextlib import contextmanager
from hashlib import sha256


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
            if not row or row[0] != checksum or row[1] == "complete":
                raise ValueError("no matching incomplete operation")
        else:
            if row:
                raise ValueError("operation already consumed")
            connection.execute("INSERT INTO sv_transition.operations(operation,scope,digest,phase) VALUES(%s,%s,%s,'prepared')",
                               (doc["operation"],scope,checksum))
        yield row[1] if row else "prepared"
