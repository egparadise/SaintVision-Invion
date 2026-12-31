-- The installer owns the transaction, role creation and grants.
CREATE FUNCTION sv_transition.renewal_departure_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE d jsonb; t timestamptz; prior record; pin text;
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
    NEW.closed_at:=t;
    RETURN NEW;
 END IF;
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
 NEW.applied_at:=t;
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
