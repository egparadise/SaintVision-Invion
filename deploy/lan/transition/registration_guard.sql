-- Install as the restricted operations owner, after installing the fleet schema.
CREATE FUNCTION sv_transition.guard_registration() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog,pg_temp AS $$
DECLARE
    active record;
    owner_id oid;
    founding boolean;
BEGIN
    IF TG_OP IN ('INSERT','UPDATE') AND EXISTS (
        SELECT FROM sv_transition.membership_cancellations c
        JOIN sv_transition.membership_additions a USING(grant_id)
        WHERE a.tenant=NEW.tenant_id AND a.added_node=NEW.node_id
    ) THEN RAISE EXCEPTION 'cancelled registration identity'; END IF;
    -- Identity stays frozen while heartbeat and protective status changes remain available.
    IF TG_OP = 'UPDATE' AND NEW.heartbeat_at >= OLD.heartbeat_at
       AND (NEW.status = OLD.status OR NEW.status IN ('offline','draining','quarantined') OR (OLD.status='offline' AND NEW.status='online'
                                        AND NEW.heartbeat_at > OLD.heartbeat_at)) AND
       (to_jsonb(NEW) - ARRAY['status','heartbeat_at','probe_started_at','clock_skew_seconds',
                              'observed_version','observed_certificate']) =
       (to_jsonb(OLD) - ARRAY['status','heartbeat_at','probe_started_at','clock_skew_seconds',
                              'observed_version','observed_certificate']) THEN
        -- Before 0087 both keys are absent. A changed binding requires the
        -- challenge consumed by this transaction and the current channel.
        IF (to_jsonb(NEW)->'observed_version',to_jsonb(NEW)->'observed_certificate')
           IS NOT DISTINCT FROM
           (to_jsonb(OLD)->'observed_version',to_jsonb(OLD)->'observed_certificate') THEN
            RETURN NEW;
        END IF;
        IF NEW.heartbeat_at > OLD.heartbeat_at
           AND (OLD.probe_started_at IS NULL OR NEW.probe_started_at > OLD.probe_started_at)
           AND NEW.heartbeat_at - NEW.probe_started_at BETWEEN interval '0' AND interval '10 seconds'
           AND abs(NEW.clock_skew_seconds) <= 5
           AND EXISTS (
               SELECT FROM inv.node_probes p JOIN inv.node_channels c USING(tenant_id,node_id)
               WHERE p.tenant_id=NEW.tenant_id AND p.node_id=NEW.node_id
                 AND p.issued_at=NEW.probe_started_at AND p.consumed_at=NEW.heartbeat_at
                 AND p.xmin=pg_current_xact_id()::xid
                 AND c.recovery_epoch=NEW.recovery_epoch AND c.enabled
                 AND c.certificate_not_after > clock_timestamp()
                 AND to_jsonb(c.version)=to_jsonb(NEW)->'observed_version'
                 AND to_jsonb(c.certificate_sha256)=to_jsonb(NEW)->'observed_certificate'
           ) THEN
            RETURN NEW;
        END IF;
    END IF;
    FOR active IN SELECT operation, scope FROM sv_transition.operations
        WHERE phase NOT IN ('complete','superseded')
          AND split_part(scope,'/',1) IN
              (CASE WHEN TG_OP <> 'INSERT' THEN OLD.tenant_id::text END,
               CASE WHEN TG_OP <> 'DELETE' THEN NEW.tenant_id::text END)
    LOOP
        IF TG_OP = 'UPDATE' AND OLD.status IN ('draining','quarantined') AND NEW.status='online'
           AND (to_jsonb(NEW)-'status') = (to_jsonb(OLD)-'status')
           AND active.scope = OLD.tenant_id::text || '/' || OLD.recovery_epoch::text
           AND EXISTS (
               WITH RECURSIVE lineage AS (
                   SELECT o.operation,o.predecessor FROM sv_transition.operations o
                   WHERE o.operation=active.operation
                   UNION ALL
                   SELECT o.operation,o.predecessor FROM sv_transition.operations o
                   JOIN lineage l ON l.predecessor=o.operation WHERE o.scope=active.scope
               )
               SELECT FROM lineage JOIN sv_transition.closed_node_steps USING(operation)
               WHERE node_id=OLD.node_id
           )
        THEN
            -- The ordinary containment path consumes both votes and the scoped request
            -- in this very transaction, before updating inv.nodes. Never reuse a prior vote.
            IF EXISTS (
                SELECT FROM inv.containment_requests r
                JOIN inv.containment_approvals a ON a.tenant_id=r.tenant_id AND a.consumed_request_id=r.request_id
                JOIN inv.node_controls c ON c.tenant_id=r.tenant_id AND c.node_id=r.node_id
                WHERE r.tenant_id=OLD.tenant_id AND r.node_id=OLD.node_id AND r.operation='resume'
                  AND a.operation=r.operation AND a.node_id=r.node_id AND a.requester_id=r.subject_id
                  AND a.reason_code=r.reason_code AND a.expected_version=c.version
                  AND a.recovery_epoch=OLD.recovery_epoch AND a.status='consumed' AND r.response IS NULL
                  AND a.xmin=pg_current_xact_id()::xid AND r.xmin=pg_current_xact_id()::xid
                  AND ((a.approval_mode='single-operator' AND EXISTS (
                       SELECT FROM inv.single_use_proof(a.tenant_id,'containment',a.approval_id::text) p
                       WHERE p.decision='approve' AND p.used_now AND p.use_ref=r.request_id::text
                         AND p.digest=a.content_digest AND p.approval_mode_version=a.approval_mode_version
                  )) OR (a.approval_mode='independent-two' AND (SELECT count(DISTINCT v.person_id) FROM inv.containment_votes v
                       WHERE v.tenant_id=a.tenant_id AND v.approval_id=a.approval_id
                         AND v.decision='approve' AND v.person_id <> a.requester_person_id)=2))
            ) THEN CONTINUE; END IF;
        END IF;
        SELECT role.oid INTO STRICT owner_id FROM sv_transition.installation_authority i
        JOIN pg_catalog.pg_roles role ON role.rolname=i.ledger_operator WHERE i.singleton;
        founding := false;
        IF TG_OP='INSERT' AND to_regclass('sv_transition.founding_members') IS NOT NULL THEN
            SELECT EXISTS (SELECT 1 FROM sv_transition.founding_members f
                           WHERE f.operation=active.operation AND f.node_id=NEW.node_id
                             AND f.scope=active.scope) INTO founding;
        END IF;
        IF TG_OP = 'INSERT' AND pg_has_role(session_user,owner_id,'MEMBER')
           AND current_setting('sv.transition_operation',true) = active.operation::text
           AND active.scope = NEW.tenant_id::text || '/' || NEW.recovery_epoch::text
           AND (founding OR EXISTS (SELECT FROM sv_transition.reservations r
                       WHERE r.operation=active.operation AND r.node_id=NEW.node_id))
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
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog,pg_temp AS $$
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
