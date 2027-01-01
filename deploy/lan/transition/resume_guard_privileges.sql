-- Run in the installation transaction as the database and role installation owner.
DO $install$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'sv_transition_registration_reader') THEN
        CREATE ROLE sv_transition_registration_reader NOLOGIN NOINHERIT NOSUPERUSER
            NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
    END IF;
    IF EXISTS (SELECT FROM pg_roles r WHERE r.rolname='sv_transition_registration_reader'
               AND (r.rolcanlogin OR r.rolsuper OR r.rolinherit OR r.rolcreatedb OR r.rolcreaterole
                    OR r.rolreplication OR r.rolbypassrls OR EXISTS (
                        SELECT FROM pg_auth_members m WHERE m.member=r.oid OR m.roleid=r.oid))) THEN
        RAISE EXCEPTION 'unexpected registration guard owner privileges';
    END IF;
END
$install$;
GRANT SELECT (singleton,ledger_operator) ON sv_transition.installation_authority TO sv_transition_registration_reader;
GRANT USAGE ON SCHEMA inv, sv_transition TO sv_transition_registration_reader;
GRANT SELECT (operation,scope,phase,predecessor) ON sv_transition.operations TO sv_transition_registration_reader;
GRANT SELECT (operation,node_id) ON sv_transition.closed_node_steps, sv_transition.reservations TO sv_transition_registration_reader;
GRANT SELECT (grant_id) ON sv_transition.membership_cancellations TO sv_transition_registration_reader;
GRANT SELECT (grant_id,tenant,added_node) ON sv_transition.membership_additions TO sv_transition_registration_reader;
-- xmin is a system column. These two relations need table SELECT.
GRANT SELECT ON inv.containment_requests, inv.containment_approvals TO sv_transition_registration_reader;
GRANT SELECT (tenant_id,approval_id,decision,person_id) ON inv.containment_votes TO sv_transition_registration_reader;
GRANT SELECT (tenant_id,node_id,version) ON inv.node_controls TO sv_transition_registration_reader;
GRANT SELECT (tenant,node_id) ON sv_transition.preserved_registrations TO sv_transition_registration_reader;
ALTER FUNCTION sv_transition.preserve_unlinked() OWNER TO sv_transition_registration_reader;
ALTER FUNCTION sv_transition.guard_registration() OWNER TO sv_transition_registration_reader;
ALTER FUNCTION sv_transition.guard_truncate() OWNER TO sv_transition_registration_reader;
GRANT SELECT (operation,node_id,channel_version,certificate_sha256,evidence_digest)
    ON sv_transition.closed_node_steps TO sv_transition_registration_reader;
GRANT SELECT (tenant_id,node_id,recovery_epoch,version,certificate_sha256,certificate_not_after,enabled)
    ON inv.node_channels TO sv_transition_registration_reader;
GRANT SELECT (tenant_id,node_id,issued_at,consumed_at,xmin)
    ON inv.node_probes TO sv_transition_registration_reader;
ALTER FUNCTION sv_transition.current_resume_close(uuid,text,uuid) OWNER TO sv_transition_registration_reader;
ALTER FUNCTION sv_transition.lock_close_publication() OWNER TO sv_transition_registration_reader;
ALTER FUNCTION sv_transition.bind_resume_request() OWNER TO sv_transition_registration_reader;
ALTER FUNCTION sv_transition.verify_resume_vote() OWNER TO sv_transition_registration_reader;
REVOKE ALL ON FUNCTION sv_transition.current_resume_close(uuid,text,uuid),
    sv_transition.lock_close_publication(), sv_transition.bind_resume_request(),
    sv_transition.verify_resume_vote() FROM PUBLIC;
REVOKE ALL ON FUNCTION sv_transition.resume_device_lock(uuid,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION sv_transition.resume_device_lock(uuid,text) TO sv_transition_registration_reader;
-- Fail closed if an existing role, PUBLIC grant or ownership would permit any mutation.
DO $privileges$
BEGIN
    IF EXISTS (
        SELECT FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname IN ('inv','sv_transition') AND c.relkind IN ('r','p')
        AND (has_table_privilege('sv_transition_registration_reader',c.oid,'DELETE,TRUNCATE,TRIGGER')
             OR has_any_column_privilege('sv_transition_registration_reader',c.oid,'INSERT,UPDATE,REFERENCES'))
    ) OR has_schema_privilege('sv_transition_registration_reader','sv_transition','CREATE')
      OR has_schema_privilege('sv_transition_registration_reader','inv','CREATE') THEN
        RAISE EXCEPTION 'registration guard owner has excess write privileges';
    END IF;
END
$privileges$;

DO $founding$
BEGIN
 IF to_regclass('sv_transition.founding_members') IS NOT NULL THEN
    GRANT SELECT (operation,scope,node_id) ON sv_transition.founding_members TO sv_transition_registration_reader;
    GRANT SELECT (tenant,node_id) ON sv_transition.legacy_registrations TO sv_transition_registration_reader;
    GRANT SELECT (tenant_id,node_id,resource_id) ON inv.resources TO sv_transition_registration_reader;
    ALTER FUNCTION sv_transition.guard_legacy() OWNER TO sv_transition_registration_reader;
 END IF;
END $founding$;
GRANT EXECUTE ON FUNCTION inv.single_use_proof(uuid,text,text) TO sv_transition_registration_reader;
