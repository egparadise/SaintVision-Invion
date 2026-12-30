"""Bind business inventory to authenticated channel observations."""
from alembic import op

revision = "0087_business_node_links"
down_revision = "0082_project_kernel_link"  # Integration parent: 0085 (Claude A). There is no 0086.
branch_labels = depends_on = None
OWNER = "inv_business_fleet_owner"
READ = "public.business_node_state(uuid,text,text,boolean)"
LINK = "public.link_observed_node(uuid,text)"
RIGHTS = (
    "USAGE ON SCHEMA public, inv",
    "SELECT(tenant_id,node_id,status,heartbeat_at,recovery_epoch,observed_version,observed_certificate), UPDATE(link_guard) ON inv.nodes",
    "SELECT(tenant_id,node_id,version,recovery_epoch,certificate_sha256,certificate_not_after,enabled), UPDATE(lock_sentinel) ON inv.node_channels",
    "SELECT(tenant_id,node_id,version,action,certificate_sha256,recorded_at) ON inv.node_channel_audit",
    "SELECT(epoch,singleton) ON inv.control_epoch",
    "SELECT(tenant_id,node_id,attempt_id,epoch,publication,certificate_sha256,channel_version) ON inv.node_renewal_scopes",
    "SELECT(tenant_id,node_id,attempt_id,phase,heartbeat_at,floor_sha256) ON inv.node_renewal_fences",
    "SELECT(tenant_id,node_id,recovery_epoch,channel_version,snapshot,received_at) ON inv.node_resource_snapshots",
    "SELECT(tenant_id,node_id,resource_id,kind,offered,capacity) ON inv.resources",
    "SELECT(tenant_id,lease_id,resource_id,amount,released_at) ON inv.resource_leases",
    "SELECT(tenant_id,node_id,project_id,enabled) ON inv.project_nodes",
    "SELECT(tenant_id,node_id), INSERT(tenant_id,node_id,hostname,os_type,os_version,agent_version,status,heartbeat_sequence,version) ON public.nodes",
    "SELECT(tenant_id,node_id), INSERT(tenant_id,node_id) ON inv.business_node_links",
    "INSERT(tenant_id,node_id,capability_id,kind,total_quantity,unit,divisible,version) ON public.node_capabilities",
)
LEDGER = (
    "USAGE ON SCHEMA sv_transition",
    "SELECT(operation,scope,phase) ON sv_transition.operations",
    "SELECT(operation,node_id,certificate_sha256,channel_version) ON sv_transition.closed_node_steps",
    "SELECT(tenant,epoch,removed_node,authorization_id) ON sv_transition.membership_withdrawals",
    "SELECT(withdrawal_id,grant_id,node_id,certificate) ON sv_transition.replacement_enrollments",
    "SELECT(grant_id,authenticated_at,floor_sha) ON sv_transition.replacement_readiness",
)


def upgrade():
    op.execute("""
    ALTER TABLE inv.nodes ADD COLUMN observed_version bigint,
        ADD COLUMN observed_certificate text,
        ADD COLUMN link_guard boolean NOT NULL DEFAULT true CHECK(link_guard);
    CREATE TABLE inv.business_node_links (
      tenant_id uuid NOT NULL, node_id text NOT NULL,
      linked_at timestamptz NOT NULL DEFAULT clock_timestamp(),
      actor name NOT NULL DEFAULT session_user,
      confirmation text CHECK(confirmation ~ '^[a-f0-9]{64}$'),
      PRIMARY KEY(tenant_id,node_id),
      FOREIGN KEY(tenant_id,node_id) REFERENCES inv.nodes,
      FOREIGN KEY(tenant_id,node_id) REFERENCES public.nodes(tenant_id,node_id)
    );
    CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON inv.business_node_links
      FOR EACH ROW EXECUTE FUNCTION inv.immutable_record();
    ALTER TABLE inv.business_node_links ENABLE ROW LEVEL SECURITY;
    ALTER TABLE inv.business_node_links FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON inv.business_node_links
      USING(tenant_id=nullif(current_setting('inv.tenant_id',true),'')::uuid);
    GRANT SELECT(tenant_id,node_id) ON inv.business_node_links TO inv_kernel;
    """)
    op.execute(f"""
    DO $guard$
    BEGIN
      IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname='{OWNER}') THEN
        CREATE ROLE {OWNER} NOLOGIN NOSUPERUSER NOBYPASSRLS NOINHERIT NOCREATEROLE NOCREATEDB NOREPLICATION;
      END IF;
      IF EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname='{OWNER}' AND
          (rolcanlogin OR rolsuper OR rolbypassrls OR rolinherit OR rolcreaterole OR rolcreatedb OR rolreplication))
         OR EXISTS (SELECT FROM pg_catalog.pg_auth_members WHERE
           '{OWNER}'::pg_catalog.regrole IN (roleid,member))
         OR EXISTS (SELECT FROM pg_catalog.pg_shdepend
             WHERE refclassid='pg_catalog.pg_authid'::pg_catalog.regclass
               AND refobjid='{OWNER}'::pg_catalog.regrole
               AND (dbid IN (0,(SELECT oid FROM pg_catalog.pg_database WHERE datname=current_database()))
                    OR (deptype='o' AND classid<>'pg_catalog.pg_proc'::pg_catalog.regclass)))
         OR EXISTS (SELECT FROM pg_catalog.pg_db_role_setting
             WHERE setrole='{OWNER}'::pg_catalog.regrole) THEN
        RAISE EXCEPTION 'unsafe fleet reader';
      END IF;
    END $guard$;
    GRANT CREATE ON SCHEMA public TO {OWNER};
    GRANT {OWNER} TO CURRENT_USER;
    """)
    for grant in RIGHTS:
        op.execute(f"GRANT {grant} TO {OWNER}")
    op.execute(f"""
    CREATE POLICY fleet_read ON public.nodes FOR SELECT TO {OWNER}
      USING(tenant_id=nullif(current_setting('inv.tenant_id',true),'')::uuid);
    CREATE POLICY fleet_insert ON public.node_capabilities FOR INSERT TO {OWNER}
      WITH CHECK(tenant_id=nullif(current_setting('inv.tenant_id',true),'')::uuid);
    CREATE POLICY fleet_insert ON public.nodes FOR INSERT TO {OWNER}
      WITH CHECK(tenant_id=nullif(current_setting('inv.tenant_id',true),'')::uuid AND status='enrolling');
    CREATE POLICY fleet_read ON inv.node_renewal_scopes FOR SELECT TO {OWNER}
      USING(tenant_id=nullif(current_setting('inv.tenant_id',true),'')::uuid);
    CREATE POLICY fleet_read ON inv.node_renewal_fences FOR SELECT TO {OWNER}
      USING(tenant_id=nullif(current_setting('inv.tenant_id',true),'')::uuid);
    """)
    for grant in LEDGER:
        op.execute(f"""DO $$ BEGIN IF EXISTS(SELECT FROM pg_catalog.pg_namespace WHERE nspname='sv_transition')
          THEN GRANT {grant} TO {OWNER}; END IF; END $$""")
    op.execute(STATE)
    op.execute(ATTACH)
    for sig, roles in ((READ, "inv_app, inv_kernel"), (LINK, "inv_kernel")):
        op.execute(f"""REVOKE ALL ON FUNCTION {sig} FROM PUBLIC;
          GRANT EXECUTE ON FUNCTION {sig} TO {roles};
          ALTER FUNCTION {sig} OWNER TO {OWNER};""")
    op.execute(f"REVOKE CREATE ON SCHEMA public FROM {OWNER}; REVOKE {OWNER} FROM CURRENT_USER")


def downgrade():
    op.execute("""DO $$ BEGIN IF pg_catalog.row_security_active('inv.business_node_links')
      OR EXISTS(SELECT FROM inv.business_node_links) THEN RAISE EXCEPTION 'retain node link evidence'; END IF; END $$""")
    op.execute(f"DROP FUNCTION {LINK}; DROP FUNCTION {READ}")
    for grant in LEDGER:
        op.execute(f"""DO $$ BEGIN IF EXISTS(SELECT FROM pg_catalog.pg_namespace WHERE nspname='sv_transition')
          THEN REVOKE {grant} FROM {OWNER}; END IF; END $$""")
    for grant in reversed(RIGHTS):
        op.execute(f"REVOKE {grant} FROM {OWNER}")
    op.execute("""
    DROP POLICY fleet_read ON inv.node_renewal_fences;
    DROP POLICY fleet_read ON inv.node_renewal_scopes;
    DROP POLICY fleet_read ON public.nodes;
    DROP POLICY fleet_insert ON public.nodes;
    DROP POLICY fleet_insert ON public.node_capabilities;
    DROP TABLE inv.business_node_links;
    ALTER TABLE inv.nodes DROP COLUMN observed_certificate, DROP COLUMN observed_version, DROP COLUMN link_guard;
    """)


STATE = """
CREATE FUNCTION public.business_node_state(t uuid,n text,project text,lock_rows boolean)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
  r record; pending boolean; closed boolean; retired boolean; renewed boolean;
  reason text; linked boolean; scope_key text; measured jsonb; offers jsonb;
BEGIN
  IF t IS NULL OR t IS DISTINCT FROM nullif(pg_catalog.current_setting('inv.tenant_id',true),'')::uuid
  THEN RAISE EXCEPTION 'tenant scope required' USING ERRCODE='42501'; END IF;
  IF lock_rows THEN
    PERFORM 1 FROM inv.nodes WHERE tenant_id=t AND node_id=n FOR SHARE;
    PERFORM 1 FROM inv.node_channels WHERE tenant_id=t AND node_id=n FOR SHARE;
  END IF;
  SELECT a.status,a.heartbeat_at,a.recovery_epoch,a.observed_version,a.observed_certificate,
         c.version,c.enabled,c.certificate_sha256,c.certificate_not_after,c.recovery_epoch AS channel_epoch,
         e.epoch,d.recorded_at INTO r
    FROM inv.nodes a CROSS JOIN inv.control_epoch e
    LEFT JOIN inv.node_channels c ON c.tenant_id=a.tenant_id AND c.node_id=a.node_id
    LEFT JOIN inv.node_channel_audit d ON d.tenant_id=t AND d.node_id=n AND d.version=c.version
       AND d.action='provision' AND d.certificate_sha256=c.certificate_sha256
    WHERE a.tenant_id=t AND a.node_id=n AND e.singleton;
  IF NOT FOUND THEN RETURN pg_catalog.jsonb_build_object('reason','unregistered','linked',false); END IF;
  SELECT EXISTS(SELECT FROM inv.business_node_links WHERE tenant_id=t AND node_id=n) INTO linked;
  scope_key := t::text || '/' || r.epoch::text;
  SELECT EXISTS(SELECT FROM inv.node_renewal_scopes s JOIN inv.node_renewal_fences f USING(attempt_id,tenant_id,node_id)
    WHERE s.tenant_id=t AND s.node_id=n AND s.epoch=r.epoch AND s.publication='finalize'
    AND s.certificate_sha256=r.certificate_sha256 AND s.channel_version=r.version
    AND f.phase='verified' AND f.floor_sha256 IS NOT NULL AND f.heartbeat_at IS NOT NULL) INTO renewed;
  IF EXISTS(SELECT FROM pg_catalog.pg_namespace WHERE nspname='sv_transition') THEN
    BEGIN
      SELECT EXISTS(SELECT FROM sv_transition.membership_withdrawals WHERE tenant=t AND removed_node=n),
        EXISTS(SELECT FROM sv_transition.operations WHERE scope=scope_key AND phase NOT IN ('complete','superseded')),
        EXISTS(SELECT FROM sv_transition.closed_node_steps s JOIN sv_transition.operations o USING(operation)
          WHERE o.scope=scope_key AND o.phase='complete' AND s.node_id=n
          AND s.certificate_sha256=r.certificate_sha256 AND s.channel_version=r.version)
        OR EXISTS(SELECT FROM sv_transition.replacement_enrollments a
          JOIN sv_transition.replacement_readiness b USING(grant_id)
          JOIN sv_transition.membership_withdrawals w ON w.authorization_id=a.withdrawal_id
          WHERE w.tenant=t AND w.epoch=r.epoch AND a.node_id=n AND r.version=1
          AND a.certificate=r.certificate_sha256 AND b.authenticated_at IS NOT NULL AND b.floor_sha IS NOT NULL)
        INTO retired,pending,closed;
    EXCEPTION WHEN undefined_table OR undefined_column OR insufficient_privilege OR invalid_schema_name THEN
      reason := 'ledger-unavailable';
    END;
  ELSE
    closed := r.version=1;
  END IF;
  reason := coalesce(reason,CASE
    WHEN retired THEN 'withdrawn'
    WHEN r.status <> 'online' THEN r.status
    WHEN r.enabled IS NOT TRUE OR r.certificate_not_after<=clock_timestamp() THEN 'channel-disabled'
    WHEN r.recovery_epoch IS DISTINCT FROM r.epoch OR r.channel_epoch IS DISTINCT FROM r.epoch THEN 'epoch-changed'
    WHEN r.recorded_at IS NULL OR r.observed_version IS DISTINCT FROM r.version
      OR r.observed_certificate IS DISTINCT FROM r.certificate_sha256
      OR r.heartbeat_at<r.recorded_at THEN 'observation-required'
    WHEN pending OR EXISTS(SELECT FROM inv.node_renewal_fences WHERE tenant_id=t AND node_id=n
      AND phase IN ('waiting','restarting','isolated')) THEN 'transition-pending'
    WHEN NOT (closed OR renewed) THEN 'confirmation-required'
    WHEN r.heartbeat_at NOT BETWEEN clock_timestamp()-interval '15 seconds' AND clock_timestamp() THEN 'heartbeat-stale'
    WHEN project IS NOT NULL AND NOT EXISTS(SELECT FROM inv.project_nodes WHERE tenant_id=t AND node_id=n
      AND project_id=project AND enabled) THEN 'project-disabled'
    ELSE 'ready' END);
  IF reason='ready' THEN
    SELECT pg_catalog.jsonb_build_object('os',snapshot->'osType','agent',snapshot->'agentVersion',
       'cpu',snapshot->'cpuCapacityMillis','busy',snapshot->'cpuBusyMillis',
       'ram',snapshot->'memoryCapacityBytes','free',snapshot->'memoryAvailableBytes')
      INTO measured FROM inv.node_resource_snapshots WHERE tenant_id=t AND node_id=n AND recovery_epoch=r.epoch
      AND channel_version=r.version AND received_at BETWEEN clock_timestamp()-interval '15 seconds' AND clock_timestamp();
    SELECT pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object('kind',a.kind,'id',a.resource_id,'offered',a.offered,
       'capacity',a.capacity,'reserved',coalesce((SELECT sum(l.amount) FROM inv.resource_leases l WHERE
       l.tenant_id=t AND l.resource_id=a.resource_id AND l.released_at IS NULL),0)) ORDER BY a.resource_id)
      INTO offers FROM inv.resources a WHERE a.tenant_id=t AND a.node_id=n AND a.kind IN ('cpu','memory');
  END IF;
  RETURN pg_catalog.jsonb_build_object('linked',linked,'reason',reason,'status',r.status,
    'heartbeat',CASE WHEN r.observed_version=r.version AND r.observed_certificate=r.certificate_sha256
      AND r.channel_epoch=r.epoch AND r.recovery_epoch=r.epoch THEN r.heartbeat_at END,
    'measurement',measured,'offers',offers);
END $$;
"""

ATTACH = """
CREATE FUNCTION public.link_observed_node(t uuid,n text)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE state jsonb;
BEGIN
  state := public.business_node_state(t,n,NULL,true);
  IF (state->>'linked')::boolean THEN RETURN 'linked'; END IF;
  IF state->>'reason' IS DISTINCT FROM 'ready' THEN RETURN state->>'reason'; END IF;
  IF EXISTS(SELECT FROM public.nodes WHERE tenant_id=t AND node_id=n) THEN RETURN 'confirmation-required'; END IF;
  INSERT INTO public.nodes(tenant_id,node_id,hostname,os_type,os_version,agent_version,status,heartbeat_sequence,version)
    VALUES(t,n,n,coalesce(state#>>'{measurement,os}','unknown'),'unknown',
           coalesce(state#>>'{measurement,agent}','unknown'),'enrolling',0,1);
  INSERT INTO public.node_capabilities(tenant_id,node_id,capability_id,kind,total_quantity,unit,divisible,version)
    SELECT t,n,'cap_'||upper(substr(encode(sha256(convert_to(t::text||n||k,'UTF8')),'hex'),1,26)),
      k,(state->'measurement'->>k)::bigint,u,true,1
    FROM (VALUES('cpu','millicores'),('ram','bytes')) AS caps(k,u)
    WHERE (state->'measurement'->>k)::bigint>0;
  INSERT INTO inv.business_node_links(tenant_id,node_id) VALUES(t,n);
  RETURN 'linked';
END $$;
"""
