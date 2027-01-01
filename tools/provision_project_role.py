"""Review and apply one project role or reconcile previously registered grants."""
import hashlib
import json
import os
import re
from uuid import UUID

import psycopg

if __package__:
    from .provision_operator_grants import Parser, Refused, new_id, APPROVE_ROLES, REQUEST_ROLES
else:
    from provision_operator_grants import Parser, Refused, new_id, APPROVE_ROLES, REQUEST_ROLES

ROLES = ("owner", "maintainer", "operator", "approver", "viewer")


def single_owner(conn, tenant, project, user):
    """Pin a live assignment and its version in both the preview and the apply transaction."""
    mode, version, subject, person = conn.execute("""
        SELECT mode,version,operator_subject,operator_person_id FROM inv.lock_approval_mode(%s)
        """, (tenant,)).fetchone()
    if mode != "single-operator":
        raise Refused("SINGLE_OPERATOR_REQUIRED")
    row = conn.execute("""
        SELECT o.xmin::text,g.can_approve,g.single_approval_version FROM inv.operator_grants o
        JOIN inv.business_subjects b USING(tenant_id,subject_id)
        JOIN public.users u USING(tenant_id,user_id)
        JOIN public.project_members m USING(tenant_id,user_id)
        JOIN inv.project_grants g ON (g.tenant_id,g.project_id,g.subject_id)=(m.tenant_id,m.project_id,b.subject_id)
        WHERE o.tenant_id=%s AND o.subject_id=%s AND o.person_id=%s AND o.enabled AND o.can_approve
          AND b.enabled AND b.user_id=%s AND u.status='active' AND u.external_subject=b.subject_id
          AND m.project_id=%s AND m.role_code='owner' AND g.enabled AND g.can_request
        FOR SHARE OF o
        """, (tenant, subject, person, user, project)).fetchone()
    if not row or (row[2] is not None and row[2] != version):
        raise Refused("ACTIVE_DESIGNATED_PROJECT_OWNER_REQUIRED")
    return version, subject, person, row[0]


def plans(conn, tenant, project, user, role, apply, *, single=False):
    lock = " FOR UPDATE OF g" if apply else ""
    # Read every grant of a linked project, including rows without a current member.
    if apply and role:
        conn.execute("""SELECT subject_id FROM inv.project_grants
            WHERE tenant_id=%s AND project_id=%s ORDER BY subject_id FOR UPDATE""", (tenant,project))
        conn.execute("""SELECT project_id FROM public.projects
            WHERE tenant_id=%s AND project_id=%s FOR UPDATE""", (tenant,project))
    rows = conn.execute("""
        SELECT g.project_id,g.subject_id,g.enabled,g.can_request,g.can_approve,g.xmin::text,
               b.user_id,m.role_code,b.enabled AND u.status='active' AND u.external_subject=b.subject_id,
               m.xmin::text,b.xmin::text,u.xmin::text
        FROM inv.project_grants g JOIN inv.business_projects p USING(tenant_id,project_id)
        LEFT JOIN inv.business_subjects b ON b.tenant_id=g.tenant_id AND b.subject_id=g.subject_id
        LEFT JOIN public.users u ON u.tenant_id=b.tenant_id AND u.user_id=b.user_id
        LEFT JOIN public.project_members m ON m.tenant_id=g.tenant_id AND m.project_id=g.project_id
            AND m.user_id=b.user_id
        WHERE g.tenant_id=%s AND (%s::text IS NULL OR g.project_id=%s)
        ORDER BY g.project_id,g.subject_id""" + lock, (tenant, project, project)).fetchall()
    if role:
        if not conn.execute("""SELECT 1 FROM inv.business_projects b JOIN public.projects p USING(tenant_id,project_id)
                WHERE b.tenant_id=%s AND b.project_id=%s AND b.enabled AND p.status='active'"""
                + (" FOR SHARE OF b FOR UPDATE OF p" if apply else ""), (tenant, project)).fetchone():
            raise Refused("ACTIVE_PROJECT_REQUIRED")
        members = conn.execute("""SELECT m.user_id,m.role_code,u.status,b.enabled,u.external_subject=b.subject_id
            FROM public.project_members m JOIN public.users u USING(tenant_id,user_id)
            JOIN inv.business_subjects b USING(tenant_id,user_id)
            WHERE m.tenant_id=%s AND m.project_id=%s ORDER BY m.user_id"""
            + (" FOR SHARE OF u,b,m" if apply else ""), (tenant, project)).fetchall()
        owners = {member for member, old, status, linked, same in members
                  if old == "owner" and status == "active" and linked and same}
        if user in owners and role != "owner" and len(owners) == 1:
            raise Refused("LAST_ACTIVE_OWNER")
        rows = [r for r in rows if r[6] == user]
        if (len(rows) != 1 or not rows[0][7] or not rows[0][8] or
                (user, rows[0][7], "active", True, True) not in members):
            raise Refused("ACTIVE_MEMBER_AND_EXISTING_GRANT_REQUIRED")
    changes = []
    for row in rows:
        pid, subject, enabled, ask, vote, _, member, old, active = row[:9]
        target = role or old
        request = bool(active and target in REQUEST_ROLES and (role or enabled and ask))
        approve = bool(active and target in APPROVE_ROLES and
                       (single or role == "approver" or not role and enabled and vote))
        after = (request or approve, request, approve)
        if row[2:5] != after or target != old:
            changes.append((row, target, after))
    return changes


def provision(conn, tenant, *, project=None, user=None, role=None, cleanup=False,
              apply=False, confirm=None, reason=None, single=False):
    tenant = str(UUID(str(tenant)))
    if single and (cleanup or role != "owner"):
        raise Refused("SINGLE_OWNER_ONLY")
    if cleanup:
        if user or role or project:
            raise Refused("TENANT_CLEANUP_ONLY")
    elif (role not in ROLES or not re.fullmatch(r"usr_[0-9A-HJKMNP-TV-Z]{26}", user or "")
          or not re.fullmatch(r"prj_[0-9A-HJKMNP-TV-Z]{26}", project or "")):
        raise Refused("INVALID_INPUT")
    if apply and (not reason or not reason.strip() or not reason.isprintable() or len(reason) > 300 or not confirm):
        raise Refused("REASON_AND_CONFIRMATION_REQUIRED")
    with conn.transaction():
        if not apply:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ" if single else
                         "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        conn.execute("SET LOCAL lock_timeout='5s'")
        conn.execute("SET LOCAL search_path=pg_catalog,pg_temp")
        if not conn.execute("""SELECT (rolsuper OR rolbypassrls) AND current_user=session_user
                AND pg_has_role(current_user,'inv_app','SET') AND current_user NOT IN ('inv_app','inv_kernel')
                FROM pg_roles WHERE rolname=current_user""").fetchone()[0]:
            raise Refused("INSTALLATION_OPERATOR_REQUIRED")
        conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
        if apply:
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,88))", (tenant,))
        assignment = single_owner(conn, tenant, project, user) if single else None
        changes = plans(conn, tenant, project, user, role, apply, single=single)
        proof = [tenant, project, user, role, changes]
        if single:
            # The first check preceded the locks taken by plans. Recheck the locked membership.
            if apply and single_owner(conn, tenant, project, user) != assignment:
                raise Refused("CHECK_AGAIN")
            proof.append(assignment)
        token = hashlib.sha256(json.dumps(proof, default=str).encode()).hexdigest()
        items = [dict(projectId=r[0], userId=r[6], before=r[7], after=target,
                      previousFlags=r[2:5], flags=flags) for r, target, flags in changes]
        if single:
            for item in items:
                item["singleApprovalVersion"] = assignment[0]
        if not apply or not changes:
            return dict(applied=False, changes=items, confirm=token if changes else None)
        if token != confirm:
            raise Refused("CHECK_AGAIN")
        for row, target, flags in changes:
            if role and row[7] != target:
                conn.execute("""UPDATE public.project_members SET role_code=%s
                    WHERE tenant_id=%s AND project_id=%s AND user_id=%s""", (target, tenant, project, user))
            if single:
                conn.execute("""UPDATE inv.project_grants SET can_approve=true,single_approval_version=%s
                    WHERE tenant_id=%s AND project_id=%s AND subject_id=%s AND enabled AND can_request AND NOT can_approve""",
                    (assignment[0], tenant, project, assignment[1]))
                continue
            if role and conn.execute("""SELECT FROM pg_attribute WHERE attrelid='inv.project_grants'::regclass
                       AND attname='single_approval_version' AND NOT attisdropped""").fetchone() is not None:
                conn.execute("""UPDATE inv.project_grants SET single_approval_version=NULL
                    WHERE tenant_id=%s AND project_id=%s AND subject_id=%s AND single_approval_version IS NOT NULL""",
                    (tenant, row[0], row[1]))
            conn.execute("""UPDATE inv.project_grants SET enabled=%s,can_request=%s,can_approve=%s
                WHERE tenant_id=%s AND project_id=%s AND subject_id=%s""", (*flags, tenant, row[0], row[1]))
        conn.execute("SET LOCAL ROLE inv_app")
        for item in items:
            conn.execute("""INSERT INTO public.audit_events(event_id,occurred_at,tenant_id,actor_type,actor_id,
                action,outcome,target_type,detail)
                VALUES(%s,clock_timestamp(),%s,'system',session_user,'project.authority.change','allow',
                'project_grants',%s::jsonb)""", (new_id("audit_event"), tenant,
                json.dumps(dict(item, reason=reason.strip(), cleanup=cleanup))))
        conn.execute("RESET ROLE")
        return dict(applied=True, changes=items)


def main(argv=None):
    parser = Parser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--project")
    parser.add_argument("--user-id")
    parser.add_argument("--role", choices=ROLES)
    parser.add_argument("--cleanup", action="store_true")
    parser.add_argument("--single-owner", action="store_true",
                        help="Grant this existing owner's approval only until single-operator mode ends")
    parser.add_argument("--confirm")
    parser.add_argument("--reason")
    try:
        a = parser.parse_args(argv)
        if not os.environ.get("INV_PROVISION_DSN"):
            raise Refused("DSN_REQUIRED")
        with psycopg.connect(os.environ["INV_PROVISION_DSN"], autocommit=True) as c:
            result = provision(c, a.tenant, project=a.project, user=a.user_id, role=a.role, single=a.single_owner,
                               cleanup=a.cleanup, apply=a.apply, confirm=a.confirm, reason=a.reason)
        print(json.dumps(result))
        return 0
    except Refused as exc:
        print(json.dumps({"refused": str(exc)}))
    except (psycopg.Error, ValueError, OSError):
        print('{"refused":"CHECK_CONNECTION_AND_INPUT"}')
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
