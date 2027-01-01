-- Install through the reviewed package as the DBA, in one transaction.
-- Sequence advancements survive rollback, including a rejection for an expired document.
CREATE SEQUENCE sv_transition.withdrawal_clock_us AS bigint MINVALUE 1 CACHE 1;
REVOKE ALL ON SEQUENCE sv_transition.withdrawal_clock_us FROM PUBLIC;
CREATE FUNCTION sv_transition.withdrawal_now() RETURNS timestamptz
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE measured timestamptz; micros bigint; high bigint;
BEGIN
    IF NOT pg_try_advisory_xact_lock(hashtextextended('sv_transition.withdrawal_clock_us',0)) THEN
        RAISE EXCEPTION 'withdrawal clock busy';
    END IF;
    measured := clock_timestamp();
    micros := (extract(epoch FROM measured)*1000000)::bigint;
    SELECT last_value INTO high FROM sv_transition.withdrawal_clock_us;
    IF micros < high THEN RAISE EXCEPTION 'withdrawal database clock moved backwards'; END IF;
    PERFORM setval('sv_transition.withdrawal_clock_us'::regclass,micros,true);
    RETURN measured;
END $$;
REVOKE ALL ON FUNCTION sv_transition.withdrawal_now() FROM PUBLIC;

CREATE TABLE sv_transition.membership_withdrawals (
    authorization_id uuid PRIMARY KEY,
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
    evidence_records jsonb NOT NULL,
    UNIQUE (tenant,epoch,original_commit,generation),
    UNIQUE (tenant,removed_node),
    UNIQUE (tenant,removed_node,authorization_id),
    FOREIGN KEY (tenant,removed_node) REFERENCES inv.nodes(tenant_id,node_id)
);
REVOKE ALL ON sv_transition.membership_withdrawals FROM PUBLIC;
CREATE TRIGGER single_document_use AFTER INSERT ON sv_transition.membership_withdrawals
FOR EACH ROW EXECUTE FUNCTION inv.require_single_document_use();
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON sv_transition.membership_withdrawals
FOR EACH ROW EXECUTE FUNCTION inv.immutable_record();

ALTER TABLE inv.resource_leases ADD COLUMN withdrawal_authorization uuid REFERENCES sv_transition.membership_withdrawals(authorization_id);
ALTER TABLE inv.resource_leases DROP CONSTRAINT lease_release_proof;
ALTER TABLE inv.resource_leases ADD CONSTRAINT lease_release_proof CHECK (
 (released_at IS NULL AND num_nonnulls(stop_receipt,reservation_abort,withdrawal_authorization)=0)
 OR (released_at IS NOT NULL AND num_nonnulls(stop_receipt,reservation_abort,withdrawal_authorization)=1)
);
ALTER TABLE inv.execution_deliveries ADD COLUMN withdrawal_authorization uuid;
ALTER TABLE inv.execution_deliveries ADD FOREIGN KEY(tenant_id,node_id,withdrawal_authorization)
    REFERENCES sv_transition.membership_withdrawals(tenant,removed_node,authorization_id);
ALTER TABLE inv.execution_deliveries DROP CONSTRAINT withdrawal_install_required;
ALTER TABLE inv.execution_deliveries ADD CHECK ((phase='withdrawn')=(withdrawal_authorization IS NOT NULL));

CREATE TABLE sv_transition.replacement_enrollments (
    withdrawal_id uuid PRIMARY KEY REFERENCES sv_transition.membership_withdrawals,
    grant_id uuid UNIQUE NOT NULL,
    nonce text UNIQUE NOT NULL CHECK(nonce ~ '^[0-9a-f]{64}$'),
    node_id text UNIQUE NOT NULL,
    certificate text UNIQUE NOT NULL CHECK(certificate ~ '^[0-9a-f]{64}$'),
    approval bytea NOT NULL,
    signatures jsonb NOT NULL,
    unchecked integer NOT NULL CHECK(unchecked>=0),
    retired_config jsonb NOT NULL,
    policy bytea NOT NULL,
    registered_at timestamptz NOT NULL
);
CREATE TABLE sv_transition.replacement_readiness (
    grant_id uuid PRIMARY KEY REFERENCES sv_transition.replacement_enrollments(grant_id),
    signed_floor bytea NOT NULL,
    floor_sha text NOT NULL CHECK(floor_sha ~ '^[0-9a-f]{64}$'),
    authenticated_at timestamptz NOT NULL
);
REVOKE ALL ON sv_transition.replacement_enrollments, sv_transition.replacement_readiness FROM PUBLIC;
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON sv_transition.replacement_enrollments
FOR EACH ROW EXECUTE FUNCTION inv.immutable_record();
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON sv_transition.replacement_readiness
FOR EACH ROW EXECUTE FUNCTION inv.immutable_record();

-- Recorded after survivor renewal and an authenticated isolated restore. Its
-- single consumption happens in the ordinary two-person clear transaction.
CREATE TABLE sv_transition.withdrawal_releases (
    digest text PRIMARY KEY CHECK (digest ~ '^[0-9a-f]{64}$'),
    authorization_id uuid NOT NULL REFERENCES sv_transition.membership_withdrawals(authorization_id),
    gate_version bigint NOT NULL,
    expires_at timestamptz NOT NULL,
    members jsonb NOT NULL CHECK (jsonb_typeof(members)='array' AND jsonb_array_length(members) BETWEEN 3 AND 5),
    signed_backup bytea NOT NULL,
    backup_signature bytea NOT NULL,
    restored_record bytea NOT NULL,
    restore_signature bytea NOT NULL,
    used_by uuid
);
REVOKE ALL ON sv_transition.withdrawal_releases FROM PUBLIC;
CREATE UNIQUE INDEX one_completed_withdrawal_release ON sv_transition.withdrawal_releases(authorization_id,gate_version)
WHERE used_by IS NOT NULL;

-- A verified backup may be reused only until its first successful clear.
CREATE FUNCTION sv_transition.guard_withdrawal_release() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    IF TG_OP='INSERT' THEN
        IF NEW.used_by IS NULL THEN RETURN NEW; END IF;
    ELSIF TG_OP='UPDATE' THEN
        IF OLD.used_by IS NULL AND NEW.used_by IS NOT NULL
           AND (to_jsonb(NEW)-'used_by')=(to_jsonb(OLD)-'used_by') THEN RETURN NEW; END IF;
    END IF;
    RAISE EXCEPTION 'withdrawal release evidence is immutable';
END $$;
REVOKE ALL ON FUNCTION sv_transition.guard_withdrawal_release() FROM PUBLIC;
CREATE TRIGGER immutable_restore BEFORE INSERT OR UPDATE OR DELETE ON sv_transition.withdrawal_releases
FOR EACH ROW EXECUTE FUNCTION sv_transition.guard_withdrawal_release();

CREATE FUNCTION sv_transition.check_withdrawal_clear(p_tenant uuid,p_previous bigint)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE w sv_transition.membership_withdrawals; proof sv_transition.withdrawal_releases;
        approval_id uuid; n integer;
        added sv_transition.replacement_enrollments;
        evidence sv_transition.replacement_readiness;
        original_members jsonb;
BEGIN
 SELECT * INTO w FROM sv_transition.membership_withdrawals
 WHERE tenant=p_tenant AND epoch=(SELECT epoch FROM inv.control_epoch WHERE singleton)
 ORDER BY generation DESC LIMIT 1;
 IF NOT FOUND THEN RETURN; END IF;
 IF jsonb_array_length(w.receipt->'remaining')=2 THEN
   RAISE EXCEPTION 'two survivors: assignment requires an owner policy decision';
 END IF;
 SELECT * INTO proof FROM sv_transition.withdrawal_releases WHERE authorization_id=w.authorization_id
 AND gate_version=p_previous AND expires_at>clock_timestamp() AND used_by IS NULL
 ORDER BY expires_at DESC LIMIT 1 FOR UPDATE;
 IF NOT FOUND THEN
   -- Ordinary subsequent clear can reuse the established membership only while
   -- every live identity and credential still matches this withdrawal generation.
   SELECT * INTO proof FROM sv_transition.withdrawal_releases
   WHERE authorization_id=w.authorization_id AND used_by IS NOT NULL
   ORDER BY gate_version DESC LIMIT 1;
   IF NOT FOUND THEN RAISE EXCEPTION 'survivor renewal and verified restore required'; END IF;
 END IF;
 SELECT a.approval_id INTO STRICT approval_id
 FROM inv.containment_approvals a JOIN inv.containment_requests r
 ON (r.tenant_id,r.request_id)=(a.tenant_id,a.consumed_request_id)
 WHERE a.tenant_id=p_tenant AND a.recovery_epoch=w.epoch AND a.operation='clear' AND r.operation='clear'
 AND a.status='consumed' AND a.expected_version=p_previous AND a.gate_version=p_previous
 AND a.expires_at>clock_timestamp() AND a.xmin=pg_current_xact_id()::xid AND r.xmin=pg_current_xact_id()::xid
 AND ((a.approval_mode='independent-two' AND
       (SELECT count(DISTINCT v.person_id) FROM inv.containment_votes v
        WHERE v.tenant_id=p_tenant AND v.approval_id=a.approval_id AND v.decision='approve'
        AND v.person_id<>a.requester_person_id)=2)
      OR (a.approval_mode='single-operator' AND EXISTS (
          SELECT FROM inv.single_use_proof(p_tenant,'containment',a.approval_id::text) u
          WHERE u.used_now AND u.decision='approve' AND u.digest=a.content_digest
          AND u.approval_mode_version=a.approval_mode_version AND u.use_ref=a.consumed_request_id::text)));
 IF EXISTS(SELECT FROM inv.node_channels c WHERE c.tenant_id=p_tenant AND c.enabled AND NOT EXISTS(
     SELECT FROM jsonb_array_elements(proof.members) m WHERE c.node_id=m->>'nodeId'))
 THEN RAISE EXCEPTION 'unrecognized active channel'; END IF;
 original_members := proof.members;
 SELECT * INTO added FROM sv_transition.replacement_enrollments WHERE withdrawal_id=w.authorization_id;
 IF FOUND THEN
   SELECT * INTO evidence FROM sv_transition.replacement_readiness WHERE grant_id=added.grant_id;
   IF NOT FOUND OR jsonb_array_length(proof.members)<>5 OR evidence.authenticated_at<=added.registered_at
      OR NOT EXISTS (
        SELECT FROM jsonb_array_elements(proof.members) m
        JOIN inv.node_channels c ON c.tenant_id=p_tenant AND c.node_id=m->>'nodeId'
        JOIN inv.nodes d USING(tenant_id,node_id)
        JOIN inv.node_resource_snapshots s USING(tenant_id,node_id)
        WHERE c.node_id=added.node_id AND c.enabled AND c.version=1 AND c.certificate_sha256=added.certificate
          AND c.recovery_epoch=w.epoch AND d.recovery_epoch=w.epoch AND s.recovery_epoch=w.epoch
          AND c.certificate_not_after>clock_timestamp() AND d.status='online' AND s.channel_version=1
          AND abs(d.clock_skew_seconds)<=5 AND d.heartbeat_at>=evidence.authenticated_at
          AND d.heartbeat_at BETWEEN clock_timestamp()-interval '15 seconds' AND clock_timestamp()
          AND s.received_at BETWEEN clock_timestamp()-interval '15 seconds' AND clock_timestamp()
          AND m->>'operation'=added.grant_id::text AND m->>'closeEvidence'=evidence.floor_sha
          AND m->>'channelVersion'='1' AND m->>'certificate'=added.certificate)
   THEN RAISE EXCEPTION 'replacement requires fresh readiness and new restore evidence'; END IF;
   SELECT jsonb_agg(m) INTO original_members FROM jsonb_array_elements(proof.members) m
       WHERE m->>'nodeId'<>added.node_id;
   IF jsonb_array_length(original_members) IS DISTINCT FROM 4 THEN RAISE EXCEPTION 'replacement roster differs'; END IF;
 END IF;
 IF proof.used_by IS NOT NULL THEN
   IF jsonb_array_length(original_members)<>jsonb_array_length(w.receipt->'remaining')
      OR EXISTS (
        SELECT FROM jsonb_array_elements(original_members) m
        WHERE NOT EXISTS (SELECT FROM jsonb_array_elements(w.receipt->'remaining') member
                          WHERE member->>'nodeId'=m->>'nodeId')
           OR NOT EXISTS (SELECT FROM inv.node_channels c WHERE c.tenant_id=p_tenant
                          AND c.recovery_epoch=w.epoch AND c.enabled AND c.node_id=m->>'nodeId'
                          AND c.version=(m->>'channelVersion')::bigint
                          AND c.certificate_sha256=m->>'certificate' AND c.certificate_not_after>clock_timestamp()))
   THEN RAISE EXCEPTION 'previously verified survivor membership changed'; END IF;
   RETURN;
 END IF;
 SELECT count(*) INTO n FROM jsonb_array_elements(original_members) m
 JOIN jsonb_array_elements(w.receipt->'remaining') survivor ON survivor->>'nodeId'=m->>'nodeId'
 JOIN inv.node_channels c ON c.tenant_id=p_tenant AND c.node_id=m->>'nodeId'
 JOIN inv.nodes d USING(tenant_id,node_id)
 JOIN inv.node_resource_snapshots s USING(tenant_id,node_id)
 JOIN sv_transition.closed_node_steps cs ON cs.operation=(m->>'operation')::uuid AND cs.node_id=c.node_id
    AND cs.channel_version=c.version AND cs.certificate_sha256=c.certificate_sha256
 JOIN sv_transition.operations o ON o.operation=cs.operation AND o.scope=p_tenant::text||'/'||w.epoch::text
 WHERE c.recovery_epoch=w.epoch AND d.recovery_epoch=w.epoch AND s.recovery_epoch=w.epoch
 AND o.phase='complete' AND (c.version>(survivor->>'channelVersion')::bigint
      OR (added.grant_id IS NOT NULL AND c.version=(survivor->>'channelVersion')::bigint
          AND convert_from(added.approval,'UTF8')::jsonb->'disposition'->'finalized'->>c.node_id=cs.evidence_digest))
 AND c.enabled AND c.version=(m->>'channelVersion')::bigint AND c.certificate_sha256=m->>'certificate'
 AND c.certificate_not_after>clock_timestamp() AND cs.evidence_digest=m->>'closeEvidence'
 AND d.status='online' AND abs(d.clock_skew_seconds)<=5 AND s.channel_version=c.version
 AND d.heartbeat_at>w.confirmed_at AND s.received_at>w.confirmed_at
 AND d.heartbeat_at BETWEEN clock_timestamp()-interval '15 seconds' AND clock_timestamp()
 AND s.received_at BETWEEN clock_timestamp()-interval '15 seconds' AND clock_timestamp();
 IF n<>jsonb_array_length(original_members) OR n<3 THEN RAISE EXCEPTION 'survivor closure, fresh channel or heartbeat changed'; END IF;
 UPDATE sv_transition.withdrawal_releases SET used_by=approval_id WHERE digest=proof.digest;
END $$;
REVOKE ALL ON FUNCTION sv_transition.check_withdrawal_clear(uuid,bigint) FROM PUBLIC;

CREATE FUNCTION sv_transition.withdrawal_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE retired boolean;
BEGIN
 IF TG_TABLE_NAME='membership_withdrawals' THEN
    UPDATE inv.project_nodes SET enabled=false
       WHERE tenant_id=NEW.tenant AND node_id=NEW.removed_node AND enabled;
    RETURN NEW;
 END IF;
 IF TG_TABLE_NAME='tenant_controls' THEN
    IF OLD.kill_switch AND NOT NEW.kill_switch THEN
        PERFORM sv_transition.check_withdrawal_clear(NEW.tenant_id,OLD.version);
    END IF;
    RETURN NEW;
 END IF;
 IF TG_TABLE_NAME='resource_leases' THEN
    IF TG_OP='INSERT' AND EXISTS (
       SELECT FROM inv.resources r JOIN sv_transition.membership_withdrawals w
       ON (r.tenant_id,r.node_id)=(w.tenant,w.removed_node)
       WHERE r.tenant_id=NEW.tenant_id AND r.resource_id=NEW.resource_id
    ) THEN RAISE EXCEPTION 'withdrawn resource'; END IF;
    IF TG_OP='UPDATE' AND OLD.withdrawal_authorization IS NOT NULL AND NEW IS DISTINCT FROM OLD THEN
       RAISE EXCEPTION 'withdrawn lease is final';
    END IF;
    IF NEW.withdrawal_authorization IS NOT NULL AND NOT EXISTS (
      SELECT FROM sv_transition.membership_withdrawals w JOIN inv.resources r
        ON (r.tenant_id,r.node_id)=(w.tenant,w.removed_node)
      WHERE w.authorization_id=NEW.withdrawal_authorization AND r.resource_id=NEW.resource_id
        AND r.tenant_id=NEW.tenant_id AND w.work_snapshot->'leases' ? NEW.lease_id
    ) THEN RAISE EXCEPTION 'lease not in approved withdrawal'; END IF;
    RETURN NEW;
 END IF;
 SELECT EXISTS(SELECT FROM sv_transition.membership_withdrawals w
       WHERE w.tenant=NEW.tenant_id AND w.removed_node=NEW.node_id) INTO retired;
 IF NOT retired THEN RETURN NEW; END IF;
 IF TG_TABLE_NAME='execution_deliveries' THEN
    IF TG_OP='UPDATE' AND OLD.phase IN ('queued','uncertain') AND NEW.phase='withdrawn'
      AND EXISTS(SELECT FROM sv_transition.membership_withdrawals w WHERE w.authorization_id=NEW.withdrawal_authorization
       AND w.work_snapshot->'deliveries' ? NEW.command_id::text)
    THEN RETURN NEW; END IF;
 ELSIF TG_TABLE_NAME='node_channels' THEN
    IF TG_OP='UPDATE' AND NOT NEW.enabled AND NEW.version=OLD.version+1
      AND (to_jsonb(NEW)-'version'-'enabled')=(to_jsonb(OLD)-'version'-'enabled')
      AND EXISTS (SELECT FROM sv_transition.membership_withdrawals w WHERE w.tenant=NEW.tenant_id
          AND w.removed_node=NEW.node_id AND w.approval IS NOT NULL
          AND (convert_from(w.approval,'UTF8')::jsonb->>'channelVersion')::bigint=OLD.version)
    THEN RETURN NEW; END IF;
 ELSIF TG_TABLE_NAME='project_nodes' THEN
    IF NOT NEW.enabled THEN RETURN NEW; END IF;
 ELSIF TG_TABLE_NAME='resources' THEN
    IF TG_OP='UPDATE' AND NEW.offered=0 AND NEW.node_id=OLD.node_id THEN RETURN NEW; END IF;
 END IF;
 RAISE EXCEPTION 'permanently withdrawn device' USING ERRCODE='23514';
END $$;
REVOKE ALL ON FUNCTION sv_transition.withdrawal_guard() FROM PUBLIC;
CREATE TRIGGER withdrawal_unlink AFTER INSERT ON sv_transition.membership_withdrawals FOR EACH ROW EXECUTE FUNCTION sv_transition.withdrawal_guard();
CREATE TRIGGER withdrawal_fence BEFORE INSERT OR UPDATE ON inv.project_nodes FOR EACH ROW EXECUTE FUNCTION sv_transition.withdrawal_guard();
CREATE TRIGGER withdrawal_fence BEFORE INSERT OR UPDATE ON inv.nodes FOR EACH ROW EXECUTE FUNCTION sv_transition.withdrawal_guard();
CREATE TRIGGER withdrawal_fence BEFORE INSERT OR UPDATE ON inv.node_channels FOR EACH ROW EXECUTE FUNCTION sv_transition.withdrawal_guard();
CREATE TRIGGER withdrawal_fence BEFORE INSERT OR UPDATE ON inv.resources FOR EACH ROW EXECUTE FUNCTION sv_transition.withdrawal_guard();
CREATE TRIGGER withdrawal_fence BEFORE INSERT OR UPDATE ON inv.resource_leases FOR EACH ROW EXECUTE FUNCTION sv_transition.withdrawal_guard();
CREATE TRIGGER withdrawal_fence BEFORE INSERT OR UPDATE ON inv.execution_deliveries FOR EACH ROW EXECUTE FUNCTION sv_transition.withdrawal_guard();
CREATE TRIGGER withdrawal_clear BEFORE UPDATE OF kill_switch ON inv.tenant_controls FOR EACH ROW EXECUTE FUNCTION sv_transition.withdrawal_guard();


-- Persistent node identity, including a response already in flight when it failed.
CREATE FUNCTION sv_transition.withdrawn_command_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 IF EXISTS(SELECT FROM inv.tool_claims c JOIN sv_transition.membership_withdrawals w
    ON (w.tenant,w.removed_node)=(c.tenant_id,c.node_id)
    WHERE (c.tenant_id,c.command_id)=(NEW.tenant_id,NEW.command_id))
 THEN RAISE EXCEPTION 'late command for permanently withdrawn device' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION sv_transition.withdrawn_command_guard() FROM PUBLIC;
CREATE TRIGGER withdrawal_claim BEFORE INSERT ON inv.tool_claims FOR EACH ROW EXECUTE FUNCTION sv_transition.withdrawal_guard();
CREATE TRIGGER withdrawal_snapshot BEFORE INSERT OR UPDATE ON inv.node_resource_snapshots FOR EACH ROW EXECUTE FUNCTION sv_transition.withdrawal_guard();
CREATE TRIGGER withdrawal_stop BEFORE INSERT ON inv.node_stop_receipts FOR EACH ROW EXECUTE FUNCTION sv_transition.withdrawn_command_guard();
CREATE TRIGGER withdrawal_result BEFORE INSERT ON inv.result_commitments FOR EACH ROW EXECUTE FUNCTION sv_transition.withdrawn_command_guard();
CREATE TRIGGER withdrawal_completion BEFORE INSERT ON inv.result_completions FOR EACH ROW EXECUTE FUNCTION sv_transition.withdrawn_command_guard();
