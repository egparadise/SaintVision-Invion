BEGIN;
CREATE OR REPLACE FUNCTION sv_transition.preserve_unlinked() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    item jsonb;
    scope_tenant uuid;
BEGIN
    IF TG_OP = 'TRUNCATE' THEN
        IF EXISTS (SELECT FROM sv_transition.preserved_registrations) THEN
            RAISE EXCEPTION 'preserved registration prevents truncate';
        END IF;
        RETURN NULL;
    END IF;
    FOR item IN SELECT value FROM jsonb_array_elements(jsonb_build_array(
        CASE WHEN TG_OP <> 'INSERT' THEN to_jsonb(OLD) END,
        CASE WHEN TG_OP <> 'DELETE' THEN to_jsonb(NEW) END))
    LOOP
        IF TG_TABLE_SCHEMA = 'sv_transition' THEN
            scope_tenant := split_part(item->>'scope','/',1)::uuid;
        ELSE
            scope_tenant := (item->>'tenant_id')::uuid;
        END IF;
        IF EXISTS (SELECT FROM sv_transition.preserved_registrations p
                   WHERE p.tenant=scope_tenant AND p.node_id=item->>'node_id') THEN
            RAISE EXCEPTION 'preserved registration cannot be changed, assigned, resumed or reused';
        END IF;
    END LOOP;
    IF TG_OP='DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION sv_transition.preserve_unlinked() FROM PUBLIC;
DO $$
DECLARE
    rel regclass;
BEGIN
    FOREACH rel IN ARRAY ARRAY[
        'inv.nodes'::regclass,'inv.node_channels'::regclass,'inv.node_channel_audit'::regclass,
        'inv.resources'::regclass,'inv.tool_claims'::regclass,'inv.execution_deliveries'::regclass,
        'inv.project_nodes'::regclass,'inv.node_resource_snapshots'::regclass,'sv_transition.reservations'::regclass]
    LOOP
        EXECUTE format('CREATE OR REPLACE TRIGGER preserve_unlinked_row BEFORE INSERT OR UPDATE OR DELETE ON %s '
                       'FOR EACH ROW EXECUTE FUNCTION sv_transition.preserve_unlinked()', rel);
    END LOOP;
END $$;
CREATE OR REPLACE TRIGGER preserve_unlinked_nodes_truncate BEFORE TRUNCATE ON inv.nodes
FOR EACH STATEMENT EXECUTE FUNCTION sv_transition.preserve_unlinked();

CREATE OR REPLACE FUNCTION sv_transition.immutable_preservation_audit() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog,pg_temp AS $$
BEGIN
    RAISE EXCEPTION 'preservation approval is immutable';
END $$;
REVOKE ALL ON FUNCTION sv_transition.immutable_preservation_audit() FROM PUBLIC;
CREATE OR REPLACE TRIGGER immutable_preservation_audit BEFORE UPDATE OR DELETE OR TRUNCATE ON sv_transition.preserved_registrations
FOR EACH STATEMENT EXECUTE FUNCTION sv_transition.immutable_preservation_audit();
-- Reapply this file atomically to upgrade an existing guarded ledger.
CREATE TABLE IF NOT EXISTS sv_transition.preservation_revisions (
    authorization_id uuid PRIMARY KEY,
    root_id uuid NOT NULL REFERENCES sv_transition.preserved_registrations(authorization_id),
    previous_digest text NOT NULL UNIQUE CHECK (previous_digest ~ '^[0-9a-f]{64}$'),
    grant_digest text NOT NULL UNIQUE CHECK (grant_digest ~ '^[0-9a-f]{64}$'),
    approval bytea NOT NULL,
    signatures jsonb NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
REVOKE ALL ON sv_transition.preservation_revisions FROM PUBLIC;
CREATE OR REPLACE TRIGGER immutable_revision_audit
BEFORE UPDATE OR DELETE OR TRUNCATE ON sv_transition.preservation_revisions
FOR EACH STATEMENT EXECUTE FUNCTION sv_transition.immutable_preservation_audit();
COMMIT;
