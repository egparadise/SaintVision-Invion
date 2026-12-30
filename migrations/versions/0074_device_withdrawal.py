"""Keep withdrawn deliveries terminal and out of the dispatch queue."""
from alembic import op

revision = "0074_device_withdrawal"
down_revision = "0073_failure_evidence"
branch_labels = None
depends_on = None

GUARD = """CREATE OR REPLACE FUNCTION inv.guard_delivery() RETURNS trigger LANGUAGE plpgsql AS $body$
BEGIN
 IF TG_OP='INSERT' THEN
  IF NEW.phase<>'queued' OR NEW.operation IS NOT NULL OR NEW.worker_token IS NOT NULL OR NEW.attempts<>0 THEN
   RAISE EXCEPTION 'delivery must begin queued without a worker' USING ERRCODE='23514';
  END IF;
  RETURN NEW;
 END IF;
 IF TG_OP='DELETE' OR
 (NEW.tenant_id,NEW.project_id,NEW.run_id,NEW.node_id,NEW.command_id,NEW.envelope,NEW.created_at)
 IS DISTINCT FROM
 (OLD.tenant_id,OLD.project_id,OLD.run_id,OLD.node_id,OLD.command_id,OLD.envelope,OLD.created_at)
 OR (OLD.phase<>'queued' AND NEW.phase='queued')
 OR ({terminal} AND NEW IS DISTINCT FROM OLD)
 OR NEW.attempts<OLD.attempts THEN
  RAISE EXCEPTION 'immutable delivery content or backwards progress' USING ERRCODE='23514';
 END IF;
 IF NEW.phase='stopped' AND NOT EXISTS (
  SELECT 1 FROM inv.node_stop_receipts r WHERE r.tenant_id=NEW.tenant_id AND r.command_id=NEW.command_id
 ) THEN
  RAISE EXCEPTION 'physical receipt required before stopped delivery' USING ERRCODE='23514';
 END IF;
 IF NEW.operation='execute' AND NEW.worker_token IS NOT NULL AND NEW.worker_token IS DISTINCT FROM OLD.worker_token AND OLD.phase<>'queued' THEN
  RAISE EXCEPTION 'start permission cannot be reissued' USING ERRCODE='23514';
 END IF;
 RETURN NEW;
END; $body$;"""


def configure(terminal, pending, phases):
    op.execute(GUARD.format(terminal=terminal))
    op.execute("DROP INDEX inv.execution_delivery_pending")
    op.execute(f"""CREATE INDEX execution_delivery_pending ON inv.execution_deliveries
                  (tenant_id,next_attempt_at,created_at) WHERE {pending}""")
    op.execute("ALTER TABLE inv.execution_deliveries DROP CONSTRAINT execution_deliveries_phase_check")
    op.execute(f"""ALTER TABLE inv.execution_deliveries ADD CONSTRAINT execution_deliveries_phase_check
                  CHECK (phase IN ({phases}))""")


def upgrade():
    configure("OLD.phase IN ('stopped','withdrawn')", "phase IN ('queued','uncertain')",
              "'queued','uncertain','stopped','withdrawn'")
    # An uninstalled database must never accept an unproven withdrawal. Its DBA
    # replaces this constraint atomically with the ledger-bound authorization.
    op.execute("""DO $guard$ BEGIN
        IF to_regclass('sv_transition.membership_withdrawals') IS NOT NULL THEN
            RAISE EXCEPTION 'pre-release withdrawal installation requires a reviewed migration';
        END IF;
        ALTER TABLE inv.execution_deliveries ADD CONSTRAINT withdrawal_install_required CHECK (phase<>'withdrawn');
    END $guard$""")


def downgrade():
    op.execute("""DO $guard$ BEGIN
        IF to_regclass('sv_transition.membership_withdrawals') IS NOT NULL
           OR EXISTS (SELECT 1 FROM inv.execution_deliveries WHERE phase='withdrawn') THEN
            RAISE EXCEPTION 'withdrawal installation or evidence still present';
        END IF;
    END $guard$""")
    op.execute("ALTER TABLE inv.execution_deliveries DROP CONSTRAINT withdrawal_install_required")
    configure("OLD.phase='stopped'", "phase<>'stopped'", "'queued','uncertain','stopped'")
