-- The installer owns the transaction, role creation and grants.
CREATE FUNCTION sv_transition.renewal_departure_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE d jsonb; t timestamptz; prior record; pin text; signed jsonb; target text; origin text;
BEGIN
 IF current_setting('transaction_isolation') <> 'read committed'
    OR NEW.tenant IS DISTINCT FROM nullif(current_setting('inv.tenant_id',true),'')::uuid
    OR NOT pg_try_advisory_xact_lock(hashtextextended(NEW.tenant::text||'/'||NEW.epoch::text,0))
 THEN RAISE EXCEPTION 'current membership fence required'; END IF;
 IF TG_TABLE_NAME='membership_withdrawals' THEN
    d:=convert_from(NEW.approval,'UTF8')::jsonb;
    IF EXISTS(SELECT FROM inv.renewal_departures a
              LEFT JOIN inv.renewal_departure_closures z USING(tenant,epoch,authorization_id)
              WHERE a.tenant=NEW.tenant AND a.epoch=NEW.epoch AND z.archive_sha IS NULL)
    THEN RAISE EXCEPTION 'regular departure is not closed'; END IF;
    SELECT a.approval_sha,a.original_commit,a.revoked_version,z.archive_sha INTO prior
      FROM inv.renewal_departures a JOIN inv.renewal_departure_closures z USING(tenant,epoch,authorization_id)
      WHERE a.tenant=NEW.tenant AND a.epoch=NEW.epoch AND a.removed_node=NEW.removed_node;
    IF FOUND THEN
       IF d->'departure' IS DISTINCT FROM jsonb_build_object(
             'approvalSha256',prior.approval_sha,'archiveSha256',prior.archive_sha,
             'originalCommitSha256',prior.original_commit)
          OR d->'channelVersion' IS DISTINCT FROM to_jsonb(prior.revoked_version)
       THEN RAISE EXCEPTION 'different departure predecessor'; END IF;
    ELSIF d ? 'departure' OR d->>'purpose' IS DISTINCT FROM 'saintvision/device-permanent-failure/v3' THEN
       RAISE EXCEPTION 'departure predecessor missing';
    END IF;
    RETURN NEW;
 END IF;
 IF NOT EXISTS(SELECT FROM inv.control_epoch WHERE singleton AND epoch=NEW.epoch FOR SHARE NOWAIT)
 THEN RAISE EXCEPTION 'different recovery epoch'; END IF;
 t:=sv_transition.withdrawal_now();
 IF TG_TABLE_NAME='renewal_departure_closures' THEN
    d:=convert_from(NEW.archive,'UTF8')::jsonb;
    IF NOT EXISTS(SELECT FROM inv.renewal_departures a WHERE a.tenant=NEW.tenant AND a.epoch=NEW.epoch
       AND a.authorization_id=NEW.authorization_id AND a.applied_at<=t
       AND a.approval_sha=d->>'departureApprovalSHA256'
       AND a.batch_sha=encode(sha256(convert_to(d->>'batchManifest','UTF8')),'hex'))
    THEN RAISE EXCEPTION 'closure not bound to applied departure'; END IF;
    SELECT convert_from(a.approval,'UTF8')::jsonb,a.removed_node,a.original_commit
      INTO STRICT signed,target,origin FROM inv.renewal_departures a
      WHERE a.tenant=NEW.tenant AND a.epoch=NEW.epoch AND a.authorization_id=NEW.authorization_id;
    -- The recovery command can only reconcile while this batch is open.
    -- An earlier closed departure is terminal even without a host archive.
    IF EXISTS (SELECT FROM sv_transition.overlap_attempts a
               WHERE a.tenant=NEW.tenant AND a.epoch=NEW.epoch AND a.node_id<>target
                 AND a.archive_sha IS NULL AND a.superseded_by IS NULL
                 AND NOT EXISTS (SELECT FROM sv_transition.overlap_withdrawal_closures x
                                 WHERE x.attempt_id=a.attempt_id)
                 AND NOT EXISTS (
                    SELECT FROM inv.renewal_departures r
                    JOIN inv.renewal_departure_closures z USING(tenant,epoch,authorization_id)
                    WHERE (r.tenant,r.epoch,r.removed_node,r.original_commit)=
                          (a.tenant,a.epoch,a.node_id,a.original_commit)
                      AND (convert_from(r.approval,'UTF8')::jsonb->'attempts')
                          @> jsonb_build_array(jsonb_build_array(a.attempt_id,'overlap',a.grant_sha))))
    THEN RAISE EXCEPTION 'settle surviving recovery attempts before departure closure'; END IF;
    NEW.closed_at:=t;
 ELSE
    IF EXISTS(SELECT FROM sv_transition.membership_withdrawals WHERE tenant=NEW.tenant AND epoch=NEW.epoch
              AND (original_commit=NEW.original_commit OR removed_node=NEW.removed_node))
    THEN RAISE EXCEPTION 'permanent withdrawal already recorded'; END IF;
    SELECT a.generation,a.approval_sha,c.archive_sha INTO prior FROM inv.renewal_departures a
    LEFT JOIN inv.renewal_departure_closures c USING(tenant,epoch,authorization_id)
    WHERE a.tenant=NEW.tenant AND a.epoch=NEW.epoch ORDER BY a.generation DESC LIMIT 1;
    IF NEW.generation<>coalesce(prior.generation,0)+1 OR NEW.previous_sha IS DISTINCT FROM prior.approval_sha
       OR (prior.generation IS NOT NULL AND prior.archive_sha IS NULL)
    THEN RAISE EXCEPTION 'unfinished or divergent departure chain'; END IF;
    d:=convert_from(NEW.approval,'UTF8')::jsonb;
    IF (d->>'purpose' IN ('saintvision/renewal-revoked-switched/v1','saintvision/renewal-revoked-abort/v1','saintvision/renewal-revoked-install/v1')
       AND d->>'tenant'=NEW.tenant::text AND d->>'epoch'=NEW.epoch::text
       AND d->>'authorization'=NEW.authorization_id::text AND d->>'batchSHA256'=NEW.batch_sha
       AND d->>'originalCommitSHA256'=NEW.original_commit AND d->>'removedNodeId'=NEW.removed_node
       AND d->>'revokedVersion'=NEW.revoked_version::text AND d->>'generation'=NEW.generation::text
       AND (d->>'previousApprovalSHA256') IS NOT DISTINCT FROM NEW.previous_sha
       AND (d->>'issuedAt')::timestamptz<=t AND t<(d->>'expires')::timestamptz) IS NOT TRUE
    THEN RAISE EXCEPTION 'expired or mismatched departure approval'; END IF;
    pin:=CASE WHEN d->>'purpose'='saintvision/renewal-revoked-switched/v1'
              OR (d->>'purpose'='saintvision/renewal-revoked-install/v1'
                  AND (d->'installation'->'stagedNodeIds') ? NEW.removed_node)
              THEN d->>'nextCertificate' ELSE d->>'oldCertificate' END;
    IF NOT EXISTS(SELECT FROM inv.nodes n JOIN inv.node_channels c USING(tenant_id,node_id)
        WHERE n.tenant_id=NEW.tenant AND n.node_id=NEW.removed_node AND n.status='quarantined'
        AND n.recovery_epoch=NEW.epoch AND c.recovery_epoch=NEW.epoch AND NOT c.enabled
        AND c.version=NEW.revoked_version AND c.certificate_sha256=pin FOR SHARE OF n,c NOWAIT)
    THEN RAISE EXCEPTION 'revocation has changed'; END IF;
    signed:=d;
    target:=NEW.removed_node;
    origin:=NEW.original_commit;
    NEW.applied_at:=t;
 END IF;
 -- The membership lock also serializes attempt admission and settlement.
 -- A departure closes an expired pending head, never a successful archive.
 IF jsonb_typeof(signed->'attempts') IS DISTINCT FROM 'array'
    OR (SELECT coalesce(jsonb_agg(item ORDER BY item->>0),'[]'::jsonb)
        FROM jsonb_array_elements(signed->'attempts') item WHERE item->>1='overlap')
       IS DISTINCT FROM
       (SELECT coalesce(jsonb_agg(jsonb_build_array(a.attempt_id,'overlap',a.grant_sha)
                                  ORDER BY a.attempt_id),'[]'::jsonb)
          FROM sv_transition.overlap_attempts a
         WHERE a.tenant=NEW.tenant AND a.epoch=NEW.epoch AND a.node_id=target
           AND a.original_commit=origin AND a.archive_sha IS NULL AND a.superseded_by IS NULL
           AND NOT EXISTS (SELECT FROM sv_transition.overlap_withdrawal_closures x
                            WHERE x.attempt_id=a.attempt_id))
 THEN RAISE EXCEPTION 'recovery attempts differ from signed departure'; END IF;
 IF EXISTS (SELECT FROM sv_transition.overlap_attempts a
             WHERE a.tenant=NEW.tenant AND a.epoch=NEW.epoch AND a.node_id=target
               AND a.archive_sha IS NULL AND a.superseded_by IS NULL
               AND (a.original_commit<>origin OR
                   (TG_TABLE_NAME='renewal_departure_closures' AND a.expires_at>t))
               AND NOT EXISTS (SELECT FROM sv_transition.overlap_withdrawal_closures x
                                WHERE x.attempt_id=a.attempt_id))
 THEN RAISE EXCEPTION 'live or unrelated recovery attempt'; END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION sv_transition.renewal_departure_guard() FROM PUBLIC;
CREATE TRIGGER renewal_exclusion BEFORE INSERT ON sv_transition.membership_withdrawals
 FOR EACH ROW EXECUTE FUNCTION sv_transition.renewal_departure_guard();
CREATE TRIGGER renewal_admit BEFORE INSERT ON inv.renewal_departures
 FOR EACH ROW EXECUTE FUNCTION sv_transition.renewal_departure_guard();
CREATE TRIGGER renewal_close BEFORE INSERT ON inv.renewal_departure_closures
 FOR EACH ROW EXECUTE FUNCTION sv_transition.renewal_departure_guard();

CREATE FUNCTION sv_transition.renewal_departure_read(p_tenant uuid,p_epoch uuid,p_commit text)
RETURNS TABLE(approval bytea, signatures jsonb, applied_at timestamptz, previous_sha text,
              archive_sha text, closed_at timestamptz, status text, version bigint,
              enabled boolean, certificate_sha256 text, audit jsonb)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 IF p_tenant IS DISTINCT FROM nullif(current_setting('inv.tenant_id',true),'')::uuid
    OR current_setting('transaction_isolation')<>'read committed'
    OR NOT pg_try_advisory_xact_lock(hashtextextended(p_tenant::text||'/'||p_epoch::text,0))
 THEN RAISE EXCEPTION 'invalid departure scope'; END IF;
 RETURN QUERY SELECT a.approval,a.signatures,a.applied_at,a.previous_sha,z.archive_sha,z.closed_at,
    n.status::text,c.version::bigint,c.enabled,c.certificate_sha256::text,
    (SELECT jsonb_agg(jsonb_build_array(h.version,h.action,h.certificate_sha256,h.recorded_at) ORDER BY h.version)
       FROM inv.node_channel_audit h WHERE h.tenant_id=a.tenant AND h.node_id=a.removed_node)
    FROM inv.renewal_departures a LEFT JOIN inv.renewal_departure_closures z USING(tenant,epoch,authorization_id)
    JOIN inv.nodes n ON n.tenant_id=a.tenant AND n.node_id=a.removed_node AND n.recovery_epoch=a.epoch
    JOIN inv.node_channels c ON c.tenant_id=a.tenant AND c.node_id=a.removed_node AND c.recovery_epoch=a.epoch
    WHERE a.tenant=p_tenant AND a.epoch=p_epoch AND a.original_commit=p_commit;
END $$;
REVOKE ALL ON FUNCTION sv_transition.renewal_departure_read(uuid,uuid,text) FROM PUBLIC;

-- Extend the original fence in place so its trigger identities stay stable.
CREATE OR REPLACE FUNCTION sv_transition.overlap_attempt_fence() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE pending sv_transition.overlap_attempts%ROWTYPE; doc jsonb; stop jsonb;
BEGIN
    -- The SSH client can time out before the worker stops. Keep the durable
    -- tenant barrier across that gap, including direct writes and later epochs.
    IF TG_TABLE_NAME='tenant_controls' THEN
        IF TG_OP='UPDATE' AND NEW.kill_switch AND NEW.tenant_id=OLD.tenant_id THEN
            RETURN NEW;
        END IF;
        IF pg_catalog.current_setting('transaction_isolation') <> 'read committed'
           OR EXISTS (
              SELECT FROM sv_transition.overlap_attempts a
               WHERE a.tenant=OLD.tenant_id AND a.archive_sha IS NULL
                 AND NOT EXISTS (
                    SELECT FROM inv.renewal_departures r
                    JOIN inv.renewal_departure_closures z USING(tenant,epoch,authorization_id)
                    WHERE (r.tenant,r.epoch,r.removed_node,r.original_commit)=
                          (a.tenant,a.epoch,a.node_id,a.original_commit)
                      AND z.closed_at>=a.expires_at
                      AND (convert_from(r.approval,'UTF8')::jsonb->'attempts')
                          @> jsonb_build_array(jsonb_build_array(a.attempt_id,'overlap',a.grant_sha)))
                 AND NOT EXISTS (SELECT FROM sv_transition.overlap_withdrawal_closures c
                                  WHERE c.attempt_id=a.attempt_id AND c.grant_sha=a.grant_sha)
                 AND NOT EXISTS (SELECT FROM sv_transition.overlap_attempts s
                                  WHERE s.attempt_id=a.superseded_by AND s.predecessor=a.attempt_id
                                    AND (s.tenant,s.epoch,s.node_id,s.original_commit)=
                                        (a.tenant,a.epoch,a.node_id,a.original_commit))
           ) THEN RAISE EXCEPTION 'unsettled overlap or stale clear snapshot'; END IF;
        IF TG_OP='DELETE' THEN RETURN OLD; END IF;
        RETURN NEW;
    END IF;
    IF TG_TABLE_NAME='membership_withdrawals' THEN
        IF current_setting('transaction_isolation') <> 'read committed'
           OR NOT pg_try_advisory_xact_lock(hashtextextended(NEW.tenant::text||'/'||NEW.epoch::text,0)) THEN
            RAISE EXCEPTION 'membership writer busy' USING ERRCODE='55P03';
        END IF;
        doc := convert_from(NEW.approval,'UTF8')::jsonb;
        IF TG_WHEN='AFTER' THEN
            -- Deferred to commit. The BEFORE trigger locked and measured the
            -- disabled channel, so only this transaction could have advanced it.
            IF doc->>'purpose'='saintvision/device-permanent-failure/v3' AND NOT EXISTS (
                SELECT FROM sv_transition.overlap_withdrawal_closures c
                JOIN inv.node_channels ch ON ch.tenant_id=NEW.tenant AND ch.node_id=NEW.removed_node
                WHERE c.withdrawal_id=NEW.authorization_id AND c.withdrawal_xid=pg_current_xact_id()
                  AND NOT ch.enabled AND ch.recovery_epoch=NEW.epoch
                  AND ch.version=c.channel_after AND ch.certificate_sha256=c.channel_certificate
            ) THEN RAISE EXCEPTION 'interrupted withdrawal channel was not fenced in this transaction'; END IF;
            RETURN NEW;
        END IF;
        stop := doc->'overlapTermination';
        FOR pending IN SELECT a.* FROM sv_transition.overlap_attempts a
            WHERE a.tenant=NEW.tenant AND a.epoch=NEW.epoch AND a.archive_sha IS NULL AND a.superseded_by IS NULL
            AND NOT EXISTS (
                    SELECT FROM inv.renewal_departures r
                    JOIN inv.renewal_departure_closures z USING(tenant,epoch,authorization_id)
                    WHERE (r.tenant,r.epoch,r.removed_node,r.original_commit)=
                          (a.tenant,a.epoch,a.node_id,a.original_commit)
                      AND z.closed_at>=a.expires_at
                      AND (convert_from(r.approval,'UTF8')::jsonb->'attempts')
                          @> jsonb_build_array(jsonb_build_array(a.attempt_id,'overlap',a.grant_sha)))
            AND NOT EXISTS (SELECT FROM sv_transition.overlap_withdrawal_closures c WHERE c.attempt_id=a.attempt_id)
            FOR UPDATE OF a NOWAIT LOOP
            IF (doc->>'purpose') IS DISTINCT FROM 'saintvision/device-permanent-failure/v3'
               OR pending.node_id <> NEW.removed_node OR pending.original_commit <> NEW.original_commit
               OR pending.attempt_id::text IS DISTINCT FROM (stop->>'attemptId')
               OR pending.grant_sha IS DISTINCT FROM (stop->>'grantSha256')
               OR coalesce(stop->>'stoppedInterval','') NOT IN ('after-policy-replacement-without-floor','after-container-stop-without-floor')
               OR pending.expires_at > sv_transition.overlap_now()
               OR NOT EXISTS (SELECT FROM inv.tenant_controls t JOIN inv.nodes n USING(tenant_id)
                   JOIN inv.node_channels ch USING(tenant_id,node_id) WHERE t.tenant_id=NEW.tenant AND t.kill_switch
                   AND n.node_id=NEW.removed_node AND n.status='quarantined' AND NOT ch.enabled AND ch.recovery_epoch=NEW.epoch)
            THEN RAISE EXCEPTION 'unsettled final publication'; END IF;
            INSERT INTO sv_transition.overlap_withdrawal_closures
                (attempt_id,withdrawal_id,grant_sha,channel_before,channel_after,channel_certificate)
            SELECT pending.attempt_id,NEW.authorization_id,pending.grant_sha,ch.version,ch.version+1,ch.certificate_sha256
              FROM inv.node_channels ch WHERE ch.tenant_id=NEW.tenant AND ch.node_id=NEW.removed_node
               AND NOT ch.enabled AND ch.recovery_epoch=NEW.epoch AND ch.version=(doc->>'channelVersion')::bigint
               AND ch.certificate_sha256=doc->>'certificate' FOR UPDATE;
            IF NOT FOUND THEN RAISE EXCEPTION 'interrupted withdrawal channel differs'; END IF;
        END LOOP;
        IF doc->>'purpose'='saintvision/device-permanent-failure/v3' AND NOT EXISTS (
            SELECT FROM sv_transition.overlap_withdrawal_closures WHERE withdrawal_id=NEW.authorization_id) THEN
            RAISE EXCEPTION 'missing interrupted attempt';
        END IF;
        RETURN NEW;
    END IF;
    IF current_setting('transaction_isolation') <> 'read committed'
       OR NOT pg_try_advisory_xact_lock(hashtextextended(NEW.tenant::text||'/'||NEW.epoch::text,0)) THEN
        RAISE EXCEPTION 'current membership lock required';
    END IF;
    IF NEW.tenant IS DISTINCT FROM nullif(current_setting('inv.tenant_id',true),'')::uuid
       OR EXISTS (SELECT FROM inv.renewal_departures r
                  WHERE r.tenant=NEW.tenant AND r.removed_node=NEW.node_id)
    THEN RAISE EXCEPTION 'inactive recovery target'; END IF;
    IF EXISTS (SELECT FROM sv_transition.membership_withdrawals WHERE tenant=NEW.tenant AND removed_node=NEW.node_id) THEN
        RAISE EXCEPTION 'target has departed';
    END IF;
    IF TG_OP='INSERT' AND NEW.archive_sha IS NULL AND NEW.superseded_by IS NULL THEN
        -- Serialize admission against the same tuple that a clear must update.
        PERFORM 1 FROM inv.tenant_controls WHERE tenant_id=NEW.tenant AND kill_switch FOR SHARE NOWAIT;
        IF NOT FOUND THEN RAISE EXCEPTION 'closed tenant gate required'; END IF;
        IF NOT (NEW.issued_at <= sv_transition.overlap_now() AND sv_transition.overlap_now() < NEW.expires_at)
           OR NEW.issued_at IS DISTINCT FROM (convert_from(NEW.grant_bytes,'UTF8')::jsonb->>'issuedAt')::timestamptz
           OR NEW.expires_at IS DISTINCT FROM (convert_from(NEW.grant_bytes,'UTF8')::jsonb->>'expiresAt')::timestamptz
        THEN RAISE EXCEPTION 'attempt time binding differs'; END IF;
        IF NEW.predecessor IS NOT NULL AND NOT EXISTS(
            SELECT FROM sv_transition.overlap_attempts p WHERE p.attempt_id=NEW.predecessor AND p.superseded_by=NEW.attempt_id
            AND (p.tenant,p.epoch,p.node_id,p.original_commit)=(NEW.tenant,NEW.epoch,NEW.node_id,NEW.original_commit)
            AND p.expires_at <= sv_transition.overlap_now() AND p.predecessor IS NULL AND (
                p.tip IS NOT DISTINCT FROM NEW.tip OR EXISTS (
                    SELECT FROM inv.renewal_departures r
                    WHERE r.tenant=p.tenant AND r.epoch=p.epoch AND r.original_commit=p.original_commit
                      AND r.approval_sha=NEW.tip AND r.removed_node<>p.node_id
                      AND NOT EXISTS (SELECT FROM inv.renewal_departure_closures z
                                      WHERE z.authorization_id=r.authorization_id)
                      AND p.tip IS NOT DISTINCT FROM (
                          SELECT w.receipt->>'receiptSha256' FROM sv_transition.membership_withdrawals w
                          WHERE w.tenant=p.tenant AND w.epoch=p.epoch ORDER BY w.generation DESC LIMIT 1)
                      AND EXISTS (SELECT FROM jsonb_array_elements(convert_from(r.approval,'UTF8')::jsonb->'remaining') n
                                  WHERE n->>'nodeId'=p.node_id)
                ))) THEN RAISE EXCEPTION 'supersession parent differs'; END IF;
        RETURN NEW;
    END IF;
    IF TG_OP='UPDATE' AND OLD.predecessor IS NULL AND OLD.archive_sha IS NULL AND OLD.superseded_by IS NULL AND NEW.superseded_by IS NOT NULL AND
       (to_jsonb(NEW)-'superseded_by')=(to_jsonb(OLD)-'superseded_by') THEN RETURN NEW; END IF;
    IF TG_OP='UPDATE' AND OLD.archive_sha IS NULL AND OLD.superseded_by IS NULL AND NEW.archive_sha IS NOT NULL AND
       (to_jsonb(NEW)-'archive_sha')=(to_jsonb(OLD)-'archive_sha') THEN RETURN NEW; END IF;
    RAISE EXCEPTION 'overlap recovery history is immutable';
END $$;
