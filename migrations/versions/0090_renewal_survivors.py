"""Append-only evidence for continuing a regular batch after revocation."""
from alembic import op

revision = "0090_renewal_survivors"
down_revision = "0089_project_authority"
branch_labels = depends_on = None

TABLES = ("renewal_departures", "renewal_departure_closures")


def upgrade():
    op.execute("""
    CREATE TABLE inv.renewal_departures (
        authorization_id uuid PRIMARY KEY,
        tenant uuid NOT NULL, epoch uuid NOT NULL, batch_sha text NOT NULL,
        original_commit text NOT NULL, removed_node text NOT NULL,
        revoked_version bigint NOT NULL CHECK (revoked_version > 1),
        generation integer NOT NULL CHECK (generation > 0),
        previous_sha text, approval bytea NOT NULL CHECK (octet_length(approval) BETWEEN 1 AND 32768),
        signatures jsonb NOT NULL CHECK (jsonb_typeof(signatures)='object'),
        approval_sha text NOT NULL UNIQUE CHECK (approval_sha=encode(sha256(approval),'hex')),
        applied_at timestamptz NOT NULL,
        CHECK (batch_sha ~ '^[0-9a-f]{64}$' AND original_commit ~ '^[0-9a-f]{64}$'),
        CHECK ((generation=1)=(previous_sha IS NULL)),
        UNIQUE(tenant,epoch,generation), UNIQUE NULLS NOT DISTINCT(tenant,epoch,previous_sha),
        UNIQUE(tenant,epoch,batch_sha,removed_node), UNIQUE(tenant,epoch,original_commit),
        UNIQUE(tenant,removed_node), UNIQUE(tenant,epoch,authorization_id),
        FOREIGN KEY (tenant,removed_node) REFERENCES inv.nodes(tenant_id,node_id)
    );
    CREATE TABLE inv.renewal_departure_closures (
        authorization_id uuid PRIMARY KEY, tenant uuid NOT NULL, epoch uuid NOT NULL,
        archive bytea NOT NULL CHECK(octet_length(archive) BETWEEN 1 AND 1048576),
        archive_sha text NOT NULL UNIQUE CHECK(archive_sha=encode(sha256(archive),'hex')),
        closed_at timestamptz NOT NULL,
        FOREIGN KEY (tenant,epoch,authorization_id)
          REFERENCES inv.renewal_departures(tenant,epoch,authorization_id)
    );
    CREATE FUNCTION inv.renewal_departure_immutable() RETURNS trigger
      LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
      BEGIN RAISE EXCEPTION 'immutable renewal evidence'; END $$;
    REVOKE ALL ON FUNCTION inv.renewal_departure_immutable() FROM PUBLIC;
    """)
    for table in TABLES:
        op.execute(f"""
        REVOKE ALL ON inv.{table} FROM PUBLIC, inv_kernel, inv_renewal_worker;
        ALTER TABLE inv.{table} ENABLE ROW LEVEL SECURITY;
        ALTER TABLE inv.{table} FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON inv.{table}
          USING (tenant=nullif(current_setting('inv.tenant_id',true),'')::uuid)
          WITH CHECK (tenant=nullif(current_setting('inv.tenant_id',true),'')::uuid);
        CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON inv.{table}
          FOR EACH STATEMENT EXECUTE FUNCTION inv.renewal_departure_immutable();
        """)


def downgrade():
    op.execute("""
    LOCK TABLE inv.renewal_departures, inv.renewal_departure_closures IN ACCESS EXCLUSIVE MODE;
    DO $guard$ BEGIN
      IF row_security_active('inv.renewal_departures'::regclass)
         OR row_security_active('inv.renewal_departure_closures'::regclass)
         OR EXISTS(SELECT FROM inv.renewal_departures)
         OR EXISTS(SELECT FROM inv.renewal_departure_closures) THEN
         RAISE EXCEPTION 'cannot discard renewal evidence or inspect a filtered ledger';
      END IF;
      IF to_regprocedure('sv_transition.renewal_departure_read(uuid,uuid,text)') IS NOT NULL THEN
         RAISE EXCEPTION 'remove the empty renewal transition extension first';
      END IF;
    END $guard$;
    DROP TABLE inv.renewal_departure_closures, inv.renewal_departures;
    DROP FUNCTION inv.renewal_departure_immutable();
    """)
