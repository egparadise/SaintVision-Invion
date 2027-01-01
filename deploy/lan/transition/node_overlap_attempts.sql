-- Install once, after membership_withdrawals. The recovery operator owns no tables.
CREATE TABLE sv_transition.overlap_attempts (
    attempt_id uuid PRIMARY KEY,
    tenant uuid NOT NULL,
    epoch uuid NOT NULL,
    node_id text NOT NULL,
    original_commit text NOT NULL CHECK (original_commit ~ '^[0-9a-f]{64}$'),
    tip text CHECK (tip ~ '^[0-9a-f]{64}$'),
    grant_sha text NOT NULL CHECK (grant_sha ~ '^[0-9a-f]{64}$'),
    issued_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL,
    CHECK (expires_at > issued_at AND expires_at <= issued_at + interval '5 minutes'),
    grant_bytes bytea NOT NULL,
    signatures bytea NOT NULL,
    archive_sha text CHECK (archive_sha ~ '^[0-9a-f]{64}$'),
    predecessor uuid UNIQUE REFERENCES sv_transition.overlap_attempts(attempt_id),
    superseded_by uuid UNIQUE REFERENCES sv_transition.overlap_attempts(attempt_id) DEFERRABLE INITIALLY DEFERRED,
    CHECK (num_nonnulls(archive_sha,superseded_by)<=1)
);
CREATE UNIQUE INDEX overlap_one_head ON sv_transition.overlap_attempts(tenant,epoch,node_id,original_commit)
WHERE superseded_by IS NULL;
REVOKE ALL ON sv_transition.overlap_attempts FROM PUBLIC;

-- Only the withdrawal trigger writes terminal links. The receipt FK also prevents
-- any closure from committing alone. Original grant bytes and earlier attempts stay immutable.
CREATE TABLE sv_transition.overlap_withdrawal_closures (
    attempt_id uuid PRIMARY KEY REFERENCES sv_transition.overlap_attempts,
    withdrawal_id uuid UNIQUE NOT NULL REFERENCES sv_transition.membership_withdrawals DEFERRABLE INITIALLY DEFERRED,
    grant_sha text NOT NULL,
    withdrawal_xid xid8 NOT NULL DEFAULT pg_current_xact_id(),
    channel_before bigint NOT NULL,
    channel_after bigint NOT NULL CHECK(channel_after=channel_before+1),
    channel_certificate text NOT NULL
);
REVOKE ALL ON sv_transition.overlap_withdrawal_closures FROM PUBLIC;

CREATE TRIGGER immutable_withdrawal_audit BEFORE UPDATE OR DELETE OR TRUNCATE
ON sv_transition.overlap_withdrawal_closures FOR EACH STATEMENT
EXECUTE FUNCTION sv_transition.immutable_preservation_audit();

-- A refused transaction must not roll back the fact that expiry was observed.
CREATE SEQUENCE sv_transition.overlap_clock_us CACHE 1;
REVOKE ALL ON sv_transition.overlap_clock_us FROM PUBLIC;
CREATE FUNCTION sv_transition.overlap_now() RETURNS timestamptz
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE instant timestamptz; micros bigint; prev bigint;
BEGIN
    IF NOT pg_try_advisory_lock(78234461781623059::bigint) THEN
        RAISE EXCEPTION 'concurrent recovery clock check' USING ERRCODE='55P03';
    END IF;
    BEGIN
        instant := clock_timestamp();
        micros := (extract(epoch from instant)*1000000)::bigint;
        SELECT last_value INTO STRICT prev FROM sv_transition.overlap_clock_us;
        IF micros < prev THEN RAISE EXCEPTION 'recovery clock regressed'; END IF;
        PERFORM setval('sv_transition.overlap_clock_us'::regclass, micros);
    EXCEPTION WHEN OTHERS OR query_canceled THEN
        PERFORM pg_advisory_unlock(78234461781623059::bigint);
        RAISE;
    END;
    PERFORM pg_advisory_unlock(78234461781623059::bigint);
    RETURN instant;
END $$;
REVOKE ALL ON FUNCTION sv_transition.overlap_now() FROM PUBLIC;

CREATE FUNCTION sv_transition.overlap_attempt_fence() RETURNS trigger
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
            AND p.expires_at <= sv_transition.overlap_now() AND p.predecessor IS NULL AND p.tip IS NOT DISTINCT FROM NEW.tip) THEN RAISE EXCEPTION 'supersession parent differs'; END IF;
        RETURN NEW;
    END IF;
    IF TG_OP='UPDATE' AND OLD.predecessor IS NULL AND OLD.archive_sha IS NULL AND OLD.superseded_by IS NULL AND NEW.superseded_by IS NOT NULL AND
       (to_jsonb(NEW)-'superseded_by')=(to_jsonb(OLD)-'superseded_by') THEN RETURN NEW; END IF;
    IF TG_OP='UPDATE' AND OLD.archive_sha IS NULL AND OLD.superseded_by IS NULL AND NEW.archive_sha IS NOT NULL AND
       (to_jsonb(NEW)-'archive_sha')=(to_jsonb(OLD)-'archive_sha') THEN RETURN NEW; END IF;
    RAISE EXCEPTION 'overlap recovery history is immutable';
END $$;
REVOKE ALL ON FUNCTION sv_transition.overlap_attempt_fence() FROM PUBLIC;
CREATE TRIGGER overlap_attempt_history BEFORE INSERT OR UPDATE OR DELETE ON sv_transition.overlap_attempts
FOR EACH ROW EXECUTE FUNCTION sv_transition.overlap_attempt_fence();
CREATE TRIGGER overlap_clear_fence BEFORE UPDATE OR DELETE ON inv.tenant_controls
FOR EACH ROW EXECUTE FUNCTION sv_transition.overlap_attempt_fence();
CREATE TRIGGER unresolved_overlap BEFORE INSERT ON sv_transition.membership_withdrawals
FOR EACH ROW EXECUTE FUNCTION sv_transition.overlap_attempt_fence();

CREATE CONSTRAINT TRIGGER interrupted_channel_fenced AFTER INSERT ON sv_transition.membership_withdrawals
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION sv_transition.overlap_attempt_fence();

-- Hold the original epoch, tenant and channel tuple stable for the CP decision.
-- A recovery login gets this locking operation without UPDATE on live channels.
CREATE FUNCTION sv_transition.overlap_lock_fleet(p_tenant uuid, p_epoch uuid) RETURNS TABLE(node_id text, version bigint, certificate_sha256 text, certificate_not_after timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed'
       OR p_tenant IS DISTINCT FROM nullif(current_setting('inv.tenant_id', true),'')::uuid
       THEN RAISE EXCEPTION 'invalid recovery scope'; END IF;
    IF NOT pg_try_advisory_xact_lock(hashtextextended(p_tenant::text||'/'||p_epoch::text,0)) THEN
        RAISE EXCEPTION 'membership writer busy' USING ERRCODE='55P03';
    END IF;
    PERFORM 1 FROM inv.control_epoch WHERE singleton AND epoch=p_epoch FOR SHARE NOWAIT;
    IF NOT FOUND THEN RAISE EXCEPTION 'different control epoch'; END IF;
    PERFORM 1 FROM inv.tenant_controls WHERE tenant_id=p_tenant FOR SHARE NOWAIT;
    IF NOT FOUND THEN RAISE EXCEPTION 'missing tenant controls'; END IF;
    RETURN QUERY SELECT c.node_id::text,c.version::bigint,c.certificate_sha256::text,c.certificate_not_after
        FROM inv.node_channels c WHERE c.tenant_id=p_tenant AND c.recovery_epoch=p_epoch AND c.enabled
        ORDER BY c.node_id FOR SHARE OF c NOWAIT;
    -- The same tenant/epoch advisory lock serializes withdrawal INSERTs.
    -- The immutable receipt ledger needs no row lock or UPDATE grant.
END $$;
REVOKE ALL ON FUNCTION sv_transition.overlap_lock_fleet(uuid,uuid) FROM PUBLIC;


-- Only for a live publication. Read-only settlement must not reacquire stop authority.
CREATE FUNCTION sv_transition.overlap_require_idle(p_tenant pg_catalog.uuid, p_epoch pg_catalog.uuid, p_node pg_catalog.text)
RETURNS TABLE(gate_version pg_catalog.int8, approval_id pg_catalog.uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $idle$
BEGIN
    IF pg_catalog.current_setting('transaction_isolation') <> 'read committed'
       OR p_tenant IS NULL OR p_epoch IS NULL OR p_node IS NULL
       OR p_tenant IS DISTINCT FROM nullif(pg_catalog.current_setting('inv.tenant_id',true),'')::pg_catalog.uuid
       OR NOT pg_catalog.pg_try_advisory_xact_lock(pg_catalog.hashtextextended(p_tenant::pg_catalog.text||'/'||p_epoch::pg_catalog.text,0))
    THEN RAISE EXCEPTION 'invalid or busy overlap idle scope'; END IF;
    PERFORM 1 FROM inv.control_epoch AS e WHERE e.singleton AND e.epoch=p_epoch FOR SHARE NOWAIT;
    IF NOT FOUND THEN RAISE EXCEPTION 'missing current recovery epoch'; END IF;
    SELECT k.gate_version,k.approval_id INTO STRICT gate_version,approval_id
        FROM sv_transition.approved_kill(p_tenant,p_epoch) AS k
        JOIN inv.lock_approval_mode(p_tenant) AS mode ON mode.mode='independent-two'
            AND k.gate_mode=mode.mode AND k.gate_mode_version=mode.version;
    PERFORM 1 FROM inv.nodes AS n WHERE n.tenant_id=p_tenant AND n.node_id=p_node
        AND n.recovery_epoch=p_epoch AND n.status<>'quarantined' FOR UPDATE NOWAIT;
    IF NOT FOUND THEN RAISE EXCEPTION 'unavailable overlap device'; END IF;
    IF EXISTS (SELECT FROM inv.resource_leases AS l JOIN inv.resources AS r
               ON r.tenant_id=l.tenant_id AND r.resource_id=l.resource_id
               WHERE l.tenant_id=p_tenant AND r.node_id=p_node AND l.released_at IS NULL)
       OR EXISTS (SELECT FROM inv.execution_deliveries AS d WHERE d.tenant_id=p_tenant
                  AND d.node_id=p_node AND d.phase IN ('queued','uncertain'))
       OR EXISTS (SELECT FROM inv.runs AS r JOIN inv.tool_claims AS c
                  ON c.tenant_id=r.tenant_id AND c.run_id=r.run_id
                  WHERE r.tenant_id=p_tenant AND c.node_id=p_node AND r.state NOT IN ('failed','cancelled','succeeded'))
       OR EXISTS (SELECT FROM inv.execution_sessions AS s WHERE s.tenant_id=p_tenant
                  AND s.node_id=p_node AND s.node_state IS DISTINCT FROM 'stopped')
    THEN RAISE EXCEPTION 'overlap device still holds work'; END IF;
    RETURN NEXT;
END $idle$;
REVOKE ALL ON FUNCTION sv_transition.overlap_require_idle(pg_catalog.uuid,pg_catalog.uuid,pg_catalog.text) FROM PUBLIC;
