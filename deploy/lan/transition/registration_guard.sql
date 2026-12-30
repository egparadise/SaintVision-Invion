-- Install as the restricted operations owner, after installing the fleet schema.
CREATE FUNCTION sv_transition.guard_registration() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
    active record;
    owner_id oid;
BEGIN
    -- Identity stays frozen while heartbeat and protective status changes remain available.
    IF TG_OP = 'UPDATE' AND NEW.heartbeat_at >= OLD.heartbeat_at
       AND (NEW.status = OLD.status OR NEW.status IN ('offline','draining','quarantined') OR (OLD.status='offline' AND NEW.status='online'
                                        AND NEW.heartbeat_at > OLD.heartbeat_at)) AND
       (to_jsonb(NEW) - ARRAY['status','heartbeat_at','probe_started_at','clock_skew_seconds']) =
       (to_jsonb(OLD) - ARRAY['status','heartbeat_at','probe_started_at','clock_skew_seconds']) THEN
        RETURN NEW;
    END IF;
    FOR active IN SELECT operation, scope FROM sv_transition.operations
        WHERE phase NOT IN ('complete','superseded')
          AND split_part(scope,'/',1) IN
              (CASE WHEN TG_OP <> 'INSERT' THEN OLD.tenant_id::text END,
               CASE WHEN TG_OP <> 'DELETE' THEN NEW.tenant_id::text END)
    LOOP
        SELECT nspowner INTO STRICT owner_id FROM pg_namespace WHERE nspname='sv_transition';
        IF TG_OP = 'INSERT' AND pg_has_role(session_user,owner_id,'MEMBER')
           AND current_setting('sv.transition_operation',true) = active.operation::text
           AND active.scope = NEW.tenant_id::text || '/' || NEW.recovery_epoch::text
           AND EXISTS (SELECT FROM sv_transition.reservations r
                       WHERE r.operation=active.operation AND r.node_id=NEW.node_id)
        THEN CONTINUE; END IF;
        RAISE EXCEPTION 'reserved registration scope is frozen during transition';
    END LOOP;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION sv_transition.guard_registration() FROM PUBLIC;
CREATE TRIGGER transition_guard_registration BEFORE INSERT OR UPDATE OR DELETE ON inv.nodes
FOR EACH ROW EXECUTE FUNCTION sv_transition.guard_registration();
CREATE FUNCTION sv_transition.guard_truncate() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
    IF EXISTS (SELECT FROM sv_transition.operations WHERE phase NOT IN ('complete','superseded')) THEN
        RAISE EXCEPTION 'reserved registration scope cannot be truncated';
    END IF;
    RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION sv_transition.guard_truncate() FROM PUBLIC;
CREATE TRIGGER transition_guard_truncate BEFORE TRUNCATE ON inv.nodes
FOR EACH STATEMENT EXECUTE FUNCTION sv_transition.guard_truncate();
