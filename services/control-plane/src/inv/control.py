"""Project-scoped browser boundary; trusted workers keep the execution authority."""

from .approvals import ApprovalStore
from .business_cancel import record_user_cancel
from .contracts import validate_contract
from .errors import DomainError
from .ids import new_id
from .leases import lock_run, lock_resources
from .reservations import reclaim_unclaimed
from .runs import RunStore, event, public
from .tracing import nonzero_id


APPROVALS = """SELECT a.*,ARRAY(SELECT v.actor_id FROM inv.approval_votes v WHERE v.tenant_id=a.tenant_id
    AND v.approval_id=a.approval_id AND v.decision='approve' ORDER BY v.decided_at,v.actor_id) AS approved_by
    FROM inv.approval_requests a WHERE a.project_id=%s"""


class Control:
    def __init__(self, database):
        self.db = database
        self.approvals = ApprovalStore(database)
        self.runs = RunStore(database)

    def grant(self, conn, principal, project, permission=None):
        from .business_auth import permission as business_permission

        validate_contract("ProjectId", project)
        row = conn.execute(
            "SELECT * FROM inv.project_grants WHERE project_id=%s AND subject_id=%s FOR SHARE",
            (project, principal.subject_id),
        ).fetchone()
        if (
            not row
            or not row["enabled"]
            or not (row["can_request"] or row["can_approve"])
            or (permission and not row[permission])
        ):
            raise DomainError("AUTH-0030", "Project permission is unavailable", 403)
        business = business_permission(conn, project, principal.subject_id, permission)
        effective = {
            name: bool(row[name] and (business is None or business[name]))
            for name in ("can_request", "can_approve")
        }
        if not any(effective.values()):
            raise DomainError("AUTH-0030", "Project permission is unavailable", 403)
        return effective

    def projects(self, principal):
        with self.db.transaction(principal.tenant_id) as conn:
            items = []
            for row in conn.execute(
                "SELECT project_id FROM inv.project_grants WHERE subject_id=%s AND enabled AND (can_request OR can_approve) ORDER BY project_id LIMIT 200",
                (principal.subject_id,),
            ).fetchall():
                try:
                    self.grant(conn, principal, row["project_id"])
                except DomainError as error:
                    if error.code != "AUTH-0030":
                        raise
                else:
                    items.append({"projectId": row["project_id"]})
            return {"items": items}

    def create(self, principal, project, key):
        with self.db.transaction(principal.tenant_id) as conn:
            # A new business project may not have a kernel row yet. Check its
            # current grant before the ledger's FK write, and on every replay.
            self.grant(conn, principal, project, "can_request")
            prior = self.approvals._ledger(conn, principal, project, "api.run.create", key, {})
            if prior is not None:
                validate_contract("ControlRunView", prior)
                return prior
            from .containment import require_execution

            require_execution(conn)
            row = conn.execute(
                "INSERT INTO inv.runs(tenant_id,project_id,run_id) VALUES(%s,%s,%s) RETURNING *",
                (principal.tenant_id, project, new_id("run")),
            ).fetchone()
            result = public(row)
            validate_contract("ControlRunView", result)
            event(conn, principal.tenant_id, row["run_id"], "inv.run.created", result)
            return self.approvals._save(conn, project, "api.run.create", key, result)

    def get(self, principal, project, run_id):
        validate_contract("RunId", run_id)
        with self.db.transaction(principal.tenant_id) as conn:
            self.grant(conn, principal, project)
            row = conn.execute(
                "SELECT * FROM inv.runs WHERE project_id=%s AND run_id=%s",
                (project, run_id),
            ).fetchone()
            if not row:
                raise DomainError("RES-0004", "Run not found", 404)
            active = conn.execute(
                """SELECT count(*) AS n FROM inv.resource_leases WHERE released_at IS NULL AND
                (run_id=%s OR run_id IN (SELECT s.run_id FROM inv.shard_commands s JOIN inv.shard_parents p USING(tenant_id,project_id,plan_id) WHERE p.run_id=%s))""",
                (run_id, run_id),
            ).fetchone()["n"]
            result = {
                **self._listed(conn, project, [row])[0],
                "resourceReleasePending": bool(active),
            }
            validate_contract("ControlRunDetail", result)
            return result

    @staticmethod
    def _listed(conn, project, rows):
        """Runs with when they were created and which Run they retry; the caller holds the project grant."""
        lineage = conn.execute(
            "SELECT child_run_id,parent_run_id FROM inv.model_retry_lineage WHERE project_id=%s AND child_run_id=ANY(%s)",
            (project, [r["run_id"] for r in rows]),
        ).fetchall()
        retried = {r["child_run_id"]: r["parent_run_id"] for r in lineage}
        return [
            {
                **public(r),
                "createdAt": r["created_at"].isoformat(),
                "retryOfRunId": retried.get(r["run_id"]),
            }
            for r in rows
        ]

    def list_runs(self, principal, project, *, after=None, limit=50):
        if after:
            validate_contract("RunId", after)
        if type(limit) is not int or not 1 <= limit <= 200:
            raise DomainError("VAL-0003", "Invalid page size", 422)
        with self.db.transaction(principal.tenant_id) as conn:
            self.grant(conn, principal, project)
            rows = conn.execute(
                "SELECT * FROM inv.runs WHERE project_id=%s AND (%s::text IS NULL OR run_id>%s) ORDER BY run_id LIMIT %s",
                (project, after, after, limit + 1),
            ).fetchall()
            result = {
                "items": self._listed(conn, project, rows[:limit]),
                "nextCursor": rows[limit - 1]["run_id"] if len(rows) > limit else None,
            }
            validate_contract("ControlRunPage", result)
            return result

    def list_approvals(self, principal, project, *, after=None, limit=50, run_id=None):
        from .approvals import view

        if after is not None:
            validate_contract("ApprovalId", after)
        if run_id is not None:
            validate_contract("RunId", run_id)
        if type(limit) is not int or not 1 <= limit <= 200:
            raise DomainError("VAL-0003", "Invalid page size", 422)
        with self.db.transaction(principal.tenant_id) as conn:
            self.grant(conn, principal, project)
            rows = conn.execute(
                APPROVALS + """
                AND (%s::text IS NULL OR approval_id>%s)
                AND (%s::text IS NULL OR run_id=%s)
                ORDER BY approval_id LIMIT %s""",
                (project, after, after, run_id, run_id, limit + 1),
            ).fetchall()
            result = {
                "items": [view(row) for row in rows[:limit]],
                "nextCursor": rows[limit - 1]["approval_id"] if len(rows) > limit else None,
            }
            validate_contract("ApprovalPage", result)
            return result

    def get_approval(self, principal, project, approval_id):
        from .approvals import view

        validate_contract("ApprovalId", approval_id)
        with self.db.transaction(principal.tenant_id) as conn:
            self.grant(conn, principal, project)
            row = conn.execute(
                APPROVALS + " AND a.approval_id=%s",
                (project, approval_id),
            ).fetchone()
            if not row:
                raise DomainError("RES-0004", "Approval not found", 404)
            return view(row)

    def shards(self, principal, project, run_id):
        from .shards import ShardRuntime

        validate_contract("RunId", run_id)
        with self.db.transaction(principal.tenant_id) as conn:
            self.grant(conn, principal, project)
            link = conn.execute(
                "SELECT plan_id FROM inv.shard_parents WHERE project_id=%s AND run_id=%s",
                (project, run_id),
            ).fetchone()
            if not link:
                raise DomainError("RES-0004", "Shard parent not found", 404)
            return ShardRuntime._status(conn, project, link["plan_id"])

    def cancel(self, principal, project, run_id, expected_version, key, *, trace_id=None):
        validate_contract("RunId", run_id)
        if type(expected_version) is not int or not 1 <= expected_version <= 9007199254740991:
            raise DomainError("VAL-0003", "Current integer Run version required", 422)
        trace_id = trace_id or nonzero_id(16)
        with self.db.transaction(principal.tenant_id) as conn:
            parent = conn.execute(
                "SELECT plan_id FROM inv.shard_parents WHERE project_id=%s AND run_id=%s",
                (project, run_id),
            ).fetchone()
        if parent:
            from .shards import ShardRuntime

            result = ShardRuntime(self.db, None).cancel(
                principal,
                project,
                parent["plan_id"],
                key=key,
                expected_parent_version=expected_version,
                trace_id=trace_id,
            )
            parent_result = result["parentRun"]
            validate_contract("ControlRunDetail", parent_result)
            return parent_result
        with self.db.transaction(principal.tenant_id) as conn:
            prior = self.approvals._ledger(
                conn,
                principal,
                project,
                "api.run.cancel",
                key,
                {"runId": run_id, "version": expected_version},
            )
            row = lock_run(conn, run_id, project)
            resources = conn.execute(
                "SELECT resource_id FROM inv.resource_leases WHERE run_id=%s AND released_at IS NULL",
                (run_id,),
            ).fetchall()
            lock_resources(conn, [r["resource_id"] for r in resources])
            self.grant(conn, principal, project, "can_request")
            if prior is not None:
                validate_contract("ControlRunDetail", prior)
                return prior
            changed = self.runs._transition(
                conn, principal.tenant_id, row, "cancelled", expected_version
            )
            from .business_handoff import release_unbound

            release_unbound(
                conn,
                principal.tenant_id,
                run_id,
                released_by=principal.subject_id,
                reason="run_cancelled",
            )
            reclaim_unclaimed(
                conn,
                principal.tenant_id,
                {**row, "state": "cancelled"},
                self.db.recovery_epoch,
                reason="cancelled_before_claim",
            )
            if row["state"] != "cancelled":
                record_user_cancel(conn, principal, project, run_id, trace_id)
                event(
                    conn,
                    principal.tenant_id,
                    run_id,
                    "inv.run.cancel_requested",
                    {"runId": run_id, "version": changed["version"]},
                )
            result = {
                **changed,
                "resourceReleasePending": bool(
                    conn.execute(
                        "SELECT 1 FROM inv.resource_leases WHERE run_id=%s AND released_at IS NULL",
                        (run_id,),
                    ).fetchone()
                ),
            }
            validate_contract("ControlRunDetail", result)
            return self.approvals._save(conn, project, "api.run.cancel", key, result)

    # One statement: the DB clock is read once (a materialised CTE) and returned with the rows,
    # so a reader measures heartbeat age on the source clock, not its own. The LEFT JOIN keeps
    # that clock row when the project has no enabled Node.
    #
    # heartbeat_at alone cannot say who wrote it: inv.nodes defaults it to clock_timestamp() at
    # registration. Only observation.accept writes probe_started_at, in the same UPDATE as
    # heartbeat_at, after the nonce (issued at most 10 s earlier) was answered over the Node's
    # mTLS channel. So a heartbeat counts as authenticated only when
    #   * it is paired with that probe (0 <= heartbeat_at - probe_started_at <= 10 s), so a later
    #     write of heartbeat_at by anything else breaks the pair;
    #   * the Node is in this control plane's recovery epoch;
    #   * its channel is enabled, unexpired, in the same epoch, and its current version was
    #     provisioned before that heartbeat -- a heartbeat accepted under an earlier certificate
    #     does not survive a rotation, a re-provisioning or a revocation.
    # A re-registered Node row starts with probe_started_at NULL and is unauthenticated until
    # its first accepted heartbeat.
    _NODE_LIST = """
        WITH clock AS MATERIALIZED (SELECT clock_timestamp() AS observed_at)
        SELECT clock.observed_at, listed.node_id, listed.status, listed.heartbeat_at,
               COALESCE(listed.authenticated, false) AS heartbeat_authenticated
        FROM clock LEFT JOIN (
            SELECT n.node_id, n.status, n.heartbeat_at,
                   (n.probe_started_at IS NOT NULL
                    AND n.heartbeat_at >= n.probe_started_at
                    AND n.heartbeat_at <= n.probe_started_at + interval '10 seconds'
                    AND n.recovery_epoch = %s::uuid
                    AND c.enabled
                    AND c.recovery_epoch = n.recovery_epoch
                    AND c.certificate_not_after > clock_timestamp()
                    AND n.heartbeat_at > (
                        SELECT a.recorded_at FROM inv.node_channel_audit a
                        WHERE a.tenant_id = c.tenant_id AND a.node_id = c.node_id
                          AND a.version = c.version AND a.action = 'provision'
                    )) AS authenticated
            FROM inv.nodes n
            JOIN inv.project_nodes p USING(tenant_id, node_id)
            LEFT JOIN inv.node_channels c USING(tenant_id, node_id)
            WHERE p.project_id = %s AND p.enabled
            ORDER BY n.node_id LIMIT 200
        ) listed ON true
        ORDER BY listed.node_id
    """

    def _node_list(self, conn, project):
        rows = conn.execute(self._NODE_LIST, (self.db.recovery_epoch, project)).fetchall()
        result = {
            "items": [
                {
                    "nodeId": r["node_id"],
                    "status": r["status"],
                    "lastHeartbeatAt": r["heartbeat_at"].isoformat(),
                    "heartbeatAuthenticated": r["heartbeat_authenticated"] is True,
                }
                for r in rows
                if r["node_id"] is not None
            ],
            "observedAt": rows[0]["observed_at"].isoformat(),
        }
        validate_contract("ProjectNodeListResponse", result)
        return result

    def nodes(self, principal, project):
        with self.db.transaction(principal.tenant_id) as conn:
            self.grant(conn, principal, project)
            return self._node_list(conn, project)

    def observed_nodes(self, service, project):
        """The node observer's read: its one configured project, nothing else, no grant row.

        The service principal is not a project member and never becomes one; the project is fixed
        in the operator's identity configuration and checked again here.
        """
        validate_contract("ProjectId", project)
        if project != service.project_id:
            raise DomainError(
                "AUTH-0064", "This service principal may only read its project's node list", 403
            )
        with self.db.transaction(service.tenant_id) as conn:
            if not conn.execute(
                "SELECT 1 FROM inv.projects WHERE project_id=%s", (project,)
            ).fetchone():
                raise DomainError("RES-0004", "Project not found", 404)
            return self._node_list(conn, project)

    def capacity(self, principal, project):
        from .capacity import project_capacity

        with self.db.transaction(principal.tenant_id) as conn:
            self.grant(conn, principal, project)
            return project_capacity(conn, project, self.db.recovery_epoch)

    def events(self, principal, project, run_id, cursor=None):
        validate_contract("RunId", run_id)
        prefix = self.db.recovery_epoch + ":" + run_id + ":"
        sequence = 0
        if cursor is not None:
            if (
                not isinstance(cursor, str)
                or not cursor.startswith(prefix)
                or not cursor[len(prefix) :].isascii()
                or not cursor[len(prefix) :].isdigit()
                or len(cursor[len(prefix) :]) > 16
            ):
                raise DomainError("STREAM-0001", "Event cursor scope differs", 409)
            sequence = int(cursor[len(prefix) :])
        with self.db.transaction(principal.tenant_id) as conn:
            self.grant(conn, principal, project)
            row = conn.execute(
                "SELECT event_sequence FROM inv.runs WHERE project_id=%s AND run_id=%s",
                (project, run_id),
            ).fetchone()
            if not row:
                raise DomainError("RES-0004", "Run not found", 404)
            if sequence > row["event_sequence"]:
                raise DomainError("STREAM-0001", "Event cursor is ahead of this Run", 409)
            rows = conn.execute(
                "SELECT event_id,event_type,sequence FROM inv.outbox WHERE run_id=%s AND sequence>%s ORDER BY sequence LIMIT 200",
                (run_id, sequence),
            ).fetchall()
            # No raw outbox payload: it can contain permits, private argv, or data.
            return [
                {
                    "id": prefix + str(r["sequence"]),
                    "eventId": str(r["event_id"]),
                    "eventType": r["event_type"],
                    "runId": run_id,
                    "sequence": r["sequence"],
                }
                for r in rows
            ]
