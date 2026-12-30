"""Add the independent per-device admission fence for regular renewal."""
from pathlib import Path

from alembic import op


revision = "0076_node_renewal_fence"
down_revision = "0075_long_running_executions"
branch_labels = None
depends_on = None


def upgrade():
    root = Path(__file__).resolve().parents[2]
    schema = root / "services/control-plane/src/inv/migrations/0028_node_renewal_fences.sql"
    op.execute(schema.read_text(encoding="utf-8"))


def downgrade():
    op.execute("""
        LOCK TABLE inv.node_renewal_scopes, inv.node_renewal_fences,
                   inv.node_renewal_checks IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
            IF row_security_active('inv.node_renewal_scopes'::regclass)
               OR EXISTS(SELECT FROM inv.node_renewal_scopes) THEN
                RAISE EXCEPTION 'renewal scope or evidence requires preservation';
            END IF;
        END $$;
        DROP TABLE inv.node_renewal_checks, inv.node_renewal_fences, inv.node_renewal_scopes;
        DROP FUNCTION inv.guard_node_renewal_phase();
    """)
