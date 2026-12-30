-- Install once, after membership_withdrawals. The recovery operator owns no tables.
CREATE TABLE sv_transition.overlap_attempts (
    attempt_id uuid PRIMARY KEY,
    tenant uuid NOT NULL,
    epoch uuid NOT NULL,
    node_id text NOT NULL,
    original_commit text NOT NULL CHECK (original_commit ~ '^[0-9a-f]{64}$'),
    tip text CHECK (tip ~ '^[0-9a-f]{64}$'),
    grant_sha text NOT NULL CHECK (grant_sha ~ '^[0-9a-f]{64}$'),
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

CREATE FUNCTION sv_transition.overlap_attempt_fence() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    IF TG_TABLE_NAME='membership_withdrawals' THEN
        -- Serialize either ordering of a new command and a withdrawal.
        IF NOT pg_try_advisory_xact_lock(hashtextextended(NEW.tenant::text||'/'||NEW.epoch::text,0))
           OR EXISTS (SELECT FROM sv_transition.overlap_attempts
                      WHERE tenant=NEW.tenant AND epoch=NEW.epoch AND archive_sha IS NULL AND superseded_by IS NULL) THEN
            RAISE EXCEPTION 'unsettled final publication';
        END IF;
        RETURN NEW;
    END IF;
    IF TG_OP='INSERT' AND NEW.archive_sha IS NULL AND NEW.superseded_by IS NULL THEN
        IF NEW.predecessor IS NOT NULL AND NOT EXISTS(
            SELECT FROM sv_transition.overlap_attempts p WHERE p.attempt_id=NEW.predecessor AND p.superseded_by=NEW.attempt_id
            AND (p.tenant,p.epoch,p.node_id,p.original_commit)=(NEW.tenant,NEW.epoch,NEW.node_id,NEW.original_commit)
            AND p.tip IS NOT DISTINCT FROM NEW.tip) THEN RAISE EXCEPTION 'supersession parent differs'; END IF;
        RETURN NEW;
    END IF;
    IF TG_OP='UPDATE' AND OLD.archive_sha IS NULL AND OLD.superseded_by IS NULL AND NEW.superseded_by IS NOT NULL AND
       (to_jsonb(NEW)-'superseded_by')=(to_jsonb(OLD)-'superseded_by') THEN RETURN NEW; END IF;
    IF TG_OP='UPDATE' AND OLD.archive_sha IS NULL AND OLD.superseded_by IS NULL AND NEW.archive_sha IS NOT NULL AND
       (to_jsonb(NEW)-'archive_sha')=(to_jsonb(OLD)-'archive_sha') THEN RETURN NEW; END IF;
    RAISE EXCEPTION 'overlap recovery history is immutable';
END $$;
REVOKE ALL ON FUNCTION sv_transition.overlap_attempt_fence() FROM PUBLIC;
CREATE TRIGGER overlap_attempt_history BEFORE INSERT OR UPDATE OR DELETE ON sv_transition.overlap_attempts
FOR EACH ROW EXECUTE FUNCTION sv_transition.overlap_attempt_fence();
CREATE TRIGGER unresolved_overlap BEFORE INSERT ON sv_transition.membership_withdrawals
FOR EACH ROW EXECUTE FUNCTION sv_transition.overlap_attempt_fence();
