"""Current business permission intersects the operator's kernel grant.

Links are operator-owned; browser IDs and JWT roles never create them. One
issuer-qualified subject maps to one business user, preserving distinct voters.
Legacy kernel-only projects have no business link and retain their own grants.
"""

from psycopg.rows import dict_row

from .errors import DomainError

NODE_STATE = "public.business_node_state(uuid,text,text,boolean)"

REQUEST_ROLES = frozenset({"owner", "maintainer", "operator"})
APPROVE_ROLES = frozenset({"owner", "approver"})


class LockedMembership:
    """One model admission transaction. Never share a role across transactions.

    The caller does not mutate memberships or roll back to savepoints. All five
    positive rows remain locked FOR SHARE until the outer transaction ends.
    Keep checking the requested permission on each use, including linked=True.
    """

    def __init__(self, conn):
        self.conn = conn
        self.members = {}
        self.grants = {}
        self.locked_resources = {}
        self.locations = {}

    def __getattr__(self, key):
        return getattr(self.conn, key)


def kernel_grant(conn, project, subject):
    cache = conn.grants if isinstance(conn, LockedMembership) else {}
    key = project, subject
    if key not in cache:
        # Pair with settings.remove_member before taking the grant row. Readers
        # share the lock, but must never wait here with Run/Approval locks held.
        # This unlocked lookup only selects a queue; permission rechecks the mapping.
        admission = conn.execute(
            """SELECT pg_catalog.pg_try_advisory_xact_lock_shared(pg_catalog.hashtextextended(
                'member-remove:' || tenant_id::text || ':' || %s || ':' || user_id, 0)) AS admitted
               FROM inv.business_subjects WHERE subject_id=%s""", key,
        ).fetchone()
        if admission and not admission["admitted"]:
            raise DomainError("RES-0007", "Transaction contention; retry with the same key", 503, retryable=True)
        row = conn.execute(
            "SELECT * FROM inv.project_grants WHERE project_id=%s AND subject_id=%s FOR SHARE",
            key,
        ).fetchone()
        if not row:
            return None
        cache[key] = row
    return cache[key]


def permission(conn, project, subject, required=None, *, linked=False):
    if isinstance(conn, LockedMembership):
        role = conn.members.get((project, subject))
        if role is not None:
            if required and not role[required]:
                raise DomainError("AUTH-0030", "Business project permission unavailable", 403)
            return role.copy()
    link = conn.execute(
        "SELECT enabled FROM inv.business_projects WHERE project_id=%s FOR SHARE", (project,)
    ).fetchone()
    if link is None and not linked:
        return None
    if not link or not link["enabled"]:
        raise DomainError("AUTH-0030", "Business project permission unavailable", 403)
    if isinstance(conn, LockedMembership):
        # Each dependency forces the same project -> mapping -> account ->
        # membership lock order. Never carry these rows to a later transaction.
        mapping = member = conn.execute(
            """WITH project AS MATERIALIZED (
                   SELECT project_id FROM public.projects
                   WHERE project_id=%s AND status='active' FOR SHARE
               ), mapping AS MATERIALIZED (
                   SELECT b.user_id,p.project_id FROM project p
                   CROSS JOIN inv.business_subjects b
                   WHERE b.subject_id=%s AND b.enabled FOR SHARE OF b
               ), account AS MATERIALIZED (
                   SELECT m.project_id,u.user_id FROM mapping m
                   JOIN public.users u ON u.user_id=m.user_id
                   WHERE u.status='active' FOR SHARE OF u
               )
               SELECT a.user_id,pm.role_code FROM account a
               JOIN public.project_members pm USING(project_id,user_id) FOR SHARE OF pm""",
            (project, subject),
        ).fetchone()
        if not mapping:
            raise DomainError("AUTH-0030", "Business project permission unavailable", 403)
    else:
        project_row = conn.execute(
            "SELECT status FROM public.projects WHERE project_id=%s FOR SHARE", (project,)
        ).fetchone()
        mapping = conn.execute(
            "SELECT * FROM inv.business_subjects WHERE subject_id=%s FOR SHARE", (subject,)
        ).fetchone()
        if (
            not project_row
            or project_row["status"] != "active"
            or not mapping
            or not mapping["enabled"]
        ):
            raise DomainError("AUTH-0030", "Business project permission unavailable", 403)
        user = conn.execute(
            "SELECT status FROM public.users WHERE user_id=%s FOR SHARE", (mapping["user_id"],)
        ).fetchone()
        member = conn.execute(
            "SELECT role_code FROM public.project_members WHERE project_id=%s AND user_id=%s FOR SHARE",
            (project, mapping["user_id"]),
        ).fetchone()
        if not user or user["status"] != "active" or not member:
            raise DomainError("AUTH-0030", "Business project permission unavailable", 403)
    result = {
        "userId": mapping["user_id"],
        "roleCode": member["role_code"],
        "can_request": member["role_code"] in REQUEST_ROLES,
        "can_approve": member["role_code"] in APPROVE_ROLES,
    }
    if not (result["can_request"] or result["can_approve"]) or (required and not result[required]):
        raise DomainError("AUTH-0030", "Business project permission unavailable", 403)
    if isinstance(conn, LockedMembership):
        conn.members[project, subject] = result.copy()
    return result


def active_account(conn, subject):
    """A mapped person who may still sign in, whatever projects they belong to now."""
    mapping = conn.execute(
        "SELECT user_id,enabled FROM inv.business_subjects WHERE subject_id=%s FOR SHARE", (subject,)
    ).fetchone()
    user = mapping and conn.execute(
        "SELECT status FROM public.users WHERE user_id=%s FOR SHARE", (mapping["user_id"],)
    ).fetchone()
    return bool(user and mapping["enabled"] and user["status"] == "active")


def catalogued(conn, tenant_id, node_id, *, lock=True):
    """The one answer to "may this inventory Node serve business work now".

    A Node enrolled by its bootstrap token is ``active``.  One bound by its first authenticated
    observation (0087) stays ``enrolling``, and its link counts only while
    ``business_node_state`` calls it ready: same tenant and epoch, the observed certificate and
    channel, a current heartbeat, not withdrawn, quarantined or draining.
    """
    with conn.cursor(row_factory=dict_row) as cursor:
        state = {}
        if cursor.execute("SELECT to_regprocedure(%s) IS NOT NULL AS present", (NODE_STATE,)).fetchone()["present"]:
            # Node and channel rows first, as every observation and offer writer does.
            state = cursor.execute("SELECT public.business_node_state(%s,%s,NULL,%s) AS state",
                                   (tenant_id, node_id, lock)).fetchone()["state"]
        row = cursor.execute("SELECT status FROM public.nodes WHERE tenant_id=%s AND node_id=%s"
                             + (" FOR SHARE" if lock else ""), (tenant_id, node_id)).fetchone()
    return _available(row, state)


def _available(row, state):
    if row is None:
        return False
    if state.get("linked"):
        return row["status"] in {"active", "enrolling"} and state["reason"] == "ready"
    return row["status"] == "active"

def catalogued_pool(conn, tenant, nodes):
    """Acquire the same locks as catalogued() in sorted, bounded node order."""
    if conn.execute("SELECT to_regprocedure(%s) IS NOT NULL AS present",
                    (NODE_STATE,)).fetchone()["present"]:
        states = conn.execute(
            """SELECT id,public.business_node_state(%s,id,NULL,true) AS state
               FROM unnest(%s::text[]) WITH ORDINALITY AS pool(id,ordinal)
               ORDER BY ordinal""", (tenant, nodes)
        ).fetchall()
        by_node = {s["id"]: s["state"] for s in states}
    else:
        by_node = dict.fromkeys(nodes, {})
    rows = conn.execute(
        """SELECT node_id,status FROM public.nodes WHERE tenant_id=%s AND node_id=ANY(%s)
           ORDER BY node_id COLLATE "C" FOR SHARE""", (tenant, nodes)
    ).fetchall()
    return len(rows) == len(nodes) and all(_available(r, by_node[r["node_id"]]) for r in rows)
