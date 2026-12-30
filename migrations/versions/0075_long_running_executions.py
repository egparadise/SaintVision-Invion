"""Renewable execution sessions, per-Node protocol limits and the redeploy gate (ADR-101).

``inv.execution_sessions`` holds one row per protocol 2 command: the instance its start
permit fixed, the last renewal that was committed before it was signed, and what PID 1
or the Node confirmed.  A row per renewal would be some 8,600 a day for one long job, so
renewals overwrite this row and only its beginning and end reach the outbox.

The trigger keeps the promises a worker bug must not break: the window stays within 50
seconds and the total within the approved duration, a sequence only counts up by one, a
second sequence needs the first one confirmed in time, and an ended session never renews.

``inv.node_execution_limits`` is written by the operator role only.  A Node without a row
runs protocol 1 with one execution, exactly as before this revision.

``inv.tenant_controls`` gains the gate that stops new long executions before a Control
Plane redeploy.  Every tenant transaction already takes that row FOR SHARE, so closing it
serialises with every start.  ``inv.long_run_gate_audit`` keeps every change of it: who
closed or opened it, and who accepted that how many executions may end.

``inv.terminal_tickets.attachment_not_after`` is when the login behind the ticket ends.  The
ticket itself still lives 30 seconds; NULL keeps the attachment as short as the ticket.

Nothing writes these tables before the application of this revision.  Downgrade refuses
while any session or gate audit row exists: they are the only record of why an execution
ended and of who accepted that.
"""

from alembic import op


revision = "0075_long_running_executions"
down_revision = "0074_device_withdrawal"
branch_labels = None
depends_on = None

TENANT = "tenant_id=nullif(current_setting('inv.tenant_id',true),'')::uuid"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE inv.execution_sessions (
          tenant_id uuid NOT NULL, project_id text NOT NULL, run_id text NOT NULL,
          node_id text NOT NULL, command_id uuid NOT NULL, instance_id uuid NOT NULL,
          permit_digest text NOT NULL CHECK (permit_digest ~ '^[0-9a-f]{64}$'),
          start_before timestamptz NOT NULL,
          timeout_seconds integer NOT NULL CHECK (timeout_seconds BETWEEN 1 AND 93600),
          lease_window_seconds integer NOT NULL CHECK (lease_window_seconds BETWEEN 20 AND 50),
          renewal_key_id text CHECK (renewal_key_id ~ '^[0-9a-f]{16}$'),
          total_not_after timestamptz,
          first_not_after timestamptz,
          last_sequence bigint NOT NULL DEFAULT 0 CHECK (last_sequence >= 0),
          last_issued_at timestamptz,
          last_not_after timestamptz,
          next_renew_at timestamptz,
          acked_sequence bigint NOT NULL DEFAULT 0 CHECK (acked_sequence >= 0),
          acked_at timestamptz,
          node_state text NOT NULL DEFAULT 'unknown' CHECK (node_state IN
            ('unknown','accepted','running','stopping','unconfirmed','stopped')),
          container_id text CHECK (container_id ~ '^[0-9a-f]{64}$'),
          observed_at timestamptz,
          ended_reason text CHECK (ended_reason IN
            ('settled','authority_lost','start_unconfirmed','renewal_expired','cancelled')),
          stop_cause text CHECK (stop_cause IN
            ('exited','total_limit','renewal_expired','cancelled','peer_revoked','recovered',
             'not_started','unknown')),
          created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
          PRIMARY KEY (tenant_id, command_id),
          UNIQUE (tenant_id, instance_id),
          FOREIGN KEY (tenant_id, project_id, run_id, node_id, command_id)
            REFERENCES inv.tool_claims (tenant_id, project_id, run_id, node_id, command_id),
          CHECK (acked_sequence <= last_sequence),
          CHECK ((acked_sequence = 0) = (acked_at IS NULL)),
          CHECK (num_nulls(renewal_key_id, total_not_after, first_not_after, last_issued_at,
                           last_not_after, next_renew_at)
                 = CASE WHEN last_sequence = 0 THEN 6 ELSE 0 END)
        )
        """
    )
    op.execute(
        "CREATE INDEX execution_session_due ON inv.execution_sessions (tenant_id, next_renew_at) "
        "WHERE ended_reason IS NULL"
    )
    op.execute(
        "CREATE INDEX execution_session_node ON inv.execution_sessions (tenant_id, node_id) "
        "WHERE node_state <> 'stopped'"
    )
    op.execute(
        """
        CREATE TABLE inv.node_execution_limits (
          tenant_id uuid NOT NULL, node_id text NOT NULL,
          protocol_max integer NOT NULL DEFAULT 1 CHECK (protocol_max IN (1, 2)),
          max_concurrent integer NOT NULL DEFAULT 1 CHECK (max_concurrent BETWEEN 1 AND 64),
          version bigint NOT NULL DEFAULT 1 CHECK (version >= 1),
          changed_by text NOT NULL CHECK (length(changed_by) BETWEEN 1 AND 200),
          changed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
          PRIMARY KEY (tenant_id, node_id),
          FOREIGN KEY (tenant_id, node_id) REFERENCES inv.nodes,
          CHECK (protocol_max = 2 OR max_concurrent = 1)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE inv.long_run_gate_audit (
          tenant_id uuid NOT NULL REFERENCES inv.tenants, version bigint NOT NULL CHECK (version >= 1),
          action text NOT NULL CHECK (action IN ('close', 'open', 'confirm')),
          actor text NOT NULL CHECK (length(actor) BETWEEN 1 AND 200),
          active_executions integer NOT NULL CHECK (active_executions >= 0),
          recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
          PRIMARY KEY (tenant_id, version)
        )
        """
    )
    for table in ("execution_sessions", "node_execution_limits", "long_run_gate_audit"):
        op.execute(f"ALTER TABLE inv.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE inv.{table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON inv.{table} USING ({TENANT}) WITH CHECK ({TENANT})"
        )
        op.execute(f"REVOKE ALL ON inv.{table} FROM PUBLIC")
        op.execute(f"GRANT SELECT ON inv.{table} TO inv_kernel")
    op.execute(
        "GRANT INSERT (tenant_id, version, action, actor, active_executions) "
        "ON inv.long_run_gate_audit TO inv_kernel"
    )
    op.execute(
        "GRANT INSERT (tenant_id, project_id, run_id, node_id, command_id, instance_id, "
        "permit_digest, start_before, timeout_seconds, lease_window_seconds) "
        "ON inv.execution_sessions TO inv_kernel"
    )
    op.execute(
        "GRANT UPDATE (renewal_key_id, total_not_after, first_not_after, last_sequence, "
        "last_issued_at, last_not_after, next_renew_at, acked_sequence, acked_at, node_state, "
        "container_id, observed_at, ended_reason, stop_cause) "
        "ON inv.execution_sessions TO inv_kernel"
    )
    op.execute(
        f"""
        CREATE FUNCTION inv.guard_execution_session() RETURNS trigger LANGUAGE plpgsql AS $body$
        DECLARE now timestamptz := clock_timestamp();
        BEGIN
          IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'execution session history is immutable' USING ERRCODE = '23514';
          END IF;
          IF TG_OP = 'INSERT' THEN
            IF NEW.last_sequence <> 0 OR NEW.acked_sequence <> 0 OR NEW.node_state <> 'unknown'
               OR num_nonnulls(NEW.container_id, NEW.observed_at, NEW.ended_reason, NEW.stop_cause) <> 0 THEN
              RAISE EXCEPTION 'execution session must begin unsent' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
          END IF;
          IF (NEW.tenant_id, NEW.project_id, NEW.run_id, NEW.node_id, NEW.command_id, NEW.instance_id,
              NEW.permit_digest, NEW.start_before, NEW.timeout_seconds, NEW.lease_window_seconds, NEW.created_at)
             IS DISTINCT FROM
             (OLD.tenant_id, OLD.project_id, OLD.run_id, OLD.node_id, OLD.command_id, OLD.instance_id,
              OLD.permit_digest, OLD.start_before, OLD.timeout_seconds, OLD.lease_window_seconds, OLD.created_at)
             OR (OLD.last_sequence > 0 AND
                 (NEW.renewal_key_id, NEW.total_not_after, NEW.first_not_after) IS DISTINCT FROM
                 (OLD.renewal_key_id, OLD.total_not_after, OLD.first_not_after))
             OR (OLD.container_id IS NOT NULL AND NEW.container_id IS DISTINCT FROM OLD.container_id)
             OR (OLD.ended_reason IS NOT NULL AND NEW.ended_reason IS DISTINCT FROM OLD.ended_reason)
             OR (OLD.stop_cause IS NOT NULL AND NEW.stop_cause IS DISTINCT FROM OLD.stop_cause)
             OR (OLD.node_state = 'stopped' AND NEW.node_state <> 'stopped')
             OR NEW.acked_sequence < OLD.acked_sequence THEN
            RAISE EXCEPTION 'execution session identity or progress moved backwards' USING ERRCODE = '23514';
          END IF;
          IF NEW.last_sequence = OLD.last_sequence THEN
            IF (NEW.last_issued_at, NEW.last_not_after) IS DISTINCT FROM (OLD.last_issued_at, OLD.last_not_after) THEN
              RAISE EXCEPTION 'a renewal deadline needs its own sequence' USING ERRCODE = '23514';
            END IF;
          ELSE
            IF NEW.last_sequence <> OLD.last_sequence + 1
               OR OLD.ended_reason IS NOT NULL OR NEW.ended_reason IS NOT NULL
               OR OLD.node_state = 'stopped'
               OR (NEW.last_sequence > 1 AND (OLD.acked_sequence = 0
                   OR OLD.last_not_after <= now OR NEW.last_not_after < OLD.last_not_after))
               OR (NEW.last_sequence = 1 AND (NEW.first_not_after <> NEW.last_not_after
                   OR now >= NEW.start_before
                   OR NEW.total_not_after > NEW.start_before
                        + make_interval(secs => NEW.timeout_seconds + 30)))
               OR NEW.last_issued_at > now OR NEW.last_not_after <= now
               OR NEW.last_not_after > NEW.last_issued_at + make_interval(secs => NEW.lease_window_seconds)
               OR NEW.last_not_after > NEW.total_not_after
               OR NOT EXISTS (SELECT 1 FROM inv.execution_deliveries d
                    WHERE d.tenant_id = NEW.tenant_id AND d.command_id = NEW.command_id
                      AND d.phase IN ('queued', 'uncertain')) THEN
              RAISE EXCEPTION 'renewal outside its admission, window or total deadline' USING ERRCODE = '23514';
            END IF;
          END IF;
          -- A first confirmation that arrives late cannot revive an expired admission.
          IF OLD.acked_sequence = 0 AND NEW.acked_sequence > 0
             AND (now > NEW.first_not_after OR OLD.ended_reason IS NOT NULL) THEN
            RAISE EXCEPTION 'first acceptance was not confirmed in time' USING ERRCODE = '23514';
          END IF;
          IF NEW.node_state = 'stopped' AND NOT EXISTS (SELECT 1 FROM inv.node_stop_receipts r
               WHERE r.tenant_id = NEW.tenant_id AND r.command_id = NEW.command_id) THEN
            RAISE EXCEPTION 'physical receipt required before a stopped session' USING ERRCODE = '23514';
          END IF;
          RETURN NEW;
        END; $body$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION inv.guard_execution_session() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER session_guard BEFORE INSERT OR UPDATE OR DELETE ON inv.execution_sessions "
        "FOR EACH ROW EXECUTE FUNCTION inv.guard_execution_session()"
    )
    op.execute(
        """
        ALTER TABLE inv.tenant_controls
          ADD COLUMN long_run_closed boolean NOT NULL DEFAULT false,
          ADD COLUMN long_run_version bigint NOT NULL DEFAULT 0 CHECK (long_run_version >= 0),
          ADD COLUMN long_run_changed_by text CHECK (length(long_run_changed_by) BETWEEN 1 AND 200),
          ADD COLUMN long_run_changed_at timestamptz,
          ADD COLUMN long_run_confirmed integer CHECK (long_run_confirmed >= 0)
        """
    )
    op.execute(
        "GRANT UPDATE (long_run_closed, long_run_version, long_run_changed_by, long_run_changed_at, "
        "long_run_confirmed) ON inv.tenant_controls TO inv_kernel"
    )
    op.execute(
        "ALTER TABLE inv.terminal_tickets ADD COLUMN attachment_not_after timestamptz "
        "CHECK (attachment_not_after >= expires_at)"
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$ BEGIN
          IF row_security_active('inv.execution_sessions'::regclass)
             OR row_security_active('inv.long_run_gate_audit'::regclass) THEN
            RAISE EXCEPTION 'refusing downgrade: long run records are not visible to this owner'
              USING ERRCODE = '55000';
          ELSIF EXISTS (SELECT 1 FROM inv.execution_sessions) THEN
            RAISE EXCEPTION 'refusing downgrade: execution sessions exist' USING ERRCODE = '55000';
          ELSIF EXISTS (SELECT 1 FROM inv.long_run_gate_audit) THEN
            RAISE EXCEPTION 'refusing downgrade: redeploy gate audit exists' USING ERRCODE = '55000';
          END IF;
        END $$
        """
    )
    op.execute(
        "ALTER TABLE inv.tenant_controls DROP COLUMN long_run_closed, DROP COLUMN long_run_version, "
        "DROP COLUMN long_run_changed_by, DROP COLUMN long_run_changed_at, DROP COLUMN long_run_confirmed"
    )
    op.execute("ALTER TABLE inv.terminal_tickets DROP COLUMN attachment_not_after")
    op.execute("DROP TABLE inv.long_run_gate_audit")
    op.execute("DROP TABLE inv.node_execution_limits")
    op.execute("DROP TABLE inv.execution_sessions")
    op.execute("DROP FUNCTION inv.guard_execution_session()")
