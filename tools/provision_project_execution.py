"""Operator command: a project's Node, its result storage and its CPU and memory ceilings.

Set INV_PROVISION_DSN outside shell history. Run --check first: it changes nothing, shows
every value before and after, and prints the code that --apply needs. An apply whose
starting values differ from the ones shown is refused; repeating a finished one does nothing.
This starts no work and gives nobody permission to request or approve it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from saintvision.ids import new_id  # noqa: E402

ID = "[0-9A-HJKMNP-TV-Z]{26}"
MAX_BYTES = 2**53 - 1
ACTION = "project.execution.provision"


class Refused(ValueError):
    """A public, credential-free refusal: one stable code and one sentence."""

    def __init__(self, *blockers):
        super().__init__("; ".join(text for _, text in blockers))
        self.blockers = [{"code": code, "message": text} for code, text in blockers]


def target(tenant, project, *, assign=None, unassign=None, quota=None, cpu=None, memory=None):
    try:
        tenant = str(UUID(tenant))
    except (ValueError, TypeError, AttributeError):
        raise Refused(("INPUT", "테넌트 ID 형식이 아닙니다.")) from None
    if not re.fullmatch("prj_" + ID, project or ""):
        raise Refused(("INPUT", "프로젝트 ID 형식이 아닙니다."))
    node = assign or unassign
    if (assign and unassign) or (node is None and quota is None and cpu is None and memory is None):
        raise Refused(("INPUT", "노드 배정, 배정 해제, 저장 한도, 자원 상한 가운데 할 일을 정해 주세요. 배정과 해제는 함께 할 수 없습니다."))
    if node is not None and not re.fullmatch("nod_" + ID, node):
        raise Refused(("INPUT", "노드 ID 형식이 아닙니다."))
    if (cpu is None) != (memory is None):
        raise Refused(("INPUT", "자원 상한은 CPU와 메모리를 함께 적어 주세요."))
    if any(value is not None and (type(value) is not int or not 1 <= value <= MAX_BYTES) for value in (quota, cpu, memory)):
        raise Refused(("INPUT", "저장 한도와 자원 상한은 1 이상의 정수로 적어 주세요."))
    return {"tenant": tenant, "project": project, "node": node,
            "assigned": None if node is None else assign is not None, "quota": quota, "cpu": cpu, "memory": memory}


def _node(one, conn, t, lock):
    """The Node's assignment, and why it cannot be changed as asked."""
    tenant, project, node = t["tenant"], t["project"], t["node"]
    # Admission locks the Node before its project membership; so does this.
    row = one("SELECT status,recovery_epoch=(SELECT epoch FROM inv.control_epoch WHERE singleton) FROM inv.nodes"
              " WHERE tenant_id=%s AND node_id=%s", (tenant, node), "UPDATE" if lock else None)
    if not row:
        return None, {}, [("NODE_NOT_FOUND", "이 테넌트에 등록된 노드가 아닙니다.")]
    member = one("SELECT enabled FROM inv.project_nodes WHERE tenant_id=%s AND project_id=%s AND node_id=%s",
                 (tenant, project, node), "UPDATE" if lock else None)
    before = bool(member and member[0])
    if not t["assigned"]:
        work = dict(zip(("activeLeases", "pendingDeliveries", "unsettledRuns", "activeSessions"), one("""SELECT
            (SELECT count(*) FROM inv.resource_leases l JOIN inv.resources r USING(tenant_id,resource_id)
              WHERE l.released_at IS NULL AND l.tenant_id=%(t)s AND r.node_id=%(n)s AND l.project_id=%(p)s),
            (SELECT count(*) FROM inv.execution_deliveries WHERE phase IN ('queued','uncertain')
              AND tenant_id=%(t)s AND node_id=%(n)s AND project_id=%(p)s),
            (SELECT count(*) FROM inv.runs u WHERE u.tenant_id=%(t)s AND u.project_id=%(p)s
              AND u.state NOT IN ('succeeded','failed','cancelled')
              AND EXISTS(SELECT 1 FROM inv.tool_claims c WHERE (c.tenant_id,c.run_id)=(u.tenant_id,u.run_id) AND c.node_id=%(n)s)),
            (SELECT count(*) FROM inv.execution_sessions WHERE node_state<>'stopped'
              AND tenant_id=%(t)s AND node_id=%(n)s AND project_id=%(p)s)""",
            {"t": tenant, "n": node, "p": project})))
        busy = before and any(work.values())
        return before, work, [("NODE_BUSY", "이 프로젝트의 작업이 아직 이 노드에 남아 있습니다. 끝나거나 멈춘 것이 확인된 뒤 해제하세요.")] if busy else []
    blockers = []
    if row[0] != "online":
        blockers.append(("NODE_STOPPED", f"노드가 작업을 받을 수 있는 상태가 아닙니다(현재 {row[0]})."))
    elif not row[1]:
        blockers.append(("NODE_NOT_READMITTED", "복구 뒤에 다시 받아들인 노드가 아닙니다."))
    channel = one("SELECT enabled FROM inv.node_channels WHERE tenant_id=%s AND node_id=%s", (tenant, node))
    if channel and not channel[0]:
        blockers.append(("NODE_CHANNEL_CLOSED", "노드의 연결 인증이 취소되어 있습니다."))
    retired = one("SELECT 1 FROM public.nodes WHERE tenant_id=%s AND node_id=%s AND status='retired'", (tenant, node))
    # This table exists only where the device transition is installed.
    if not retired and conn.execute("SELECT to_regclass('sv_transition.membership_withdrawals')").fetchone()[0]:
        retired = one("SELECT 1 FROM sv_transition.membership_withdrawals WHERE tenant=%s AND removed_node=%s", (tenant, node))
    if retired:
        blockers.append(("NODE_WITHDRAWN", "탈퇴한 노드입니다."))
    return before, {}, blockers


def _plan(conn, t, *, lock=False):
    conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (t["tenant"],))

    def one(query, values=(), strength=None):
        return conn.execute(query + (f" FOR {strength}" if strength else ""), values).fetchone()

    tenant, project = t["tenant"], t["project"]
    share = "SHARE" if lock else None
    # The same first lock as every execution transaction.
    one("SELECT 1 FROM inv.tenant_controls WHERE tenant_id=%s", (tenant,), share)
    # A reservation that sees no ceiling yet holds this lock; setting the first one waits for it.
    mutex = "NO KEY UPDATE" if t["cpu"] is not None else "KEY SHARE"
    if not one("SELECT 1 FROM inv.projects WHERE tenant_id=%s AND project_id=%s", (tenant, project), mutex if lock else None):
        raise Refused(("PROJECT_NOT_FOUND", "이 테넌트의 실행 서버에 연결된 프로젝트가 아닙니다. 프로젝트 생성과 계정 연결을 먼저 확인하세요."))
    blockers = []
    if not one("SELECT pg_has_role(current_user,'inv_app','SET')")[0]:
        blockers.append(("AUDIT_ROLE_MISSING", "접속한 DB 계정이 감사 기록에 쓰는 inv_app 역할로 바꿀 수 없습니다."))
    # Forced row security hides these rows without an error; an unseen row must not read as absent.
    if any(one("SELECT row_security_active('public.projects'),row_security_active('public.nodes')")):
        blockers.append(("ACCOUNT_CANNOT_SEE", "접속한 DB 계정에 업무 프로젝트와 노드의 행이 가려져 있어 종료나 탈퇴 여부를 확인할 수 없습니다."))
    status = one("SELECT status FROM public.projects WHERE tenant_id=%s AND project_id=%s", (tenant, project), share)
    link = one("SELECT enabled FROM inv.business_projects WHERE tenant_id=%s AND project_id=%s", (tenant, project), share)
    # Taking a Node away from a closed project stays possible.
    if (t["assigned"] or t["quota"] is not None or t["cpu"] is not None) and (
            (status and status[0] != "active") or (link and not (status and link[0]))):
        blockers.append(("PROJECT_CLOSED", "사용 중인 프로젝트가 아닙니다."))
    before, after, work = {}, {}, {}
    # Reservations lock the ceiling before the Node.
    if t["cpu"] is not None:
        row = one("SELECT cpu_millis,memory_bytes FROM inv.project_resource_limits WHERE tenant_id=%s AND project_id=%s",
                  (tenant, project), "UPDATE" if lock else None)
        before["cpuMillis"], before["memoryBytes"] = row or (None, None)
        after["cpuMillis"], after["memoryBytes"] = t["cpu"], t["memory"]
        used = one("""SELECT coalesce(sum(l.amount) FILTER(WHERE r.kind='cpu'),0),
            coalesce(sum(l.amount) FILTER(WHERE r.kind='memory'),0)
            FROM inv.resource_leases l JOIN inv.resources r USING(tenant_id,resource_id)
            WHERE l.tenant_id=%s AND l.project_id=%s AND l.released_at IS NULL""", (tenant, project))
        work["reservedCpuMillis"], work["reservedMemoryBytes"] = map(int, used)
        if t["cpu"] < used[0] or t["memory"] < used[1]:
            blockers.append(("CEILING_BELOW_USE", f"지금 CPU {used[0]}밀리코어와 메모리 {used[1]}바이트가 예약되어 있어 그보다 작게 줄일 수 없습니다."))
    # Match compile_plan: lock the resource ceiling, then the budget, then the Node.
    if t["quota"] is not None:
        budget = one("SELECT quota_bytes FROM inv.storage_budgets WHERE tenant_id=%s AND project_id=%s",
                     (tenant, project), "UPDATE" if lock else None)
    if t["node"] is not None:
        before["nodeAssigned"], found_work, found = _node(one, conn, t, lock)
        work.update(found_work)
        after["nodeAssigned"] = t["assigned"]
        blockers += found
    if t["quota"] is not None:
        # Uploads add their bytes under the lock just taken.
        if any(one("""SELECT row_security_active('inv.storage_objects'),
                   row_security_active('inv.user_uploads'),row_security_active('inv.user_upload_parts')""")):
            if not any(code=="ACCOUNT_CANNOT_SEE" for code,_ in blockers):
                blockers.append(("ACCOUNT_CANNOT_SEE", "Storage reservations are not fully visible."))
            used = None
        else:
            used = int(one("SELECT coalesce(sum(size_bytes),0) FROM inv.storage_objects"
                           " WHERE tenant_id=%s AND project_id=%s AND state<>'deleted'", (tenant, project))[0])
            # Keep this predicate aligned with inv.user_uploads.project_storage_used. The operator
            # can see all tenants, so scope both the upload and its attempts.
            used += int(one("""SELECT coalesce(sum(u.size_bytes),0) FROM inv.user_uploads u
                WHERE u.tenant_id=%s AND u.project_id=%s AND
                  (u.state IN ('uploading','verifying','ready') OR EXISTS (
                    SELECT FROM inv.user_upload_parts p
                    WHERE (p.tenant_id,p.project_id,p.upload_id)=(u.tenant_id,u.project_id,u.upload_id)
                    AND p.phase<>'closed'))""", (tenant, project))[0])
        before["quotaBytes"], after["quotaBytes"] = budget and budget[0], t["quota"]
        work["usedBytes"] = used
        if used is not None and t["quota"] < used:
            blockers.append(("QUOTA_BELOW_USE", f"이미 {used}바이트를 쓰고 있어 그보다 작게 줄일 수 없습니다."))
    changes = [name for name in after if after[name] != before[name]]
    seen = json.dumps([t, before], sort_keys=True, separators=(",", ":"))
    return {"scope": "project-execution-provisioning", "tenantId": tenant, "projectId": project, "nodeId": t["node"],
            "before": before, "after": after, "observed": work, "changes": changes, "blockers": [
                {"code": code, "message": text} for code, text in blockers],
            "confirm": hashlib.sha256(seen.encode()).hexdigest()[:16] if changes and not blockers else None}


def inspect(conn, t):
    """What an apply would change. Reads only, and is never permission for a later apply."""
    with conn.transaction():
        conn.execute("SET TRANSACTION READ ONLY")
        return _plan(conn, t)


def apply(conn, t, *, reason, confirm=None):
    """Check again under locks, then change and record everything or nothing."""
    if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 300 or not reason.isprintable():
        raise Refused(("INPUT", "바꾸는 이유를 한 줄, 300자 안으로 적어 주세요."))
    with conn.transaction():
        conn.execute("SET LOCAL lock_timeout='5s'")
        # Two operators creating the same missing row wait for each other here.
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                     (f"project-execution:{t['tenant']}:{t['project']}",))
        plan = _plan(conn, t, lock=True)
        if plan["blockers"]:
            raise Refused(*((b["code"], b["message"]) for b in plan["blockers"]))
        if not plan["changes"]:
            return {**plan, "applied": False, "auditId": None}
        if confirm != plan["confirm"]:
            raise Refused(("CONFIRM", "확인한 뒤 값이 달라졌거나 확인 코드가 없습니다. --check를 다시 실행하고 그 코드를 넣어 주세요."))
        scope = (t["tenant"], t["project"])
        if "nodeAssigned" in plan["changes"]:
            conn.execute("""INSERT INTO inv.project_nodes(tenant_id,project_id,node_id,enabled) VALUES(%s,%s,%s,%s)
                ON CONFLICT(tenant_id,project_id,node_id) DO UPDATE SET enabled=EXCLUDED.enabled""",
                         (*scope, t["node"], t["assigned"]))
        if "quotaBytes" in plan["changes"]:
            conn.execute("""INSERT INTO inv.storage_budgets(tenant_id,project_id,quota_bytes) VALUES(%s,%s,%s)
                ON CONFLICT(tenant_id,project_id) DO UPDATE SET quota_bytes=EXCLUDED.quota_bytes""", (*scope, t["quota"]))
        if {"cpuMillis", "memoryBytes"} & set(plan["changes"]):
            # The table's own guard accepts a first row or the next version, never an upsert.
            query = ("INSERT INTO inv.project_resource_limits(cpu_millis,memory_bytes,tenant_id,project_id) VALUES(%s,%s,%s,%s)"
                     if plan["before"]["cpuMillis"] is None else
                     "UPDATE inv.project_resource_limits SET cpu_millis=%s,memory_bytes=%s,version=version+1"
                     " WHERE tenant_id=%s AND project_id=%s")
            conn.execute(query, (t["cpu"], t["memory"], *scope))
        audit = new_id("audit_event")
        detail = {"nodeId": t["node"], "before": plan["before"], "after": plan["after"], "reason": reason.strip()}
        operator = conn.execute("SELECT session_user::text").fetchone()[0]
        # The tenant's append-only log is written with the application's own narrow right.
        conn.execute("SET LOCAL ROLE inv_app")
        conn.execute("""INSERT INTO public.audit_events(event_id,occurred_at,tenant_id,actor_type,actor_id,action,
            outcome,target_type,target_id,detail) VALUES(%s,clock_timestamp(),%s,'system',%s,%s,'allow','project',%s,%s::jsonb)""",
                     (audit, t["tenant"], operator, ACTION, t["project"], json.dumps(detail, ensure_ascii=False)))
        conn.execute("RESET ROLE")
        return {**plan, "applied": True, "auditId": audit}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dsn-env", default="INV_PROVISION_DSN", help="environment variable holding the schema-owner DSN")
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--project", required=True)
    node = parser.add_mutually_exclusive_group()
    node.add_argument("--assign-node")
    node.add_argument("--unassign-node")
    parser.add_argument("--quota-bytes", type=int, help="room for the project's results; there is no default")
    parser.add_argument("--cpu-millis", type=int, help="most CPU the project may reserve at once; needs --memory-bytes")
    parser.add_argument("--memory-bytes", type=int, help="most memory the project may reserve at once; needs --cpu-millis")
    parser.add_argument("--reason")
    parser.add_argument("--confirm", help="the code printed by --check")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    import psycopg

    def refuse(blockers, **more):
        print(json.dumps({"refused": blockers, **more}, ensure_ascii=False), file=sys.stderr)
        return 2

    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        t = target(args.tenant, args.project, assign=args.assign_node, unassign=args.unassign_node, quota=args.quota_bytes,
                   cpu=args.cpu_millis, memory=args.memory_bytes)
        dsn = os.environ.get(args.dsn_env)
        if not dsn:
            raise Refused(("INPUT", "데이터베이스 접속 환경 변수가 없습니다."))
        with psycopg.connect(dsn, autocommit=True) as conn:
            result = apply(conn, t, reason=args.reason, confirm=args.confirm) if args.apply else inspect(conn, t)
    except Refused as exc:
        return refuse(exc.blockers)
    except psycopg.Error as exc:
        return refuse([{"code": "DATABASE", "message": "데이터베이스 작업이 실패했고 아무것도 바뀌지 않았습니다."}], sqlstate=exc.sqlstate)
    print(json.dumps(result, ensure_ascii=False))
    return 2 if result["blockers"] else 1 if args.check and result["changes"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
