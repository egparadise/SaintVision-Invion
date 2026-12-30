"""Node-local admission ordering shared by regular renewal and execution.

Readers enter only on an admission path. Receipt ingestion and cancellation never
wait on a renewal decision. PostgreSQL releases the locks on transaction end.
"""

from .errors import DomainError


def admission_closed(conn, tenant, node):
    # The trigger adding a fence takes the exclusive side before it can commit.
    conn.execute(
        "SELECT pg_catalog.pg_advisory_xact_lock_shared(pg_catalog.hashtextextended(%s,0))",
        (f"inv.node-renewal:{tenant}:{node}",),
    )
    return (
        conn.execute(
            "SELECT 1 FROM inv.node_renewal_fences WHERE tenant_id=%s AND node_id=%s "
            "AND phase IN ('waiting','restarting','isolated')",
            (tenant, node),
        ).fetchone()
        is not None
    )


def require_open(conn, tenant, node):
    if admission_closed(conn, tenant, node):
        raise DomainError(
            "RES-0006", "Regular renewal has paused admission on this Node", 409, retryable=True
        )


class Renewal:
    """The CP verifier takes the worker role only for the scoped write."""

    def __init__(self, db, node, attempt, batch, publication):
        self.db, self.node = db, node
        self.key = (attempt, node.tenant_id, node.node_id, db.recovery_epoch, batch, publication)

    def _scope(self, c):
        c.execute("SET LOCAL ROLE inv_renewal_worker")
        row = c.execute(
            """SELECT s.*,f.phase,f.reason,f.held_at,f.wait_until,f.restart_at,f.ended_at,f.actor,
            clock_timestamp() >= f.wait_until AS overdue
            FROM inv.node_renewal_scopes s LEFT JOIN inv.node_renewal_fences f USING(attempt_id)
            WHERE (s.attempt_id,s.tenant_id,s.node_id,s.epoch,s.batch_sha256,s.publication)=(%s,%s,%s,%s,%s,%s)""",
            self.key,
        ).fetchone()
        if not row or not row.get("container_id") or not row.get("proposal_sha256"):
            raise ValueError("0078 and a bound renewal scope required")
        return row

    def status(self):
        with self.db.transaction(self.node.tenant_id) as c:
            return self._scope(c)

    def hold(self, seconds=60):
        with self.db.transaction(self.node.tenant_id) as c:
            s = self._scope(c)
            if s["phase"] is None:
                c.execute(
                    """INSERT INTO inv.node_renewal_fences(attempt_id,tenant_id,node_id,wait_until)
                    VALUES (%s,%s,%s,clock_timestamp()+%s*interval '1 second')""",
                    (*self.key[:3], seconds),
                )
            return self._scope(c)["phase"]

    def observe_and_hold(self, client, seconds=60):
        """Time the challenge on the DB, without holding locks across mTLS."""
        import secrets
        from .db import BoundDatabase
        from .observation import NodeObservation

        tenant, node = self.key[1:3]
        advice = "Authenticated observation required. If offline, use node recovery instead of regular renewal."
        with self.db.transaction(tenant) as c:
            if self._scope(c)["phase"] not in (None, "waiting"):
                raise ValueError("inspect the existing renewal before recovery")
            c.execute("RESET ROLE")
            db = BoundDatabase(self.db, tenant, c)
            proof = NodeObservation(db, client).channels.snapshot(self.node, observation_only=True)
            start = c.execute(
                "SELECT status, clock_timestamp() AS issued FROM inv.nodes WHERE node_id=%s",
                (node,),
            ).fetchone()
        request = {"nonce": secrets.token_hex(32)}
        try:
            response = client.probe(proof, request)
        except Exception as exc:
            raise DomainError("NODE-0050", advice, 409) from exc

        with self.db.transaction(tenant) as c:
            # Same order as admission and the 0076 INSERT trigger.
            c.execute(
                "SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(%s,0))",
                (f"inv.node-renewal:{tenant}:{node}",),
            )
            current = c.execute(
                "SELECT status FROM inv.nodes WHERE node_id=%s FOR UPDATE", (node,)
            ).fetchone()
            if not current or current["status"] != start["status"]:
                raise DomainError("NODE-0062", advice, 409)
            # Stage the original challenge time, never a fresh timestamp after network I/O.
            c.execute(
                "INSERT INTO inv.node_probes(tenant_id,node_id,nonce,issued_at) VALUES(%s,%s,%s,%s)",
                (tenant, node, request["nonce"], start["issued"]),
            )
            db = BoundDatabase(self.db, tenant, c)
            observation = NodeObservation(db, client).accept(self.node, proof, request, response)
            if observation["status"] not in ("online", "draining"):
                raise DomainError("NODE-0062", advice, 409)
            phase = Renewal(db, self.node, self.key[0], *self.key[4:]).hold(seconds)
            if phase != "waiting":
                raise ValueError("inspect the existing renewal before recovery")
            return phase

    def abandon(self):
        with self.db.transaction(self.node.tenant_id) as c:
            s = self._scope(c)
            if s["phase"] != "waiting" or not s["overdue"]:
                raise ValueError("only an expired waiting attempt may be abandoned")
            return self._advance(c, "abandoned")

    def _advance(self, c, phase, kind=None, digest=None, heartbeat=None):
        if kind:
            c.execute(
                """INSERT INTO inv.node_renewal_checks(attempt_id,kind,floor_sha256,heartbeat_at)
                       VALUES (%s,%s,%s,%s)""",
                (self.key[0], kind, digest, heartbeat),
            )
        c.execute("SET LOCAL ROLE inv_renewal_worker")
        if (
            c.execute(
                """UPDATE inv.node_renewal_fences SET phase=%s,floor_sha256=%s,heartbeat_at=%s
                      WHERE attempt_id=%s""",
                (phase, digest, heartbeat, self.key[0]),
            ).rowcount
            != 1
        ):
            raise ValueError("renewal transition lost")
        return phase

    def begin_restart(self):
        from .containment import require_idle_node

        with self.db.transaction(self.node.tenant_id) as c:
            s = self._scope(c)
            if s["phase"] != "waiting":
                raise ValueError("renewal is not waiting")
            if s["overdue"]:
                return self._advance(c, "abandoned")
            c.execute("RESET ROLE")
            require_idle_node(c, self.node.node_id, statuses=("online", "draining"))
            return self._advance(c, "restarting", "idle")

    def publish(self, restart, *, client, seconds=60):
        import time

        self.observe_and_hold(client, seconds)
        while True:
            try:
                phase = self.begin_restart()
                break
            except DomainError as exc:
                if exc.code != "LEASE-0003":
                    raise
                time.sleep(0.2)
        if phase == "restarting":
            restart(*self.key)
        return phase

    def handoff(self):
        with self.db.transaction(self.node.tenant_id) as c:
            if self._scope(c)["phase"] != "restarting":
                raise ValueError("no interrupted restart")
            c.execute("RESET ROLE")
            if not c.execute(
                "SELECT 1 FROM inv.nodes WHERE node_id=%s AND status='quarantined' FOR UPDATE",
                (self.node.node_id,),
            ).fetchone():
                raise ValueError("formal quarantine required")
            return self._advance(c, "isolated", "quarantine")

    def verify(self, observe_floor, certificate, client):
        import secrets
        from deploy.lan.peer_policy_phase import verify_floor
        from .observation import NodeObservation
        from .node_channels import assert_channel

        from tools.node_renewal_stop import latest

        with self.db.transaction(self.node.tenant_id) as c:
            s = self._scope(c)
            reply = latest(c, self.key[0])
            if not reply or not reply["expired"]:
                raise ValueError("wait for the signed stop window to close")
        if s["phase"] != "restarting":
            raise ValueError("no restart to verify")
        nonce = secrets.token_hex(32)
        floor = verify_floor(
            observe_floor(nonce),
            certificate,
            dict(
                tenantId=self.node.tenant_id, nodeId=self.node.node_id, epoch=self.db.recovery_epoch
            ),
            nonce=nonce,
        )
        if "servingInstanceSHA256" not in floor:
            raise ValueError("signed process instance required")
        if floor["servingExecutableSHA256"] != reply["executable_sha256"]:
            raise ValueError("serving executable changed")
        same = floor["servingInstanceSHA256"] == reply["process_sha256"]
        if same:
            with self.db.transaction(self.node.tenant_id) as c:
                channel = c.execute(
                    "SELECT certificate_sha256 FROM inv.node_channels WHERE node_id=%s AND enabled FOR SHARE",
                    (self.node.node_id,),
                ).fetchone()
                if not channel or channel["certificate_sha256"] != floor["certificateDER_SHA256"]:
                    raise ValueError("unchanged process certificate differs")
                self._observe_event(c, reply, floor, "unchanged")
            return "unchanged"
        if (
            floor["certificateDER_SHA256"],
            floor["peerPolicyVersion"],
            floor["peerPolicySHA256"],
        ) != (s["certificate_sha256"], s["policy_version"], s["policy_sha256"]):
            raise ValueError("unexpected renewal floor")
        observer = NodeObservation(self.db, client)
        proof, request = observer.begin(self.node)
        if (proof.version, proof.certificate_sha256) != (
            s["channel_version"],
            s["certificate_sha256"],
        ):
            raise ValueError("unexpected renewal channel")
        observer.accept(self.node, proof, request, client.probe(proof, request))
        with self.db.transaction(self.node.tenant_id) as c:
            row = c.execute(
                """SELECT n.heartbeat_at FROM inv.nodes n JOIN inv.node_probes p
                  USING(tenant_id,node_id) WHERE n.node_id=%s AND p.nonce=%s
                  AND n.heartbeat_at=p.consumed_at AND n.probe_started_at=p.issued_at
                  AND p.issued_at>=%s AND n.heartbeat_at>=clock_timestamp()-interval '10 seconds'
                  FOR UPDATE OF n""",
                (self.node.node_id, request["nonce"], s["restart_at"]),
            ).fetchone()
            if not row:
                raise ValueError("fresh authenticated heartbeat required")
            assert_channel(c, proof)
            self._observe_event(c, reply, floor, "restarted")
            c.execute("RESET ROLE")
            return self._advance(
                c, "verified", "healthy", floor["floorSHA256"], row["heartbeat_at"]
            )

    def _observe_event(self, c, reply, floor, kind):
        from tools.node_renewal_stop import latest

        self._scope(c)
        locked = c.execute(
            "SELECT phase FROM inv.node_renewal_fences WHERE attempt_id=%s FOR UPDATE",
            (self.key[0],),
        ).fetchone()
        current = latest(c, self.key[0])
        if (
            not locked
            or locked["phase"] != "restarting"
            or current["nonce"] != reply["nonce"]
            or not current["expired"]
        ):
            raise ValueError("stop authority changed during observation")
        if kind == "unchanged":
            recorded = c.execute(
                "SELECT process_sha256,executable_sha256,evidence_sha256 FROM inv.renewal_stop_events "
                "WHERE attempt_id=%s AND nonce=%s AND kind='unchanged'",
                (self.key[0], reply["nonce"]),
            ).fetchone()
            if recorded:
                if (
                    recorded["process_sha256"],
                    recorded["executable_sha256"],
                    recorded["evidence_sha256"],
                ) != (
                    floor["servingInstanceSHA256"],
                    floor["servingExecutableSHA256"],
                    floor["floorSHA256"],
                ):
                    raise ValueError("unchanged observation disagrees with the recorded floor")
                return
        c.execute(
            "INSERT INTO inv.renewal_stop_events(attempt_id,nonce,kind,process_sha256,executable_sha256,evidence_sha256) VALUES(%s,%s,%s,%s,%s,%s)",
            (
                self.key[0],
                reply["nonce"],
                kind,
                floor["servingInstanceSHA256"],
                floor["servingExecutableSHA256"],
                floor["floorSHA256"],
            ),
        )
