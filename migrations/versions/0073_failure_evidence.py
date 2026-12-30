"""One Evidence row per execution, whether it succeeded, failed or was refused.

``inv.evidence.command_id`` names the admitted command an envelope is about.
UNIQUE(tenant_id, command_id) makes a second envelope for the same execution
impossible, so a retry, a restarted worker and a late receipt cannot add one, and
success and failure exclude each other.  Envelopes that are not about an execution
(an approval refusal, a shard parent, a storage sample, a build) keep NULL.

Existing rows stay NULL.  Runs that failed before this revision have no Evidence and
none is created here.

``inv.slo_executions`` finds an envelope through ``command_id`` as well as through
``inv.result_completions``, so failed and denied executions show their Evidence and
earlier successes keep showing theirs.

The application of this revision writes ``command_id``: migrate first, then deploy it,
and roll the application back before downgrading.  The previous application works
unchanged on this schema; its successes have NULL here and its failures no Evidence.

Downgrade restores the 0072 view and keeps every envelope.  The column is dropped only
when it provably holds nothing; otherwise it stays as an unused nullable column that a
later upgrade adopts.
"""

from alembic import op


revision = "0073_failure_evidence"
down_revision = "0072_slo_reader"
branch_labels = None
depends_on = None

READER = "inv_slo_reader"
VIEW = """
    SELECT c.tenant_id, c.project_id, c.run_id, c.command_id, c.node_id,
           c.created_at AS claimed_at, r.state AS run_state,
           s.receipt_id AS stop_receipt_id, s.recorded_at AS stop_recorded_at,
           s.node_finished_at, s.node_clock_skew_seconds,
           s.node_heartbeat_at, s.node_probe_started_at,
           p.attempt, p.completed_at AS result_completed_at,
           {evidence_id} AS evidence_id, v.created_at AS evidence_stored_at
      FROM inv.tool_claims c
      JOIN inv.runs r ON r.tenant_id = c.tenant_id AND r.run_id = c.run_id
      LEFT JOIN inv.node_stop_receipts s
        ON s.tenant_id = c.tenant_id AND s.command_id = c.command_id
      LEFT JOIN inv.result_completions p
        ON p.tenant_id = c.tenant_id AND p.command_id = c.command_id
      LEFT JOIN inv.evidence v ON {link}
"""
BEFORE = VIEW.format(
    evidence_id="p.evidence_id",
    link="v.tenant_id = p.tenant_id AND v.evidence_id = p.evidence_id",
)
# Both links name the same row for a success of this revision; UNIQUE and the primary
# key keep the join from ever multiplying an execution.
AFTER = VIEW.format(
    evidence_id="coalesce(p.evidence_id, v.evidence_id)",
    link="v.tenant_id = c.tenant_id AND "
    "(v.evidence_id = p.evidence_id OR (p.evidence_id IS NULL AND v.command_id = c.command_id))",
)


def upgrade() -> None:
    op.execute("ALTER TABLE inv.evidence ADD COLUMN IF NOT EXISTS command_id uuid")
    op.execute(
        "ALTER TABLE inv.evidence ADD CONSTRAINT evidence_one_per_command "
        "UNIQUE (tenant_id, command_id)"
    )
    op.execute(
        "ALTER TABLE inv.evidence ADD CONSTRAINT evidence_command_admitted "
        "FOREIGN KEY (tenant_id, command_id) REFERENCES inv.tool_claims (tenant_id, command_id)"
    )
    op.execute(f"GRANT SELECT (command_id) ON inv.evidence TO {READER}")
    # The rest of the primary key: without it nobody can prove which rows the reader sees.
    op.execute(f"GRANT SELECT (shard_index) ON inv.shard_commands TO {READER}")
    # Same columns, names and types: grants and security_invoker survive the replacement.
    op.execute(f"CREATE OR REPLACE VIEW inv.slo_executions WITH (security_invoker = true) AS {AFTER}")


def downgrade() -> None:
    op.execute(f"CREATE OR REPLACE VIEW inv.slo_executions WITH (security_invoker = true) AS {BEFORE}")
    op.execute(f"REVOKE SELECT (command_id) ON inv.evidence FROM {READER}")
    op.execute(f"REVOKE SELECT (shard_index) ON inv.shard_commands FROM {READER}")
    op.execute("ALTER TABLE inv.evidence DROP CONSTRAINT evidence_command_admitted")
    op.execute("ALTER TABLE inv.evidence DROP CONSTRAINT evidence_one_per_command")
    # An owner that row security blinds cannot prove emptiness, so the column stays.
    op.execute(
        """
        DO $$ BEGIN
          IF row_security_active('inv.evidence'::regclass) THEN
            RAISE NOTICE 'inv.evidence: command_id kept, rows are not visible to this owner';
          ELSIF EXISTS (SELECT 1 FROM inv.evidence WHERE command_id IS NOT NULL) THEN
            RAISE NOTICE 'inv.evidence: command_id kept, it holds recorded links';
          ELSE
            ALTER TABLE inv.evidence DROP COLUMN command_id;
          END IF;
        END $$
        """
    )
