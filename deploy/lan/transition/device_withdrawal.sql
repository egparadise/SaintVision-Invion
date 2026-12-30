-- Install through the reviewed package as the DBA, in one transaction.
CREATE TABLE sv_transition.membership_withdrawals (
    authorization uuid PRIMARY KEY,
    tenant uuid NOT NULL,
    epoch uuid NOT NULL,
    original_commit text NOT NULL CHECK (original_commit ~ '^[0-9a-f]{64}$'),
    generation integer NOT NULL CHECK (generation > 0),
    removed_node text NOT NULL,
    removed_slot text NOT NULL CHECK (removed_slot IN ('node1','node2','node3','node4','node5')),
    approval bytea NOT NULL,
    signatures jsonb NOT NULL,
    confirmed_at timestamptz NOT NULL,
    receipt jsonb NOT NULL,
    work_snapshot jsonb NOT NULL,
    UNIQUE (tenant,epoch,original_commit,generation),
    UNIQUE (tenant,removed_node),
    UNIQUE (tenant,removed_node,authorization),
    FOREIGN KEY (tenant,removed_node) REFERENCES inv.nodes(tenant_id,node_id)
);
REVOKE ALL ON sv_transition.membership_withdrawals FROM PUBLIC;
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON sv_transition.membership_withdrawals
FOR EACH ROW EXECUTE FUNCTION inv.immutable_record();

ALTER TABLE inv.resource_leases ADD COLUMN withdrawal_authorization uuid REFERENCES sv_transition.membership_withdrawals(authorization);
ALTER TABLE inv.resource_leases DROP CONSTRAINT lease_release_proof;
ALTER TABLE inv.resource_leases ADD CONSTRAINT lease_release_proof CHECK (
 (released_at IS NULL AND num_nonnulls(stop_receipt,reservation_abort,withdrawal_authorization)=0)
 OR (released_at IS NOT NULL AND num_nonnulls(stop_receipt,reservation_abort,withdrawal_authorization)=1)
);
ALTER TABLE inv.execution_deliveries ADD COLUMN withdrawal_authorization uuid;
ALTER TABLE inv.execution_deliveries ADD FOREIGN KEY(tenant_id,node_id,withdrawal_authorization)
    REFERENCES sv_transition.membership_withdrawals(tenant,removed_node,authorization);
ALTER TABLE inv.execution_deliveries DROP CONSTRAINT execution_deliveries_phase_check;
ALTER TABLE inv.execution_deliveries ADD CHECK (phase IN ('queued','uncertain','stopped','withdrawn'));
ALTER TABLE inv.execution_deliveries ADD CHECK ((phase='withdrawn')=(withdrawal_authorization IS NOT NULL));

CREATE FUNCTION sv_transition.withdrawal_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE retired boolean;
BEGIN
 IF TG_TABLE_NAME='resource_leases' THEN
    IF TG_OP='UPDATE' AND OLD.withdrawal_authorization IS NOT NULL AND NEW IS DISTINCT FROM OLD THEN
       RAISE EXCEPTION 'withdrawn lease is final';
    END IF;
    IF NEW.withdrawal_authorization IS NOT NULL AND NOT EXISTS (
      SELECT FROM sv_transition.membership_withdrawals w JOIN inv.resources r
        ON (r.tenant_id,r.node_id)=(w.tenant,w.removed_node)
      WHERE w.authorization=NEW.withdrawal_authorization AND r.resource_id=NEW.resource_id
        AND r.tenant_id=NEW.tenant_id AND w.work_snapshot->'leases' ? NEW.lease_id
    ) THEN RAISE EXCEPTION 'lease not in approved withdrawal'; END IF;
    RETURN NEW;
 END IF;
 SELECT EXISTS(SELECT FROM sv_transition.membership_withdrawals w
       WHERE w.tenant=NEW.tenant_id AND w.removed_node=NEW.node_id) INTO retired;
 IF NOT retired THEN RETURN NEW; END IF;
 IF TG_TABLE_NAME='execution_deliveries' THEN
    IF TG_OP='UPDATE' AND OLD.phase IN ('queued','uncertain') AND NEW.phase='withdrawn'
      AND EXISTS(SELECT FROM sv_transition.membership_withdrawals w WHERE w.authorization=NEW.withdrawal_authorization
       AND w.work_snapshot->'deliveries' ? NEW.command_id::text)
    THEN RETURN NEW; END IF;
 ELSIF TG_TABLE_NAME='node_channels' THEN
    IF TG_OP='UPDATE' AND NOT NEW.enabled AND NEW.version=OLD.version+1
      AND NEW.certificate_sha256=OLD.certificate_sha256 THEN RETURN NEW; END IF;
 ELSIF TG_TABLE_NAME='resources' THEN
    IF TG_OP='UPDATE' AND NEW.offered=0 AND NEW.node_id=OLD.node_id THEN RETURN NEW; END IF;
 END IF;
 RAISE EXCEPTION 'permanently withdrawn device' USING ERRCODE='23514';
END $$;
REVOKE ALL ON FUNCTION sv_transition.withdrawal_guard() FROM PUBLIC;
CREATE TRIGGER withdrawal_fence BEFORE INSERT OR UPDATE ON inv.nodes FOR EACH ROW EXECUTE FUNCTION sv_transition.withdrawal_guard();
CREATE TRIGGER withdrawal_fence BEFORE INSERT OR UPDATE ON inv.node_channels FOR EACH ROW EXECUTE FUNCTION sv_transition.withdrawal_guard();
CREATE TRIGGER withdrawal_fence BEFORE INSERT OR UPDATE ON inv.resources FOR EACH ROW EXECUTE FUNCTION sv_transition.withdrawal_guard();
CREATE TRIGGER withdrawal_fence BEFORE INSERT OR UPDATE ON inv.resource_leases FOR EACH ROW EXECUTE FUNCTION sv_transition.withdrawal_guard();
CREATE TRIGGER withdrawal_fence BEFORE INSERT OR UPDATE ON inv.execution_deliveries FOR EACH ROW EXECUTE FUNCTION sv_transition.withdrawal_guard();
