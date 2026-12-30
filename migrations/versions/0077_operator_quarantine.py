"""Record operator quarantine under an existing two-person containment approval."""
from alembic import op

revision = "0077_operator_quarantine"
down_revision = "0076_node_renewal_fence"
branch_labels = None
depends_on = None


def operations(values):
    for table in ("containment_requests", "containment_approvals"):
        op.execute(f"ALTER TABLE inv.{table} DROP CONSTRAINT {table}_operation_check")
        op.execute(f"ALTER TABLE inv.{table} ADD CONSTRAINT {table}_operation_check CHECK(operation IN ({values}))")


def upgrade():
    operations("'kill','clear','drain','resume','quarantine'")
    op.execute("""ALTER TABLE inv.containment_approvals ADD COLUMN quarantine_evidence jsonb,
        ADD CHECK ((operation='quarantine')=(quarantine_evidence IS NOT NULL))""")
    op.execute("""CREATE INDEX operator_quarantine_node ON inv.containment_requests
        (tenant_id,node_id) WHERE operation='quarantine' AND response IS NOT NULL""")
    op.execute("CREATE SEQUENCE inv.operator_quarantine_clock_us CACHE 1")
    op.execute("""CREATE FUNCTION inv.operator_quarantine_now() RETURNS timestamptz
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
        DECLARE t timestamptz; us bigint; hi bigint;
        BEGIN
          PERFORM pg_advisory_xact_lock(hashtextextended('inv.operator_quarantine_clock_us',0));
          t := clock_timestamp();
          us := (extract(epoch FROM t)*1000000)::bigint;
          SELECT last_value INTO STRICT hi FROM inv.operator_quarantine_clock_us;
          IF us<=hi THEN RAISE EXCEPTION 'operator quarantine clock did not advance'; END IF;
          PERFORM setval('inv.operator_quarantine_clock_us'::regclass,us);
          RETURN t;
        END $$""")
    op.execute("REVOKE ALL ON FUNCTION inv.operator_quarantine_now() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION inv.operator_quarantine_now() TO inv_kernel")
    op.execute("""CREATE FUNCTION inv.guard_operator_quarantine_exit() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
        DECLARE entered bigint;
        BEGIN
          SELECT max((r.response->'control'->>'version')::bigint) INTO entered
            FROM inv.containment_requests r WHERE r.tenant_id=OLD.tenant_id AND r.node_id=OLD.node_id
             AND r.operation='quarantine' AND r.response IS NOT NULL;
          IF entered IS NULL OR EXISTS (
            SELECT 1 FROM inv.containment_requests r WHERE r.tenant_id=OLD.tenant_id
            AND r.node_id=OLD.node_id AND r.operation='resume'
            AND (r.response->'control'->>'version')::bigint > entered
          ) THEN RETURN NEW; END IF;
          IF NEW.status='online' AND EXISTS (
            SELECT 1 FROM inv.containment_requests r JOIN inv.containment_approvals a
              ON a.tenant_id=r.tenant_id AND a.consumed_request_id=r.request_id
            JOIN inv.node_controls c ON c.tenant_id=r.tenant_id AND c.node_id=r.node_id
            WHERE r.tenant_id=OLD.tenant_id AND r.node_id=OLD.node_id AND r.operation='resume'
            AND r.response IS NULL AND a.operation='resume' AND a.status='consumed'
            AND a.node_id=r.node_id AND a.expected_version=c.version AND c.version>=entered
          ) THEN RETURN NEW; END IF;
          RAISE EXCEPTION 'operator quarantine requires an approved resume or permanent withdrawal';
        END $$""")
    op.execute("REVOKE ALL ON FUNCTION inv.guard_operator_quarantine_exit() FROM PUBLIC")
    op.execute("""CREATE TRIGGER operator_quarantine_exit BEFORE UPDATE OF status ON inv.nodes
        FOR EACH ROW WHEN (OLD.status='quarantined' AND NEW.status IS DISTINCT FROM OLD.status)
        EXECUTE FUNCTION inv.guard_operator_quarantine_exit()""")


def downgrade():
    op.execute("""DO $$ BEGIN IF row_security_active('inv.containment_approvals'::regclass)
        OR row_security_active('inv.containment_requests'::regclass)
        OR EXISTS (SELECT 1 FROM inv.containment_requests WHERE operation='quarantine')
        OR EXISTS (SELECT 1 FROM inv.containment_approvals WHERE operation='quarantine')
        THEN RAISE EXCEPTION 'operator quarantine evidence must be retained'; END IF; END $$""")
    op.execute("DROP TRIGGER operator_quarantine_exit ON inv.nodes")
    op.execute("DROP FUNCTION inv.guard_operator_quarantine_exit()")
    op.execute("DROP FUNCTION inv.operator_quarantine_now()")
    op.execute("DROP SEQUENCE inv.operator_quarantine_clock_us")
    op.execute("DROP INDEX inv.operator_quarantine_node")
    op.execute("ALTER TABLE inv.containment_approvals DROP COLUMN quarantine_evidence")
    operations("'kill','clear','drain','resume'")
