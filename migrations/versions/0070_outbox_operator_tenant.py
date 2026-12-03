"""Let an authorized outbox operator check its pinned tenant without a registry grant."""

from alembic import op


revision = "0070_outbox_operator_tenant"
down_revision = "0069_outbox_publish_claims"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE FUNCTION public.outbox_operator_tenant_exists(pin uuid)
        RETURNS boolean
        LANGUAGE sql STABLE STRICT SECURITY INVOKER
        SET search_path = pg_catalog
        RETURN EXISTS (SELECT 1 FROM public.tenants AS t WHERE t.tenant_id = pin)
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION public.outbox_operator_tenant_exists(uuid) FROM PUBLIC, inv_app
    """)
    # Operators inherit the outbox owner's rights. Caller privileges still apply
    # to the registry lookup, even when the migration ran under a different role.
    op.execute("""
        DO $$
        BEGIN
            EXECUTE format(
                'ALTER FUNCTION public.outbox_operator_tenant_exists(uuid) OWNER TO %I',
                pg_get_userbyid((SELECT relowner FROM pg_catalog.pg_class
                                 WHERE oid = 'public.outbox_events'::regclass))
            );
        END
        $$
    """)


def downgrade():
    op.execute("DROP FUNCTION public.outbox_operator_tenant_exists(uuid)")
