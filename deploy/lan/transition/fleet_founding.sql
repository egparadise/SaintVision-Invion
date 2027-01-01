-- Fresh installation only. Never synthesize a withdrawal or a rotation receipt.
CREATE TABLE sv_transition.fleet_foundings (
    operation uuid PRIMARY KEY REFERENCES sv_transition.operations,
    scope text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('begin','cancel','succeed')),
    origin_operation uuid NOT NULL REFERENCES sv_transition.fleet_foundings,
    approval_mode text NOT NULL CHECK(approval_mode IN ('independent-two','single-operator')),
    approval_mode_version bigint NOT NULL CHECK(approval_mode_version >=
        CASE WHEN approval_mode='single-operator' THEN 1 ELSE 0 END),
    CHECK ((convert_from(approval,'UTF8')::jsonb->'approvalMode') IS NOT DISTINCT FROM to_jsonb(approval_mode)
       AND (convert_from(approval,'UTF8')::jsonb->'approvalModeVersion') IS NOT DISTINCT FROM to_jsonb(approval_mode_version)),
    approval bytea NOT NULL, signatures jsonb NOT NULL,
    ca_digest text NOT NULL, control_certificate text NOT NULL,
    control_spki text NOT NULL, signer_spki text NOT NULL,
    backup_digest text NOT NULL, restore_receipt_digest text NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK ((kind='begin')=(operation=origin_operation)),
    UNIQUE(operation,scope),
    CHECK (ca_digest ~ '^[0-9a-f]{64}$' AND control_certificate ~ '^[0-9a-f]{64}$'
       AND control_spki ~ '^[0-9a-f]{64}$' AND signer_spki ~ '^[0-9a-f]{64}$'
       AND backup_digest ~ '^[0-9a-f]{64}$' AND restore_receipt_digest ~ '^[0-9a-f]{64}$')
);
CREATE UNIQUE INDEX one_founding_origin ON sv_transition.fleet_foundings(scope) WHERE kind='begin';
CREATE TABLE sv_transition.founding_members (
    operation uuid NOT NULL, scope text NOT NULL,
    slot text NOT NULL CHECK(slot IN ('node1','node2','node3','node4','node5')),
    node_id text NOT NULL CHECK(node_id ~ '^nod_[0-9A-HJKMNP-TV-Z]{26}$'),
    endpoint text NOT NULL, csr_digest text NOT NULL, spki_digest text NOT NULL,
    leaf_digest text NOT NULL, executable_digest text NOT NULL, fixed_layout jsonb NOT NULL,
    PRIMARY KEY(operation,slot), FOREIGN KEY(operation,scope) REFERENCES sv_transition.fleet_foundings(operation,scope),
    UNIQUE(operation,node_id), UNIQUE(operation,endpoint), UNIQUE(operation,csr_digest),
    UNIQUE(operation,spki_digest), UNIQUE(operation,leaf_digest),
    CHECK (csr_digest ~ '^[0-9a-f]{64}$' AND spki_digest ~ '^[0-9a-f]{64}$'
       AND leaf_digest ~ '^[0-9a-f]{64}$' AND executable_digest ~ '^[0-9a-f]{64}$')
);
CREATE TABLE sv_transition.legacy_registrations (
    tenant uuid NOT NULL, node_id text NOT NULL, epoch uuid NOT NULL,
    operation uuid NOT NULL REFERENCES sv_transition.fleet_foundings,
    node_row jsonb NOT NULL, channel_row jsonb, channel_audit_digest text NOT NULL,
    channel_closed_version bigint, provenance_digest text NOT NULL,
    original_ledger text NOT NULL CHECK(original_ledger='not-found'),
    search_digest text NOT NULL, recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(tenant,node_id),
    CHECK (channel_audit_digest ~ '^[0-9a-f]{64}$' AND provenance_digest ~ '^[0-9a-f]{64}$'
       AND search_digest ~ '^[0-9a-f]{64}$'),
    CHECK (node_row->>'tenant_id'=tenant::text AND node_row->>'node_id'=node_id
       AND node_row->>'status'='offline' AND node_row->>'recovery_epoch'=epoch::text),
    CHECK (channel_closed_version IS NOT DISTINCT FROM
        CASE WHEN (channel_row->>'enabled')::boolean THEN (channel_row->>'version')::bigint+1 END)
);

CREATE FUNCTION sv_transition.guard_legacy() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    IF TG_TABLE_SCHEMA='sv_transition' THEN
        RAISE EXCEPTION 'founding evidence is immutable' USING ERRCODE='23514';
    END IF;
    IF TG_OP='TRUNCATE' THEN
        IF EXISTS (SELECT 1 FROM sv_transition.legacy_registrations) THEN
            RAISE EXCEPTION 'retired registrations must be preserved' USING ERRCODE='23514';
        END IF;
        RETURN NULL;
    END IF;
    IF TG_TABLE_NAME='resource_leases' THEN
        IF EXISTS (SELECT 1 FROM inv.resources r JOIN sv_transition.legacy_registrations l
                   ON (l.tenant,l.node_id)=(r.tenant_id,r.node_id)
                   WHERE (r.tenant_id,r.resource_id)=(NEW.tenant_id,NEW.resource_id)) THEN
            RAISE EXCEPTION 'retired resource' USING ERRCODE='23514';
        END IF;
        RETURN NEW;
    END IF;
    IF TG_OP <> 'INSERT' AND EXISTS (SELECT 1 FROM sv_transition.legacy_registrations
        WHERE tenant=OLD.tenant_id AND node_id=OLD.node_id) THEN
        RAISE EXCEPTION 'retired registration is immutable' USING ERRCODE='23514';
    END IF;
    IF TG_OP='DELETE' THEN RETURN OLD; END IF;
    IF EXISTS (SELECT 1 FROM sv_transition.legacy_registrations
        WHERE tenant=NEW.tenant_id AND node_id=NEW.node_id) THEN
        RAISE EXCEPTION 'retired registration' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION sv_transition.guard_legacy() FROM PUBLIC;
CREATE TRIGGER founding_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON sv_transition.fleet_foundings
FOR EACH STATEMENT EXECUTE FUNCTION sv_transition.guard_legacy();
CREATE TRIGGER founding_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON sv_transition.legacy_registrations
FOR EACH STATEMENT EXECUTE FUNCTION sv_transition.guard_legacy();
CREATE TRIGGER founding_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON sv_transition.founding_members
FOR EACH STATEMENT EXECUTE FUNCTION sv_transition.guard_legacy();
CREATE TRIGGER founding_fence BEFORE INSERT OR UPDATE OR DELETE ON inv.nodes
FOR EACH ROW EXECUTE FUNCTION sv_transition.guard_legacy();
CREATE TRIGGER founding_no_truncate BEFORE TRUNCATE ON inv.nodes
FOR EACH STATEMENT EXECUTE FUNCTION sv_transition.guard_legacy();
CREATE TRIGGER founding_fence BEFORE INSERT OR UPDATE OR DELETE ON inv.node_channels
FOR EACH ROW EXECUTE FUNCTION sv_transition.guard_legacy();
CREATE TRIGGER founding_no_truncate BEFORE TRUNCATE ON inv.node_channels
FOR EACH STATEMENT EXECUTE FUNCTION sv_transition.guard_legacy();
CREATE TRIGGER founding_fence BEFORE INSERT OR UPDATE OR DELETE ON inv.node_channel_audit
FOR EACH ROW EXECUTE FUNCTION sv_transition.guard_legacy();
CREATE TRIGGER founding_no_truncate BEFORE TRUNCATE ON inv.node_channel_audit
FOR EACH STATEMENT EXECUTE FUNCTION sv_transition.guard_legacy();
CREATE TRIGGER founding_fence BEFORE INSERT OR UPDATE OR DELETE ON inv.project_nodes
FOR EACH ROW EXECUTE FUNCTION sv_transition.guard_legacy();
CREATE TRIGGER founding_no_truncate BEFORE TRUNCATE ON inv.project_nodes
FOR EACH STATEMENT EXECUTE FUNCTION sv_transition.guard_legacy();
CREATE TRIGGER founding_fence BEFORE INSERT OR UPDATE OR DELETE ON inv.resources
FOR EACH ROW EXECUTE FUNCTION sv_transition.guard_legacy();
CREATE TRIGGER founding_no_truncate BEFORE TRUNCATE ON inv.resources
FOR EACH STATEMENT EXECUTE FUNCTION sv_transition.guard_legacy();
CREATE TRIGGER founding_fence BEFORE INSERT OR UPDATE OR DELETE ON inv.tool_claims
FOR EACH ROW EXECUTE FUNCTION sv_transition.guard_legacy();
CREATE TRIGGER founding_no_truncate BEFORE TRUNCATE ON inv.tool_claims
FOR EACH STATEMENT EXECUTE FUNCTION sv_transition.guard_legacy();
CREATE TRIGGER founding_fence BEFORE INSERT OR UPDATE OR DELETE ON inv.execution_deliveries
FOR EACH ROW EXECUTE FUNCTION sv_transition.guard_legacy();
CREATE TRIGGER founding_no_truncate BEFORE TRUNCATE ON inv.execution_deliveries
FOR EACH STATEMENT EXECUTE FUNCTION sv_transition.guard_legacy();
CREATE TRIGGER founding_fence BEFORE INSERT OR UPDATE OR DELETE ON inv.execution_sessions
FOR EACH ROW EXECUTE FUNCTION sv_transition.guard_legacy();
CREATE TRIGGER founding_no_truncate BEFORE TRUNCATE ON inv.execution_sessions
FOR EACH STATEMENT EXECUTE FUNCTION sv_transition.guard_legacy();
CREATE TRIGGER founding_fence BEFORE INSERT OR UPDATE OR DELETE ON inv.node_resource_snapshots
FOR EACH ROW EXECUTE FUNCTION sv_transition.guard_legacy();
CREATE TRIGGER founding_no_truncate BEFORE TRUNCATE ON inv.node_resource_snapshots
FOR EACH STATEMENT EXECUTE FUNCTION sv_transition.guard_legacy();
CREATE TRIGGER founding_lease BEFORE INSERT OR UPDATE ON inv.resource_leases
FOR EACH ROW EXECUTE FUNCTION sv_transition.guard_legacy();

-- Run before the permanent freeze is installed for this specific registration.
CREATE FUNCTION sv_transition.detach_legacy() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    IF current_setting('inv.tenant_id',true)::uuid IS DISTINCT FROM NEW.tenant
       OR NOT EXISTS (SELECT 1 FROM inv.nodes n WHERE n.tenant_id=NEW.tenant
          AND n.node_id=NEW.node_id AND n.status='offline' AND to_jsonb(n)=NEW.node_row)
       OR EXISTS (SELECT 1 FROM inv.node_channels c WHERE c.tenant_id=NEW.tenant
          AND c.node_id=NEW.node_id AND c.enabled) THEN
        RAISE EXCEPTION 'legacy registration not ready';
    END IF;
    UPDATE inv.project_nodes SET enabled=false
      WHERE tenant_id=NEW.tenant AND node_id=NEW.node_id AND enabled;
    UPDATE inv.resources SET offered=0
      WHERE tenant_id=NEW.tenant AND node_id=NEW.node_id AND offered<>0;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION sv_transition.detach_legacy() FROM PUBLIC;
CREATE TRIGGER founding_detach BEFORE INSERT ON sv_transition.legacy_registrations
FOR EACH ROW EXECUTE FUNCTION sv_transition.detach_legacy();

CREATE TRIGGER single_document_use AFTER INSERT ON sv_transition.fleet_foundings
    FOR EACH ROW EXECUTE FUNCTION inv.require_single_document_use();
