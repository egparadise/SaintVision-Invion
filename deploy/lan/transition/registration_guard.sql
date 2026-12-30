-- Run only after the fleet schema exists. Only the owner of the transition
-- schema (or a role authorized to assume it) may consume a signed reservation.
CREATE FUNCTION sv_transition.guard_registration() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
    owner_id oid;
    reserved uuid;
    intended_scope text;
BEGIN
    SELECT r.operation,r.scope INTO reserved,intended_scope FROM sv_transition.reservations AS r
    WHERE split_part(r.scope,'/',1) = NEW.tenant_id::text
      AND r.node_id = NEW.node_id;
    IF FOUND THEN
        SELECT nspowner INTO STRICT owner_id FROM pg_namespace WHERE nspname='sv_transition';
        IF intended_scope IS DISTINCT FROM NEW.tenant_id::text || '/' || NEW.recovery_epoch::text OR
           NOT pg_has_role(session_user,owner_id,'MEMBER') OR
           current_setting('sv.transition_operation',true) IS DISTINCT FROM reserved::text THEN
            RAISE EXCEPTION 'reserved enrollment requires the matching transition';
        END IF;
    END IF;
    RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION sv_transition.guard_registration() FROM PUBLIC;
CREATE TRIGGER transition_guard_registration BEFORE INSERT ON inv.nodes
FOR EACH ROW EXECUTE FUNCTION sv_transition.guard_registration();
