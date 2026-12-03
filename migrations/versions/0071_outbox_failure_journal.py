"""Prospective, tenant-bound O6 failure episode journal."""

from importlib.resources import files

from alembic import context, op

revision = "0071_outbox_failure_journal"
down_revision = "0070_outbox_operator_tenant"
branch_labels = None
depends_on = None


def upgrade():
    sql = files("inv").joinpath("migrations/0071_outbox_failure_journal.sql").read_text("utf-8")
    if context.is_offline_mode():
        context.get_context().impl.static_output(sql)
    else:
        op.get_bind().connection.driver_connection.execute(sql)


def downgrade():
    # Preserve every historical row, but close the capture interval and remove
    # the callable interfaces. A subsequent upgrade starts a fresh interval.
    op.execute("LOCK TABLE public.outbox_events IN ACCESS EXCLUSIVE MODE")
    for trigger in ("o6_assign", "o6_capture", "o6_reset"):
        op.execute(f"DROP TRIGGER {trigger} ON public.outbox_events")
    for policy, table in (
        ("o6_outbox_scope", "outbox_events"),
        ("o6_idempotency_scope", "idempotency_records"),
        ("o6_audit_scope", "audit_events"),
    ):
        op.execute(f"DROP POLICY {policy} ON public.{table}")
    op.execute(
        "REVOKE SELECT (outbox_id,event_id,tenant_id,status,failure_episode), "
        "UPDATE (status,publish_attempts,last_error,published_at) "
        "ON public.outbox_events FROM inv_o6_guard"
    )
    op.execute(
        "REVOKE INSERT, SELECT (event_id,occurred_at,tenant_id) "
        "ON public.audit_events FROM inv_o6_guard"
    )
    op.execute(
        "REVOKE SELECT, INSERT, UPDATE (request_sha256,response_body,expires_at) "
        "ON public.idempotency_records FROM inv_o6_guard"
    )
    op.execute("ALTER TABLE public.outbox_events DROP COLUMN failure_episode")
    for signature in (
        "dispose(uuid,text,uuid,uuid,text,text)",
        "current_episode(uuid,text)",
        "window_summary(uuid,timestamptz,timestamptz,boolean)",
        "new_ulid()",
        "assign_episode()",
        "capture()",
        "require_binding(uuid,text)",
    ):
        op.execute(f"DROP FUNCTION o6.{signature}")
    op.execute("REVOKE ALL ON ALL TABLES IN SCHEMA o6 FROM inv_o6_guard")
    op.execute("REVOKE USAGE ON SCHEMA o6 FROM inv_o6_guard, inv_o6_command, inv_o6_reader")
    op.execute("""DO $$ BEGIN
        EXECUTE format('ALTER SCHEMA o6 RENAME TO %I',
                       'o6_archive_' || replace(gen_random_uuid()::text, '-', ''));
    END $$""")
