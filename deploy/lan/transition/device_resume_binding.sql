-- The channel pin and the signed close belong to one device. A change on another
-- device in the same batch never invalidates this device's votes.
ALTER TABLE inv.containment_approvals ADD COLUMN r3_device_close jsonb;

CREATE FUNCTION sv_transition.resume_device_lock(t uuid, n text) RETURNS void
LANGUAGE sql VOLATILE SET search_path=pg_catalog,pg_temp AS $$
    SELECT pg_advisory_xact_lock(hashtextextended('r3-device-close/' || t::text || '/' || n, 0))
$$;

CREATE FUNCTION sv_transition.lock_close_publication() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE t uuid;
BEGIN
    IF TG_TABLE_NAME='node_channels' THEN
        IF TG_OP <> 'INSERT' THEN PERFORM sv_transition.resume_device_lock(OLD.tenant_id,OLD.node_id); END IF;
        IF TG_OP <> 'DELETE' THEN PERFORM sv_transition.resume_device_lock(NEW.tenant_id,NEW.node_id); END IF;
    ELSE
        SELECT split_part(scope,'/',1)::uuid INTO STRICT t FROM sv_transition.operations WHERE operation=NEW.operation;
        PERFORM sv_transition.resume_device_lock(t,NEW.node_id);
    END IF;
    IF TG_OP='DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER bind_channel_close BEFORE INSERT OR UPDATE OR DELETE ON inv.node_channels
FOR EACH ROW EXECUTE FUNCTION sv_transition.lock_close_publication();
CREATE TRIGGER bind_signed_close BEFORE INSERT ON sv_transition.closed_node_steps
FOR EACH ROW EXECUTE FUNCTION sv_transition.lock_close_publication();
CREATE TRIGGER immutable_signed_close BEFORE UPDATE OR DELETE OR TRUNCATE ON sv_transition.closed_node_steps
FOR EACH STATEMENT EXECUTE FUNCTION sv_transition.keep_cancelled_attempt();

CREATE FUNCTION sv_transition.current_resume_close(t uuid,n text,e uuid) RETURNS jsonb
LANGUAGE plpgsql VOLATILE SECURITY INVOKER SET search_path=pg_catalog,pg_temp AS $$
DECLARE proof jsonb;
BEGIN
    PERFORM sv_transition.resume_device_lock(t,n);
    IF NOT EXISTS (SELECT FROM sv_transition.closed_node_steps s JOIN sv_transition.operations o USING(operation)
                   WHERE o.scope=t::text||'/'||e::text AND s.node_id=n) THEN RETURN NULL; END IF;
    IF NULLIF(pg_catalog.current_setting('inv.tenant_id',true),'')::uuid IS DISTINCT FROM t THEN
        RAISE EXCEPTION 'device resume requires the matching tenant context';
    END IF;
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'device resume requires current committed closure evidence';
    END IF;
    SELECT jsonb_build_object('evidence',s.evidence_digest,'version',c.version,
               'certificate',c.certificate_sha256,'expiresUTC',to_char(c.certificate_not_after AT TIME ZONE 'UTC',
               'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')) INTO STRICT proof
    FROM sv_transition.closed_node_steps s JOIN sv_transition.operations o USING(operation)
    JOIN inv.node_channels c ON c.node_id=s.node_id AND c.tenant_id=t AND c.recovery_epoch=e
        AND c.version=s.channel_version AND c.certificate_sha256=s.certificate_sha256
    WHERE s.node_id=n AND o.scope=t::text||'/'||e::text AND c.enabled AND c.certificate_not_after>clock_timestamp();
    RETURN proof;
END
$$;

CREATE FUNCTION sv_transition.bind_resume_request() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE current_close jsonb;
BEGIN
    IF TG_OP='DELETE' THEN
        IF OLD.r3_device_close IS NOT NULL THEN RAISE EXCEPTION 'device resume approval is immutable'; END IF;
        RETURN OLD;
    END IF;
    IF TG_OP='UPDATE' AND NEW.r3_device_close IS DISTINCT FROM OLD.r3_device_close THEN
        RAISE EXCEPTION 'device resume approval is immutable';
    END IF;
    IF TG_OP='UPDATE' AND OLD.r3_device_close IS NOT NULL AND
       (NEW.tenant_id,NEW.approval_id,NEW.operation,NEW.node_id,NEW.recovery_epoch,NEW.content_digest)
       IS DISTINCT FROM (OLD.tenant_id,OLD.approval_id,OLD.operation,OLD.node_id,OLD.recovery_epoch,OLD.content_digest) THEN
        RAISE EXCEPTION 'device resume approval scope is immutable';
    END IF;
    IF NEW.operation <> 'resume' THEN
        IF TG_OP='INSERT' THEN NEW.r3_device_close=NULL; END IF;
        RETURN NEW;
    END IF;
    IF TG_OP='INSERT' OR (NEW.status='consumed' AND OLD.status<>'consumed') THEN
        current_close=sv_transition.current_resume_close(NEW.tenant_id,NEW.node_id,NEW.recovery_epoch);
        IF TG_OP='INSERT' THEN
            NEW.r3_device_close=current_close;
            IF current_close IS NOT NULL THEN
                NEW.content_digest=encode(sha256(convert_to('r3-device-resume/v1/'||NEW.content_digest||'/'||
                                                current_close::text,'UTF8')),'hex');
            END IF;
        ELSIF current_close IS DISTINCT FROM OLD.r3_device_close THEN
            RAISE EXCEPTION 'device resume approval no longer matches closure';
        END IF;
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER bind_resume_request BEFORE INSERT OR UPDATE OR DELETE ON inv.containment_approvals
FOR EACH ROW EXECUTE FUNCTION sv_transition.bind_resume_request();

CREATE FUNCTION sv_transition.verify_resume_vote() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE approval inv.containment_approvals%ROWTYPE;
BEGIN
    SELECT * INTO STRICT approval FROM inv.containment_approvals
    WHERE tenant_id=NEW.tenant_id AND approval_id=NEW.approval_id;
    IF approval.operation='resume' AND sv_transition.current_resume_close(NEW.tenant_id,approval.node_id,
       approval.recovery_epoch) IS DISTINCT FROM approval.r3_device_close THEN
        RAISE EXCEPTION 'device changed; obtain a new resume request and two new votes';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER verify_r3_resume_vote BEFORE INSERT ON inv.containment_votes
FOR EACH ROW EXECUTE FUNCTION sv_transition.verify_resume_vote();
