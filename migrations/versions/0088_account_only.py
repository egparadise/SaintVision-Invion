"""Allow audited, project-free identity bootstrap without rewriting legacy events."""
from alembic import op

revision = "0088_account_only"
down_revision = "0087_business_node_links"
branch_labels = depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE inv.account_provisioning_events
      ALTER COLUMN project_id DROP NOT NULL,
      DROP CONSTRAINT account_provisioning_events_grant_scope_check,
      ADD CONSTRAINT account_provisioning_events_grant_scope_check CHECK (
        (project_id IS NULL AND grant_scope='account-only') OR
        (project_id IS NOT NULL AND grant_scope IN ('request','approve','request-and-approve'))
      );
    """)


def downgrade():
    op.execute("""
    LOCK TABLE inv.account_provisioning_events IN ACCESS EXCLUSIVE MODE;
    DO $$ BEGIN
      IF pg_catalog.row_security_active('inv.account_provisioning_events'::pg_catalog.regclass)
         OR EXISTS (SELECT FROM inv.account_provisioning_events WHERE project_id IS NULL) THEN
        RAISE EXCEPTION 'cannot discard account-only audit history';
      END IF;
    END $$;
    ALTER TABLE inv.account_provisioning_events
      ALTER COLUMN project_id SET NOT NULL,
      DROP CONSTRAINT account_provisioning_events_grant_scope_check,
      ADD CONSTRAINT account_provisioning_events_grant_scope_check
        CHECK(grant_scope IN ('request','approve','request-and-approve'));
    """)
