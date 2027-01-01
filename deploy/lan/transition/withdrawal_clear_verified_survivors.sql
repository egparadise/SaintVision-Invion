-- Add after device_withdrawal.sql, as the DBA, in the caller's transaction.
-- Replaces one function body. Its owner, privileges and callers stay as installed.
-- Survivors no longer need another renewal before assignment can reopen. Each one
-- still needs its completed close, a live channel and contact after the withdrawal,
-- and the release must name every survivor in the signed receipt. A replacement device
-- which has since renewed is held to the same rule as the survivors.
-- Only the known previous body or this same body is replaced, never an unknown or newer one.
DO $$ DECLARE body text; BEGIN
 SELECT encode(sha256(convert_to(prosrc,'UTF8')),'hex') INTO body FROM pg_catalog.pg_proc
 WHERE oid=to_regprocedure('sv_transition.check_withdrawal_clear(uuid,bigint)');
 IF body IS NULL THEN RAISE EXCEPTION 'install device_withdrawal.sql first'; END IF;
 IF body NOT IN ('99cdddce4a27c1aec26ae8d04f53f60979026111ada49e400d6ca7e09acf0d0a',
                 'e841dcd25ce235b8b76be0a0a40e1eadd6f6dc28d87e6da67648e6df7f63bad5')
 THEN RAISE EXCEPTION 'installed withdrawal check is not a known revision'; END IF;
END $$;
CREATE OR REPLACE FUNCTION sv_transition.check_withdrawal_clear(p_tenant uuid,p_previous bigint)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE w sv_transition.membership_withdrawals; proof sv_transition.withdrawal_releases;
        approval_id uuid; n integer;
        added sv_transition.replacement_enrollments;
        evidence sv_transition.replacement_readiness;
        original_members jsonb; expected jsonb;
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
 expected := w.receipt->'remaining';
 SELECT * INTO added FROM sv_transition.replacement_enrollments WHERE withdrawal_id=w.authorization_id;
 IF FOUND THEN
   SELECT * INTO evidence FROM sv_transition.replacement_readiness WHERE grant_id=added.grant_id;
   IF NOT FOUND OR jsonb_array_length(proof.members)<>5 OR evidence.authenticated_at<=added.registered_at
   THEN RAISE EXCEPTION 'replacement requires fresh readiness and new restore evidence'; END IF;
   IF EXISTS(SELECT FROM inv.node_channels c WHERE c.tenant_id=p_tenant AND c.node_id=added.node_id AND c.version>1) THEN
     -- Its registration certificate is gone. Only its completed close can prove the live channel now.
     expected := expected || jsonb_build_object('nodeId',added.node_id,'channelVersion',1);
   ELSE
   IF NOT EXISTS (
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
 END IF;
 IF proof.used_by IS NOT NULL THEN
   IF jsonb_array_length(original_members)<>jsonb_array_length(expected)
      OR EXISTS (
        SELECT FROM jsonb_array_elements(original_members) m
        WHERE NOT EXISTS (SELECT FROM jsonb_array_elements(expected) member
                          WHERE member->>'nodeId'=m->>'nodeId')
           OR NOT EXISTS (SELECT FROM inv.node_channels c WHERE c.tenant_id=p_tenant
                          AND c.recovery_epoch=w.epoch AND c.enabled AND c.node_id=m->>'nodeId'
                          AND c.version=(m->>'channelVersion')::bigint
                          AND c.certificate_sha256=m->>'certificate' AND c.certificate_not_after>clock_timestamp()))
   THEN RAISE EXCEPTION 'previously verified survivor membership changed'; END IF;
   RETURN;
 END IF;
 SELECT count(DISTINCT c.node_id) INTO n FROM jsonb_array_elements(original_members) m
 JOIN jsonb_array_elements(expected) survivor ON survivor->>'nodeId'=m->>'nodeId'
 JOIN inv.node_channels c ON c.tenant_id=p_tenant AND c.node_id=m->>'nodeId'
 JOIN inv.nodes d USING(tenant_id,node_id)
 JOIN inv.node_resource_snapshots s USING(tenant_id,node_id)
 JOIN sv_transition.closed_node_steps cs ON cs.operation=(m->>'operation')::uuid AND cs.node_id=c.node_id
    AND cs.channel_version=c.version AND cs.certificate_sha256=c.certificate_sha256
 JOIN sv_transition.operations o ON o.operation=cs.operation AND o.scope=p_tenant::text||'/'||w.epoch::text
 WHERE c.recovery_epoch=w.epoch AND d.recovery_epoch=w.epoch AND s.recovery_epoch=w.epoch
 -- An unchanged version is accepted only through the same completed close of
 -- the live channel. After a replacement it must also be the signed close.
 AND o.phase='complete' AND (c.version>(survivor->>'channelVersion')::bigint
      OR (c.version=(survivor->>'channelVersion')::bigint AND (added.grant_id IS NULL
          OR convert_from(added.approval,'UTF8')::jsonb->'disposition'->'finalized'->>c.node_id=cs.evidence_digest)))
 AND c.enabled AND c.version=(m->>'channelVersion')::bigint AND c.certificate_sha256=m->>'certificate'
 AND c.certificate_not_after>clock_timestamp() AND cs.evidence_digest=m->>'closeEvidence'
 AND d.status='online' AND abs(d.clock_skew_seconds)<=5 AND s.channel_version=c.version
 AND d.heartbeat_at>w.confirmed_at AND s.received_at>w.confirmed_at
 AND d.heartbeat_at BETWEEN clock_timestamp()-interval '15 seconds' AND clock_timestamp()
 AND s.received_at BETWEEN clock_timestamp()-interval '15 seconds' AND clock_timestamp();
 IF n<>jsonb_array_length(original_members) OR n<>jsonb_array_length(expected) OR n<3 THEN RAISE EXCEPTION 'survivor closure, fresh channel or heartbeat changed'; END IF;
 UPDATE sv_transition.withdrawal_releases SET used_by=approval_id WHERE digest=proof.digest;
END $$;
REVOKE ALL ON FUNCTION sv_transition.check_withdrawal_clear(uuid,bigint) FROM PUBLIC;
