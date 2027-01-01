"""Inspect or change one named authority for an existing linked account."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from uuid import UUID

import psycopg

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "services/control-plane/src"))
from inv.business_auth import APPROVE_ROLES, REQUEST_ROLES  # noqa: E402
from saintvision.ids import new_id  # noqa: E402

KERNEL = ("can_contain", "can_resume", "can_approve", "can_git")
ADMIN = ("users.manage", "resources.manage", "releases.accept")
ACTION = "operator.authority.change"


class Refused(ValueError):
    pass


def designated_operator(conn, tenant):
    """The one account that decides while a single operator is enabled, otherwise nothing."""
    row = conn.execute("""SELECT h.operator_subject FROM inv.tenant_controls c
        JOIN inv.approval_mode_changes h ON h.tenant_id=c.tenant_id AND h.version=c.approval_mode_version
        WHERE c.tenant_id=%s AND c.approval_mode='single-operator' AND h.mode=c.approval_mode""", (tenant,)).fetchone()
    return row[0] if row else None


def warnings_for(conn, tenant, subject, person, active, after, operator=None):
    # Simulate the requested state. Count people, not login names, and do not count
    # an approver outside the requester's Git project.
    people = {}
    releases = set()
    for sid, pid, contain, resume, approve, git, accept in conn.execute("""
        SELECT b.subject_id,o.person_id,o.can_contain,o.can_resume,o.can_approve,o.can_git,g.enabled
        FROM inv.business_subjects b JOIN public.users u USING (tenant_id,user_id)
        LEFT JOIN inv.operator_grants o ON o.tenant_id=b.tenant_id AND o.subject_id=b.subject_id AND o.enabled
        LEFT JOIN inv.business_admin_grants g ON g.tenant_id=b.tenant_id AND g.user_id=b.user_id
          AND g.permission='releases.accept'
        WHERE b.tenant_id=%s AND b.enabled AND u.status='active' AND u.external_subject=b.subject_id
    """, (tenant,)):
        if sid == subject:
            continue
        if pid:
            people[sid] = (pid, contain or resume, approve, git)
        if accept:
            releases.add(sid)
    if active:
        if person:
            people[subject] = (person, bool(after & {"can_contain", "can_resume"}),
                               "can_approve" in after, "can_git" in after)
        if "releases.accept" in after:
            releases.add(subject)
    voters = {p for p, _, vote, _ in people.values() if vote}
    decider = people[operator][0] if operator in people and people[operator][2] else None
    warnings = []
    if operator:
        # One designated person decides here. Counting others would describe a rule that is off.
        if not decider:
            warnings.append("SINGLE_OPERATOR_CANNOT_APPROVE")
    elif any(request and len(voters - {p}) < 2 for p, request, _, _ in people.values()):
        warnings.append("CONTAINMENT_NEEDS_TWO_OTHER_APPROVERS")
    if len(releases) == 1:
        warnings.append("RELEASE_NEEDS_ANOTHER_ACCEPTOR")
    git_users = {sid for sid, (_, _, _, git) in people.items() if git}
    if git_users:
        projects = {}
        for project, sid, request, vote, linked, role in conn.execute("""
            SELECT g.project_id,g.subject_id,g.can_request,g.can_approve,b.project_id,m.role_code
            FROM inv.project_grants g
            LEFT JOIN inv.business_projects b USING (tenant_id,project_id)
            LEFT JOIN public.projects p USING (tenant_id,project_id)
            JOIN inv.business_subjects s ON s.tenant_id=g.tenant_id AND s.subject_id=g.subject_id
            LEFT JOIN public.project_members m ON m.tenant_id=g.tenant_id AND m.project_id=g.project_id
              AND m.user_id=s.user_id
            WHERE g.tenant_id=%s AND g.enabled
              AND (b.project_id IS NULL OR (b.enabled AND p.status='active'))
        """, (tenant,)):
            if linked:
                request = request and role in REQUEST_ROLES
                vote = vote and role in APPROVE_ROLES
            if sid in people:
                requests, approvals = projects.setdefault(project, (set(), set()))
                if request and sid in git_users:
                    requests.add(sid)
                if vote and people[sid][2]:
                    approvals.add(people[sid][0])
        if git_users - set().union(*(r for r, _ in projects.values())):
            warnings.append("GIT_NEEDS_PROJECT_REQUEST_GRANT")
        if operator:
            if any(requests and decider not in votes for requests, votes in projects.values()):
                warnings.append("GIT_NEEDS_SINGLE_OPERATOR_PROJECT_APPROVAL")
        elif any(len(votes - {people[sid][0]}) < 2 for requests, votes in projects.values() for sid in requests):
            warnings.append("GIT_NEEDS_TWO_OTHER_PROJECT_APPROVERS")
    return warnings


def provision(conn, tenant, user, *, grant=None, revoke=None, person_id=None,
              apply=False, confirm=None, reason=None):
    tenant = str(UUID(str(tenant)))
    permission = grant or revoke
    if (not re.fullmatch(r"usr_[0-9A-HJKMNP-TV-Z]{26}", user)
            or grant is not None and revoke is not None
            or permission is not None and permission not in KERNEL + ADMIN
            or person_id is not None and grant not in KERNEL
            or apply and not permission):
        raise Refused("INVALID_INPUT")
    supplied = UUID(str(person_id)) if person_id is not None else None
    if supplied and not supplied.int:
        raise Refused("INVALID_PERSON")
    if apply and (not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 300 or not reason.isprintable()):
        raise Refused("REASON_REQUIRED")
    with conn.transaction():
        if not apply:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        conn.execute("SET LOCAL lock_timeout='5s'")
        conn.execute("SET LOCAL search_path=pg_catalog,pg_temp")
        if not conn.execute("""SELECT (rolsuper OR rolbypassrls) AND current_user=session_user
                AND pg_has_role(current_user,'inv_app','SET')
                AND current_user NOT IN ('inv_app','inv_kernel')
                FROM pg_roles WHERE rolname=current_user""").fetchone()[0]:
            raise Refused("INSTALLATION_OPERATOR_REQUIRED")
        conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
        if apply:
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,88))", (tenant,))
        account = conn.execute("""SELECT b.subject_id,u.status='active' AND b.enabled
            FROM public.users u JOIN inv.business_subjects b USING(tenant_id,user_id)
            WHERE u.tenant_id=%s AND u.user_id=%s AND b.subject_id=u.external_subject"""
            + (" FOR UPDATE OF u,b" if apply else ""), (tenant, user)).fetchone()
        if not account:
            raise Refused("LINKED_ACCOUNT_REQUIRED")
        subject, active = account
        if grant and not active:
            raise Refused("ACTIVE_ACCOUNT_REQUIRED")
        lock = " FOR UPDATE" if apply else ""
        op = conn.execute("""SELECT person_id,enabled,can_contain,can_resume,can_approve,can_git,xmin::text
            FROM inv.operator_grants WHERE tenant_id=%s AND subject_id=%s""" + lock, (tenant, subject)).fetchone()
        admin = conn.execute("""SELECT permission,enabled,xmin::text FROM inv.business_admin_grants
            WHERE tenant_id=%s AND user_id=%s ORDER BY permission""" + lock, (tenant, user)).fetchall()
        person = op[0] if op else None
        if grant in KERNEL:
            if person and supplied and supplied != person:
                raise Refused("PERSON_MISMATCH")
            if op and (not op[1] or not person) and any(op[2:6]):
                raise Refused("REVOKE_DORMANT_FLAGS_FIRST")
            person = person or supplied
            if not person:
                raise Refused("VERIFIED_PERSON_REQUIRED")
            if conn.execute("""SELECT 1 FROM inv.operator_grants WHERE tenant_id=%s
                    AND person_id=%s AND subject_id<>%s""", (tenant, person, subject)).fetchone():
                raise Refused("PERSON_ALREADY_BOUND")
        before = {name for name, enabled, _ in admin if enabled}
        if op:
            before.update(name for name, value in zip(KERNEL, op[2:6]) if value)
        after = before | {grant} if grant else before - {revoke}
        operator = designated_operator(conn, tenant)
        warnings = warnings_for(conn, tenant, subject, person if grant in KERNEL or op and op[1] else None,
                                active, after, operator)
        plan = dict(approvalMode="single-operator" if operator else "independent-two",
                    active=active, personBound=bool(op and op[0]), operatorEnabled=bool(op and op[1]),
                    before=sorted(before), after=sorted(after), warnings=warnings)
        if revoke in KERNEL:
            plan["revocation"] = "HISTORY_RETAINED_CURRENT_AUTHORITY_RECHECKED_AT_USE"
        elif revoke == "releases.accept":
            plan["revocation"] = "EXISTING_RELEASE_DECISIONS_ARE_NOT_WITHDRAWN"
        binding = [tenant, user, subject, person, op, admin, grant, revoke, plan]
        token = hashlib.sha256(json.dumps(binding, sort_keys=True, default=str).encode()).hexdigest()[:24]
        plan["confirm"] = token if before != after else None
        if not apply or before == after:
            return dict(plan, applied=False)
        if confirm != token:
            raise Refused("CHECK_AGAIN")
        if permission in KERNEL:
            flags = [k in after for k in KERNEL]
            enabled = any(flags) and (bool(grant) or op[1])
            conn.execute("""INSERT INTO inv.operator_grants
                (tenant_id,subject_id,person_id,enabled,can_contain,can_resume,can_approve,can_git)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT(tenant_id,subject_id) DO UPDATE SET person_id=excluded.person_id,
                enabled=excluded.enabled,can_contain=excluded.can_contain,can_resume=excluded.can_resume,
                can_approve=excluded.can_approve,can_git=excluded.can_git""",
                         (tenant, subject, person, enabled, *flags))
        else:
            conn.execute("""INSERT INTO inv.business_admin_grants(tenant_id,user_id,permission,enabled)
                VALUES(%s,%s,%s,%s) ON CONFLICT(tenant_id,user_id,permission)
                DO UPDATE SET enabled=excluded.enabled""", (tenant, user, permission, bool(grant)))
        detail = dict(userId=user, before=plan["before"], after=plan["after"], reason=reason.strip(),
                      permission=permission, operation="grant" if grant else "revoke", warnings=warnings)
        conn.execute("SET LOCAL ROLE inv_app")
        conn.execute("""INSERT INTO public.audit_events(event_id,occurred_at,tenant_id,actor_type,actor_id,
                     action,outcome,target_type,detail)
                     VALUES(%s,clock_timestamp(),%s,'system',session_user,%s,'allow','operator_grants',%s::jsonb)""",
                     (new_id("audit_event"), tenant, ACTION, json.dumps(detail)))
        conn.execute("RESET ROLE")
        return dict(plan, applied=True)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Refused("INVALID_INPUT")


def main(argv=None):
    parser = Parser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--apply", action="store_true")
    action = parser.add_mutually_exclusive_group()
    for name in ("grant", "revoke"):
        action.add_argument("--" + name, choices=KERNEL + ADMIN, action="append")
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--user-id", required=True)
    parser.add_argument("--person-id")
    parser.add_argument("--reason")
    parser.add_argument("--confirm")
    try:
        args = parser.parse_args(argv)
        if len(args.grant or args.revoke or []) > 1 or args.apply and not args.confirm:
            raise Refused("INVALID_INPUT")
        if not os.environ.get("INV_PROVISION_DSN"):
            raise Refused("DSN_REQUIRED")
        with psycopg.connect(os.environ["INV_PROVISION_DSN"], autocommit=True) as conn:
            result = provision(conn, args.tenant, args.user_id, grant=(args.grant or [None])[0],
                               revoke=(args.revoke or [None])[0], person_id=args.person_id,
                               apply=args.apply, confirm=args.confirm, reason=args.reason)
        print(json.dumps(result))
        return 0
    except Refused as exc:
        print(json.dumps({"refused": str(exc)}))
    except (psycopg.Error, ValueError, OSError):
        print('{"refused":"CHECK_CONNECTION_AND_INPUT"}')
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
