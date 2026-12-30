"""Release SLO observations: request correlation, stop clock and a read-only reader.

The three release SLOs (cancellation P95, evidence recording, trace completeness)
are judged from records the product already writes.  This revision adds only what
those records lack:

* ``inv.runs.trace_id`` and ``inv.outbox.trace_id`` -- the W3C trace id of the HTTP
  request whose transaction wrote the row, taken from the transaction setting
  ``inv.trace_id``.  Absent or malformed input is recorded as NULL.  Recording can
  therefore never fail the request, an older application keeps working unchanged,
  and background work is honestly NULL.
* ``inv.node_stop_receipts.node_*`` -- the Node's reported finish time together with
  the clock observation that was current when the receipt was accepted.  ``inv.nodes``
  keeps only the latest observation, so it cannot be reconstructed afterwards.
* ``inv_slo_reader`` -- a NOLOGIN group with column-level SELECT and four
  ``security_invoker`` views.  Every table it can read carries a RESTRICTIVE policy
  that ties the row's tenant to ``session_user``.  The ordinary tenant setting is
  chosen by the client, so on its own it would let a reader pick another tenant.

No table is created and no SECURITY DEFINER function is added.

Revisions 0068 to 0071 are reserved by an unlanded branch; whichever lands second
must re-parent, because the graph permits only one head.

Downgrade removes access, views, triggers and defaults.  It drops the new columns
only when it can prove they hold nothing; otherwise it leaves them in place as
unused nullable columns, which revision 0067 and its application ignore, and a later
upgrade adopts them.  No recorded observation is discarded either way.
"""

from alembic import op


revision = "0072_slo_reader"
down_revision = "0067_audit_reader_revoke"
branch_labels = None
depends_on = None

READER = "inv_slo_reader"
TRACE_DEFAULT = (
    "substring(current_setting('inv.trace_id', true) "
    "from '^(?!0{32}$)([0-9a-f]{32})$')"
)
TRACED = ("runs", "outbox")
STOP_COLUMNS = (
    ("node_finished_at", "timestamptz"),
    ("node_clock_skew_seconds", "numeric"),
    ("node_heartbeat_at", "timestamptz"),
    ("node_probe_started_at", "timestamptz"),
)
#: Exact columns the reader may see.  Payloads, envelopes, hashes and lease tokens
#: are deliberately absent.
READABLE = {
    "runs": "tenant_id,project_id,run_id,state,attempt,created_at,updated_at,trace_id",
    "outbox": "tenant_id,run_id,event_id,event_type,created_at,published_at,sequence,trace_id",
    "resource_leases": "tenant_id,run_id,lease_id,granted_at,released_at",
    "tool_claims": "tenant_id,project_id,run_id,command_id,node_id,created_at",
    "node_stop_receipts": "tenant_id,command_id,receipt_id,recorded_at,"
    + ",".join(name for name, _type in STOP_COLUMNS),
    "reservation_aborts": "tenant_id,run_id,reason,created_at",
    "result_completions": "tenant_id,run_id,attempt,command_id,evidence_id,completed_at",
    "evidence": "tenant_id,run_id,evidence_id,created_at",
}
VIEWS = {
    "slo_runs": """
        SELECT r.tenant_id, r.project_id, r.run_id, r.state, r.attempt,
               r.created_at, r.updated_at, r.trace_id,
               e.evidence_count, e.first_evidence_at
          FROM inv.runs r
          CROSS JOIN LATERAL (
            SELECT count(*) AS evidence_count, min(v.created_at) AS first_evidence_at
              FROM inv.evidence v
             WHERE v.tenant_id = r.tenant_id AND v.run_id = r.run_id) e
    """,
    "slo_run_events": """
        SELECT o.tenant_id, o.run_id, o.sequence, o.event_id, o.event_type,
               o.created_at, o.published_at, o.trace_id
          FROM inv.outbox o
    """,
    "slo_executions": """
        SELECT c.tenant_id, c.project_id, c.run_id, c.command_id, c.node_id,
               c.created_at AS claimed_at,
               s.receipt_id AS stop_receipt_id, s.recorded_at AS stop_recorded_at,
               s.node_finished_at, s.node_clock_skew_seconds,
               s.node_heartbeat_at, s.node_probe_started_at,
               p.attempt, p.completed_at AS result_completed_at,
               p.evidence_id, v.created_at AS evidence_stored_at
          FROM inv.tool_claims c
          LEFT JOIN inv.node_stop_receipts s
            ON s.tenant_id = c.tenant_id AND s.command_id = c.command_id
          LEFT JOIN inv.result_completions p
            ON p.tenant_id = c.tenant_id AND p.command_id = c.command_id
          LEFT JOIN inv.evidence v
            ON v.tenant_id = p.tenant_id AND v.evidence_id = p.evidence_id
    """,
    "slo_cancellations": """
        SELECT o.tenant_id, r.project_id, o.run_id, o.event_id AS cancel_event_id,
               o.trace_id, o.created_at AS cancel_recorded_at,
               a.created_at AS aborted_before_execution_at, a.reason AS abort_reason,
               x.execution_count, x.stop_receipt_count,
               CASE WHEN x.execution_count = x.stop_receipt_count
                    THEN x.last_node_finished_at END AS last_node_finished_at,
               l.lease_count, l.unreleased_lease_count,
               CASE WHEN l.unreleased_lease_count = 0
                    THEN l.last_released_at END AS resources_released_at
          FROM inv.outbox o
          JOIN inv.runs r ON r.tenant_id = o.tenant_id AND r.run_id = o.run_id
          LEFT JOIN inv.reservation_aborts a
            ON a.tenant_id = o.tenant_id AND a.run_id = o.run_id
          CROSS JOIN LATERAL (
            SELECT count(*) AS execution_count,
                   count(s.receipt_id) AS stop_receipt_count,
                   max(s.node_finished_at) AS last_node_finished_at
              FROM inv.tool_claims c
              LEFT JOIN inv.node_stop_receipts s
                ON s.tenant_id = c.tenant_id AND s.command_id = c.command_id
             WHERE c.tenant_id = o.tenant_id AND c.run_id = o.run_id) x
          CROSS JOIN LATERAL (
            SELECT count(*) AS lease_count,
                   count(*) FILTER (WHERE q.released_at IS NULL) AS unreleased_lease_count,
                   max(q.released_at) AS last_released_at
              FROM inv.resource_leases q
             WHERE q.tenant_id = o.tenant_id AND q.run_id = o.run_id) l
         WHERE o.event_type = 'inv.run.cancel_requested'
    """,
}


def upgrade() -> None:
    op.execute(
        f"""
        DO $$ BEGIN
          CREATE ROLE {READER} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
            NOREPLICATION NOINHERIT NOBYPASSRLS;
        EXCEPTION WHEN duplicate_object THEN NULL;
        END $$;
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = '{READER}' AND
              (rolcanlogin OR rolsuper OR rolcreatedb OR rolcreaterole
               OR rolreplication OR rolbypassrls OR rolinherit)) THEN
            RAISE EXCEPTION '{READER} must be a nonprivileged NOLOGIN group role';
          END IF;
          IF EXISTS (
            SELECT 1 FROM pg_catalog.pg_auth_members m
              JOIN pg_catalog.pg_roles granted ON granted.oid = m.roleid
              JOIN pg_catalog.pg_roles member ON member.oid = m.member
             WHERE member.rolname = '{READER}'
                OR (granted.rolname = '{READER}'
                    AND member.rolname IN ('inv_app', 'inv_kernel'))) THEN
            RAISE EXCEPTION '{READER} must stay separate from every other product role';
          END IF;
        END $$;
        """
    )

    for table in TRACED:
        # The column is added without a default first: a default evaluated for
        # existing rows would rewrite the table and stamp them with this session.
        op.execute(f"ALTER TABLE inv.{table} ADD COLUMN IF NOT EXISTS trace_id text")
        op.execute(f"ALTER TABLE inv.{table} ALTER COLUMN trace_id SET DEFAULT {TRACE_DEFAULT}")
        op.execute(
            f"ALTER TABLE inv.{table} ADD CONSTRAINT {table}_trace_id_shape "
            "CHECK (trace_id ~ '^[0-9a-f]{32}$')"
        )
        op.execute(
            f"CREATE TRIGGER trace_id_immutable BEFORE UPDATE OF trace_id ON inv.{table} "
            "FOR EACH ROW WHEN (NEW.trace_id IS DISTINCT FROM OLD.trace_id) "
            "EXECUTE FUNCTION inv.immutable_record()"
        )

    for name, kind in STOP_COLUMNS:
        op.execute(f"ALTER TABLE inv.node_stop_receipts ADD COLUMN IF NOT EXISTS {name} {kind}")
    # SECURITY INVOKER: it runs with the receipt writer's own privileges and tenant
    # policy.  Each half is optional; a receipt is never rejected because its
    # measurement could not be taken.  An observation without probe_started_at is the
    # registration default rather than a measurement, so it is not recorded as one.
    op.execute(
        """
        CREATE FUNCTION inv.capture_stop_clock() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog AS $body$
        BEGIN
          NEW.node_finished_at := NULL;
          NEW.node_clock_skew_seconds := NULL;
          NEW.node_heartbeat_at := NULL;
          NEW.node_probe_started_at := NULL;
          BEGIN
            NEW.node_finished_at := (NEW.envelope->>'finishedAt')::timestamptz;
          EXCEPTION WHEN OTHERS THEN
            NEW.node_finished_at := NULL;
          END;
          BEGIN
            SELECT n.clock_skew_seconds, n.heartbeat_at, n.probe_started_at
              INTO NEW.node_clock_skew_seconds, NEW.node_heartbeat_at, NEW.node_probe_started_at
              FROM inv.tool_claims c
              JOIN inv.nodes n ON n.tenant_id = c.tenant_id AND n.node_id = c.node_id
             WHERE c.tenant_id = NEW.tenant_id AND c.command_id = NEW.command_id
               AND n.probe_started_at IS NOT NULL;
          EXCEPTION WHEN OTHERS THEN
            NEW.node_clock_skew_seconds := NULL;
            NEW.node_heartbeat_at := NULL;
            NEW.node_probe_started_at := NULL;
          END;
          RETURN NEW;
        END $body$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION inv.capture_stop_clock() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER capture_stop_clock BEFORE INSERT ON inv.node_stop_receipts "
        "FOR EACH ROW EXECUTE FUNCTION inv.capture_stop_clock()"
    )

    op.execute(f"GRANT USAGE ON SCHEMA inv TO {READER}")
    for table, columns in READABLE.items():
        op.execute(f"GRANT SELECT ({columns}) ON inv.{table} TO {READER}")
        op.execute(
            f"CREATE POLICY slo_reader_tenant ON inv.{table} AS RESTRICTIVE FOR SELECT "
            f"TO {READER} USING (session_user::text = "
            "'inv_slo_' || pg_catalog.replace(tenant_id::text, '-', ''))"
        )
    for name, body in VIEWS.items():
        op.execute(f"CREATE VIEW inv.{name} WITH (security_invoker = true) AS {body}")
        op.execute(f"REVOKE ALL ON inv.{name} FROM PUBLIC")
        op.execute(f"GRANT SELECT ON inv.{name} TO {READER}")


def _drop_columns_when_provably_empty(table: str, columns: tuple[str, ...]) -> None:
    populated = " OR ".join(f"{column} IS NOT NULL" for column in columns)
    drops = ", ".join(f"DROP COLUMN {column}" for column in columns)
    # FORCE ROW LEVEL SECURITY hides rows from an ordinary owner.  An owner that
    # cannot see the rows cannot prove emptiness, so the columns stay.
    op.execute(
        f"""
        DO $$ BEGIN
          IF row_security_active('inv.{table}'::regclass) THEN
            RAISE NOTICE 'inv.{table}: SLO columns kept, rows are not visible to this owner';
          ELSIF EXISTS (SELECT 1 FROM inv.{table} WHERE {populated}) THEN
            RAISE NOTICE 'inv.{table}: SLO columns kept, they hold recorded observations';
          ELSE
            ALTER TABLE inv.{table} {drops};
          END IF;
        END $$
        """
    )


def downgrade() -> None:
    for name in reversed(tuple(VIEWS)):
        op.execute(f"DROP VIEW inv.{name}")
    for table, columns in READABLE.items():
        op.execute(f"DROP POLICY slo_reader_tenant ON inv.{table}")
        op.execute(f"REVOKE SELECT ({columns}) ON inv.{table} FROM {READER}")
    op.execute(f"REVOKE USAGE ON SCHEMA inv FROM {READER}")
    op.execute("DROP TRIGGER capture_stop_clock ON inv.node_stop_receipts")
    op.execute("DROP FUNCTION inv.capture_stop_clock()")
    _drop_columns_when_provably_empty(
        "node_stop_receipts", tuple(name for name, _type in STOP_COLUMNS)
    )
    for table in TRACED:
        op.execute(f"DROP TRIGGER trace_id_immutable ON inv.{table}")
        op.execute(f"ALTER TABLE inv.{table} DROP CONSTRAINT {table}_trace_id_shape")
        op.execute(f"ALTER TABLE inv.{table} ALTER COLUMN trace_id DROP DEFAULT")
        _drop_columns_when_provably_empty(table, ("trace_id",))
    # The role is cluster-scoped and may serve another database, so it is retained
    # without privileges here, as 0067 does for its reader.
