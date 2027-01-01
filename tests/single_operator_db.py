"""Shared disposable-database steps for single-operator approval tests.

Only the product's own functions change the mode and decide. The one test-only step is
``pass_wait``, which moves a request's clock because a test cannot wait ten minutes.
Every function needs a superuser connection to a disposable database.
"""

import hashlib
from uuid import uuid4

CLIENT = "sv-approval"


def nonce_hash():
    return hashlib.sha256(uuid4().hex.encode()).hexdigest()


def tenant_scope(conn, tenant):
    conn.execute("SELECT set_config('inv.tenant_id',%s,false)", (str(tenant),))


def measure_login(conn, tenant, subject, amr=("pwd", "otp")):
    """One finished login measurement: (measurement id, result hash)."""
    tenant_scope(conn, tenant)
    hashed = nonce_hash()
    measurement = conn.execute("SELECT measurement_id FROM inv.start_login_measurement(%s,%s,%s,%s)",
                               (tenant, subject, CLIENT, hashed)).fetchone()[0]
    result = conn.execute(
        "SELECT result_sha256 FROM inv.finish_login_measurement(%s,%s,%s,%s,%s,clock_timestamp(),%s)",
        (tenant, measurement, subject, CLIENT, hashed, list(amr))).fetchone()[0]
    return measurement, result


def change_mode(conn, tenant, mode, previous, *, subject=None, person=None, measurement=None, result=None):
    tenant_scope(conn, tenant)
    single = mode == "single-operator"
    return conn.execute(
        "SELECT inv.change_approval_mode(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'synthetic','test installer')",
        (tenant, mode, previous, person, subject, CLIENT if single else None, measurement, result,
         "a" * 64 if single else None, b"{}" if single else None, "synthetic" if single else None)).fetchone()[0]


def enable_single(conn, tenant, subject, person):
    """Register the operator, close the first certificate path, measure a login, enable. Returns the version."""
    tenant_scope(conn, tenant)
    conn.execute("""INSERT INTO inv.operator_grants(tenant_id,subject_id,person_id,can_contain,can_resume,can_approve,can_git)
        VALUES(%s,%s,%s,true,true,true,true) ON CONFLICT DO NOTHING""", (tenant, subject, person))
    conn.execute("SELECT inv.record_bootstrap_closure(%s,%s,%s,'test installer')", (tenant, "b" * 64, "c" * 64))
    measurement, result = measure_login(conn, tenant, subject)
    previous = conn.execute("SELECT approval_mode_version FROM inv.tenant_controls WHERE tenant_id=%s",
                            (tenant,)).fetchone()[0]
    return change_mode(conn, tenant, "single-operator", previous, subject=subject, person=person,
                       measurement=measurement, result=result)


def pass_wait(conn, tenant, request_id):
    """Pretend the waiting time has passed. Test only: bypasses the append-only trigger."""
    conn.execute("SET session_replication_role=replica")
    try:
        conn.execute("""UPDATE inv.single_requests SET created_at=created_at-(not_before-clock_timestamp()),
            not_before=clock_timestamp()-interval '1 millisecond'
            WHERE tenant_id=%s AND request_id=%s AND not_before>clock_timestamp()""", (tenant, request_id))
    finally:
        conn.execute("SET session_replication_role=origin")


def approve_single(conn, tenant, request_id):
    """Challenge, fresh two-factor login, approval. The caller moves the business row."""
    tenant_scope(conn, tenant)
    digest, subject = conn.execute("SELECT digest,operator_subject FROM inv.single_requests WHERE tenant_id=%s AND request_id=%s",
                                   (tenant, request_id)).fetchone()
    hashed = nonce_hash()
    conn.execute("SELECT * FROM inv.issue_single_challenge(%s,%s,%s,%s,%s)", (tenant, request_id, subject, CLIENT, hashed))
    conn.execute("""SELECT * FROM inv.decide_single_request(%s,%s,'approve',%s,%s,%s,%s,clock_timestamp(),ARRAY['pwd','otp'])""",
                 (tenant, request_id, digest, subject, CLIENT, hashed))
