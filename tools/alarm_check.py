"""Evaluate the alarms GOV-ALERT-001 defines that a database can answer.

The alarm table in ``40_Governance/알람 라우팅과 대응 주체.md`` fixed the
conditions, severities and first responder for each alarm and left the channel
and the people as ``unknown`` pending a decision. Nothing evaluates a condition,
so the detection step the security guide's incident response starts from does
not currently happen at all. This is the detection layer, not the routing one:
it decides whether a condition holds. It does not deliver anywhere, because
GOV-ALERT-001 leaves the channel ``unknown`` and routing a P1 to a guess is
worse than printing it.

Recovered 2026-09-21 from the unmerged ``review/claude-account-results`` work
(commit 00b1159), not by cherry-pick: integration moved, so every table and
column below was re-verified against the current tree, the spec was re-read,
and the decision logic was split into pure functions so that *both* sides —
a condition firing when true and staying quiet when false — are testable
without a database. A tool that always fired would pass a one-sided test.

Two node tables exist: the kernel ``inv.nodes`` (status ``online``/``offline``,
``heartbeat_at``, ``clock_skew_seconds``; defined in
``services/control-plane/src/inv/migrations/0001_core.sql``) and the saintvision
``public.nodes`` (status ``active``…, ``last_heartbeat_at``). Node liveness and
clock skew here read the kernel table, which is where heartbeats land.

Clock skew (activated 2026-09-22, decision #7 option A, ERR-DESIGN-007 v2.0.0):
the kernel already excludes a node from scheduling, placement, leases and
containment when ``clock_skew_seconds`` is NULL, non-finite or ``abs(...) > 5``
(``inv/scheduler.py`` ``_eligible``, ``inv/leases.py``, ``inv/dispatch.py``).
The routed P2 alarm is an *independent mirror* of that predicate over
``status='online'`` nodes (the kernel keeps its own Python check and four SQL
predicates; nothing shares code with this tool, so the two CAN drift --
``tests/test_alarm_check.py::test_alarm_limit_matches_every_kernel_predicate``
pins them together) so that "why is this node never scheduled" becomes visible to 인프라
instead of staying a silent runtime filter. Offline/draining/quarantined nodes
are the 이탈 alarm's business, not this one's.

**Says plainly which alarms it cannot evaluate and why.** A tool that printed
"no alarms" while silently omitting every latency and error rate would read as
"the system is healthy" when it means "the four things I can see are fine".

**Zero rows is not evidence of zero problems.** Every table below has row level
security, so an ordinary account reads none of its rows -- without an error --
unless the tenant is set and a policy applies to that account. Before a count is
believed, ``row_access`` establishes that this account can see the rows. If it
cannot, the alarm is ``unknown``, never ``ok``. The same holds when nothing was
recorded: no backup record is not a successful backup.

An account that bypasses row security sees every tenant. Any other account needs
``--tenant``, and then the report covers that tenant only.

Read-only.

Usage:
    python tools/alarm_check.py --dsn DSN [--tenant UUID] [--json]

Exit: 1 if anything is firing; otherwise 2 if anything could not be determined,
or the database could not be read at all; 0 only when every alarm evaluated here
was determined and is quiet.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

#: Alarms from GOV-ALERT-001 this tool cannot decide, with the reason. Listed
#: rather than omitted: an operator reading "nothing is firing" needs to know
#: how much of the table that sentence covers.
NOT_EVALUABLE: tuple[tuple[str, str, str], ...] = (
    ("비밀 원문 노출 탐지", "P1", "needs the redaction detector's output over live traffic"),
    ("정책 우회 또는 승인 없는 L2/L3 실행", "P1", "needs policy decision records over live traffic"),
    ("Evidence 기록 실패", "P1", "needs a write-failure counter; a database cannot report writes it never received"),
    ("OPA 응답 실패·타임아웃", "P1", "needs the policy engine's own metrics"),
    ("중복 부수 효과 탐지", "P1", "needs execution-side idempotency counters"),
    ("Control Plane 오류율", "P1/P2", "needs request metrics over a 5 minute window"),
    ("스케줄 결정 P95", "P2", "needs scheduler latency samples"),
    ("정책 결정 P95", "P2", "needs policy latency samples"),
    ("Run 이벤트 전달 P95", "P2", "needs delivery latency samples"),
    ("아티팩트 검증 대기 적체", "P2", "needs a verification-queue depth metric, not a table a DB keeps"),
    ("캐시 적중률 하락 / 버킷 용량 추세 / lock wait 증가", "P3", "trend alarms need a metrics history"),
)

#: Alarms whose data exists but which governance has NOT activated. Empty since
#: 2026-09-22: decision #7 (option A) adopted the ERR-DESIGN-007 revision and
#: activated ``Node 시각 스큐 한도 초과`` as a routed P2 alarm (see
#: ``clock_skew_alarm``). The tuple stays so the report keeps declaring the
#: bucket (a reader must be able to see "0 gated", not wonder whether the
#: category was dropped).
GOVERNANCE_GATED: tuple[tuple[str, str, str], ...] = ()

#: Kernel runtime eligibility limit (seconds). ERR-DESIGN-007 제3조: the kernel
#: predicate is ``clock_skew_seconds IS NOT NULL AND is_finite AND abs(...) <= 5``.
#: Changing this constant does NOT change the kernel; it would only make the
#: alarm disagree with the guard, which is the one thing it must not do.
CLOCK_SKEW_LIMIT_SECONDS = Decimal(5)


# --- Pure decision functions (no database; this is what the tests exercise) ---

def skew_outside_limit(value: Decimal | float | int | None, limit: Decimal = CLOCK_SKEW_LIMIT_SECONDS) -> bool:
    """Mirror of the kernel eligibility predicate (``inv/scheduler.py``):
    unmeasured (None), non-finite, or ``abs(value) > limit`` → outside.
    Exactly ``limit`` is inside: the guard is ``<= 5``, so the alarm is ``> 5``."""
    if value is None:
        return True
    skew = value if isinstance(value, Decimal) else Decimal(str(value))
    if not skew.is_finite():
        return True
    return abs(skew) > limit


def clock_skew_alarm(online_nodes: list[tuple[str, Decimal | None]]) -> dict[str, Any]:
    """``Node 시각 스큐 한도 초과`` (GOV-ALERT-001 P2, first responder 인프라).

    ``online_nodes`` is ``[(node_id, clock_skew_seconds), ...]`` for nodes whose
    status is ``online``. Fires iff at least one is unmeasured or outside ±5s
    (ERR-DESIGN-007 제4조 2항); clears on the next heartbeat that lands inside
    (제4조 3항) because it is recomputed from the current row, not latched.
    """
    offending = [
        (node_id, "unmeasured" if skew is None else f"{skew}s")
        for node_id, skew in online_nodes
        if skew_outside_limit(skew)
    ]
    shown = ", ".join(f"{node_id}={why}" for node_id, why in offending[:10])
    more = f" (+{len(offending) - 10} more)" if len(offending) > 10 else ""
    detail = (
        f"{len(offending)} online node(s) unmeasured or outside ±{CLOCK_SKEW_LIMIT_SECONDS}s "
        f"of {len(online_nodes)} online; kernel already excludes them from scheduling"
        + (f": {shown}{more}" if offending else "")
    )
    return count_alarm("Node 시각 스큐 한도 초과", "P2", "인프라", len(offending), detail)


def count_alarm(name: str, severity: str, responder: str, count: int, detail: str) -> dict[str, Any]:
    """Fires iff ``count > 0``. The quiet side (count == 0 → not firing) is the
    half a one-sided test would miss, so it is asserted explicitly."""
    return {
        "alarm": name,
        "severity": severity,
        "firstResponder": responder,
        "firing": count > 0,
        "status": "firing" if count > 0 else "ok",
        "detail": detail,
    }


def unknown_alarm(name: str, severity: str, responder: str, why: str) -> dict[str, Any]:
    """Not firing and not ok: the condition could not be determined."""
    return {**count_alarm(name, severity, responder, 0, why), "status": "unknown"}


def checksum_alarm(mismatches: int, unchecked: int) -> dict[str, Any]:
    """A mismatch fires. Without one, an active folder nobody checked is unknown."""
    name = ("체크섬 불일치", "P1", "Storage 운영")
    detail = f"{mismatches} mismatch(es) in folder checks over the last 7 days"
    if unchecked:
        detail += f"; {unchecked} active folder(s) not checked in that time"
        if not mismatches:
            return unknown_alarm(*name, detail)
    return count_alarm(*name, mismatches, detail)


def backup_alarm(backups: int, unverified: int, drills: int, failed_drills: int) -> dict[str, Any]:
    """A recorded failure fires. Without one, a missing record is unknown, not ok."""
    name = ("백업 실패 또는 복원 스모크 실패", "P2", "DB 운영")
    detail = (
        f"{unverified} unverified of {backups} backup record(s), "
        f"{failed_drills} non-passed of {drills} drill record(s)"
    )
    missing = [what for what, count in (("backup", backups), ("restore drill", drills)) if not count]
    if missing and not unverified + failed_drills:
        return unknown_alarm(*name, f"{detail}; no {' and no '.join(missing)} was ever recorded")
    return count_alarm(*name, unverified + failed_drills, detail)


def exit_code(report: dict[str, Any]) -> int:
    return 1 if report["firing"] else 2 if report["unknown"] else 0


def partition_alarm(table: str, latest_bound: dt.datetime | None, now: dt.datetime) -> dict[str, Any]:
    """Runway to a range-partitioned table's last upper bound.

    <30 days → P1 (or already failing when no partition covers now); <60 → P2;
    otherwise not firing. "잔여 <1개월" is meant to be runway, not the outage:
    the P1 must warn *before* inserts start refusing, not announce that they have.
    """
    remaining = (latest_bound - now).days if latest_bound else -1
    if latest_bound is None:
        where = "no partition covers this month; inserts are failing now"
    else:
        where = f"{remaining} day(s) of runway; partitions run to {latest_bound:%Y-%m-%d}"
    if remaining < 30:
        return count_alarm(f"{table} partition 잔여 <1개월", "P1", "DB 운영", 1, where)
    if remaining < 60:
        return count_alarm(f"{table} partition 잔여 <2개월", "P2", "DB 운영", 1, where)
    return count_alarm(f"{table} partition 잔여", "P1/P2", "DB 운영", 0, where)


def coverage_summary(evaluated: int, not_evaluable: int, gated: int) -> str:
    """Describe observation coverage without inventing a spec row count.

    GOV-ALERT-001 contains condition rows that collapse into the same runtime
    data family (for example partition runway thresholds and duplicate
    severity rows).  Counting the collapsed runtime entries as if they were
    the specification's rows produces a false denominator.  Report the three
    observable buckets instead.
    """
    return (
        f"{evaluated} evaluated data families; {not_evaluable} conditions not "
        f"evaluated here; {gated} governance-gated conditions"
    )


# --- Thin database layer: measure, then hand each measurement to the deciders ---

#: The only policy condition under which "no rows" means "this tenant has none".
#: Any other condition could hide rows this tool would then report as absent.
TENANT_POLICY = "(tenant_id = (NULLIF(current_setting('inv.tenant_id'::text, true), ''::text))::uuid)"


def row_access(connection: Any, table: str, tenant: str | None, *, contribution_counts=False) -> str | None:
    """Why this account cannot be trusted to see ``table``'s rows; None if it can."""
    from sqlalchemy import text

    found = connection.execute(
        text(
            "SELECT c.oid, has_schema_privilege(c.relnamespace, 'USAGE') "
            "AND has_table_privilege(c.oid, 'SELECT') AS readable "
            "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname || '.' || c.relname = :table"
        ),
        {"table": table},
    ).one_or_none()
    if found is None:
        return f"{table} does not exist"
    if not found.readable:
        # 0037 grants the kernel just the columns used by the unchecked-folder
        # count. Require every one and retain the full tenant policy check.
        if not (contribution_counts and table == "public.storage_contributions" and all(
            connection.execute(
                text("SELECT has_column_privilege(:oid, :column, 'SELECT')"),
                {"oid": found.oid, "column": column},
            ).scalar_one() for column in ("tenant_id", "contribution_id", "status")
        )):
            return f"this account may not read {table}"
    if not connection.execute(text("SELECT row_security_active(:oid)"), {"oid": found.oid}).scalar_one():
        return None
    if not tenant:
        return f"row security hides {table} from this account; name a --tenant"
    policies = connection.execute(
        text(
            "SELECT polpermissive AS permissive, pg_get_expr(polqual, polrelid) AS condition "
            "FROM pg_policy WHERE polrelid = :oid AND polcmd IN ('r', '*') AND EXISTS ("
            "SELECT 1 FROM unnest(polroles) AS role "
            "WHERE role = 0 OR pg_has_role(current_user, role, 'USAGE'))"
        ),
        {"oid": found.oid},
    ).all()
    if not all(p.permissive for p in policies) or not any(p.condition == TENANT_POLICY for p in policies):
        return f"no row security policy lets this account see all of the tenant's rows in {table}"
    return None


def tenant_problem(connection: Any, tenant: str | None) -> str | None:
    """A mistyped tenant has no rows either, so the tenant itself must be found."""
    from sqlalchemy import text

    if not tenant:
        return None
    problem = row_access(connection, "inv.tenants", tenant)
    if problem:
        return f"the tenant cannot be confirmed: {problem}"
    known = connection.execute(
        text("SELECT EXISTS (SELECT 1 FROM inv.tenants WHERE tenant_id = :tenant)"), {"tenant": tenant}
    ).scalar_one()
    return None if known else "the named tenant does not exist"

def evaluate(dsn: str, tenant: str | None, now: dt.datetime, *, kernel_only=False) -> dict[str, Any]:
    from sqlalchemy import create_engine, text

    from saintvision.db.partitions import partition_status

    url = dsn
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://") :]
    engine = create_engine(url, future=True)
    alarms: list[dict[str, Any]] = []
    try:
        with engine.connect() as connection:
            for status in partition_status(connection, now=now):
                alarms.append(partition_alarm(status.table, status.latest_bound, now))

            # Row security reads this setting; it lasts for this transaction only.
            connection.execute(
                text("SELECT set_config('inv.tenant_id', :tenant, true)"), {"tenant": tenant or ""}
            )
            no_tenant = tenant_problem(connection, tenant)

            def blocked(*tables: str) -> str | None:
                if kernel_only and tables == ("public.backup_records", "public.recovery_drills"):
                    return "daily-business-check"
                return no_tenant or next(
                    filter(None, (row_access(connection, table, tenant, contribution_counts=kernel_only) for table in tables)), None
                )

            scope = "AND tenant_id = :tenant" if tenant else ""
            params: dict[str, Any] = {"tenant": tenant} if tenant else {}
            recent = {**params, "since": now - dt.timedelta(days=7)}

            why = blocked("public.storage_checks", "public.storage_contributions")
            if why:
                alarms.append(unknown_alarm("체크섬 불일치", "P1", "Storage 운영", why))
            else:
                mismatches = connection.execute(
                    text(
                        "SELECT coalesce(sum(mismatch_count),0) FROM public.storage_checks "
                        f"WHERE checked_at >= :since {scope}"
                    ),
                    recent,
                ).scalar_one()
                unchecked = connection.execute(
                    text(
                        "SELECT count(*) FROM public.storage_contributions f WHERE status = 'active' "
                        f"{scope} AND NOT EXISTS (SELECT 1 FROM public.storage_checks k "
                        "WHERE k.tenant_id = f.tenant_id AND k.contribution_id = f.contribution_id "
                        "AND k.checked_at >= :since)"
                    ),
                    recent,
                ).scalar_one()
                alarms.append(checksum_alarm(int(mismatches), int(unchecked)))

            why = blocked("public.backup_records", "public.recovery_drills")
            if why:
                alarms.append(unknown_alarm("백업 실패 또는 복원 스모크 실패", "P2", "DB 운영", why))
            else:
                backups = connection.execute(
                    text(
                        "SELECT count(*), count(*) FILTER (WHERE NOT verified) "
                        f"FROM public.backup_records WHERE true {scope}"
                    ),
                    params,
                ).one()
                # 0036 constrains a drill to met_targets only when outcome='passed';
                # anything not 'passed' (failed, aborted) is a failed restore smoke.
                drills = connection.execute(
                    text(
                        "SELECT count(*), count(*) FILTER (WHERE outcome <> 'passed') "
                        f"FROM public.recovery_drills WHERE true {scope}"
                    ),
                    params,
                ).one()
                alarms.append(backup_alarm(*backups, *drills))

            why = blocked("inv.nodes")
            if why:
                alarms.append(unknown_alarm("Node 이탈 감지 지연", "P2", "인프라", why))
                alarms.append(unknown_alarm("Node 시각 스큐 한도 초과", "P2", "인프라", why))
            else:
                # Kernel node table: status 'online', heartbeat_at (not last_heartbeat_at).
                stale = connection.execute(
                    text(
                        "SELECT count(*) FROM inv.nodes WHERE status = 'online' "
                        f"AND heartbeat_at < clock_timestamp() - interval '60 seconds' {scope}"
                    ),
                    params,
                ).scalar_one()
                alarms.append(
                    count_alarm(
                        "Node 이탈 감지 지연", "P2", "인프라", int(stale),
                        f"{stale} node(s) still marked online with no heartbeat for over 60s",
                    )
                )

                # Measure, then decide in Python: the SQL only selects online nodes;
                # NULL/non-finite/abs>5 is decided by skew_outside_limit. That is the
                # alarm's single boundary -- the kernel has its own copies, which a
                # test pins to the same value; this tool cannot make them agree by itself.
                online_nodes = [
                    (row[0], row[1])
                    for row in connection.execute(
                        text(
                            "SELECT node_id, clock_skew_seconds FROM inv.nodes "
                            f"WHERE status = 'online' {scope} ORDER BY node_id"
                        ),
                        params,
                    ).all()
                ]
                alarms.append(clock_skew_alarm(online_nodes))
    finally:
        engine.dispose()

    firing = [a for a in alarms if a["firing"]]
    return {
        "evaluatedAt": now,
        "alarms": alarms,
        "firing": firing,
        "unknown": [a for a in alarms if a["status"] == "unknown"],
        "tenant": tenant,
        "notEvaluable": [
            {"alarm": name, "severity": severity, "reason": reason}
            for name, severity, reason in NOT_EVALUABLE
        ],
        "governanceGated": [
            {"alarm": name, "severity": severity, "reason": reason}
            for name, severity, reason in GOVERNANCE_GATED
        ],
        # Never "healthy". This tool saw part of the table.
        "coverage": coverage_summary(
            len(alarms), len(NOT_EVALUABLE), len(GOVERNANCE_GATED)
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate GOV-ALERT-001 alarms a database can answer.")
    parser.add_argument("--dsn", required=True)
    parser.add_argument(
        "--tenant", type=lambda value: str(uuid.UUID(value)),
        help="limit the report to one tenant; required for an account under row security",
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    try:
        report = evaluate(args.dsn, args.tenant, dt.datetime.now(dt.timezone.utc))
    except Exception as error:  # the message can carry the DSN, so only the type is shown
        print(f"UNKNOWN: the database could not be read ({type(error).__name__}).", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report, indent=2, default=str))
        return exit_code(report)

    for alarm in report["alarms"]:
        mark = {
            "firing": f"{alarm['severity']:5} FIRING", "unknown": f"{alarm['severity']:5} UNKNOWN", "ok": "      ok    ",
        }[alarm["status"]]
        print(f"  {mark}  {alarm['alarm']}: {alarm['detail']}")
        if alarm["firing"]:
            print(f"                first responder: {alarm['firstResponder']}")

    if report["unknown"]:
        print(f"\n{len(report['unknown'])} alarm(s) could not be determined. That is not an ok.")
    print(f"\nScope: {'tenant ' + args.tenant if args.tenant else 'every tenant'}.")
    print(f"\n{report['coverage']}. Not evaluated here:")
    for entry in report["notEvaluable"]:
        print(f"  {entry['severity']:5} {entry['alarm']} — {entry['reason']}")
    for entry in report["governanceGated"]:
        print(f"  {entry['severity']:5} {entry['alarm']} — gated: {entry['reason']}")
    print(
        "\nNothing firing above does not mean the system is healthy: the alarms "
        "listed as not evaluated have not been checked by anything."
    )
    print(
        "No channel is implemented. GOV-ALERT-001 leaves the channel and the "
        "people as unknown, and routing a P1 to a guess is worse than printing it."
    )
    return exit_code(report)


if __name__ == "__main__":
    raise SystemExit(main())
