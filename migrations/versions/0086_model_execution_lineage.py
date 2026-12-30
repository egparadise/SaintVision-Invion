"""Align model release lineage with completed kernel runs."""
from alembic import op

revision = "0086_model_execution_lineage"
down_revision = "0085_stored_model_measurement"
branch_labels = depends_on = None

OWNER = "inv_model_lineage_owner"
SIG = "public.model_execution_confirmed(text)"
SCOPE = "tenant_id=nullif(current_setting('inv.tenant_id',true),'')::uuid"
READ = {
    "public.models": "tenant_id,model_id,project_id",
    "public.model_versions": "tenant_id,model_id,model_version_id,produced_by_run_id",
    "inv.business_runs": "tenant_id,project_id,run_id",
    "inv.runs": "tenant_id,project_id,run_id,state,attempt",
    "inv.approval_requests": "tenant_id,project_id,run_id,approval_id,status,requester_id,required_approvals,"
                             "created_at,expires_at,action_digest,recovery_epoch",
    "inv.approval_votes": "tenant_id,approval_id,actor_id,decision,decided_at",
    "inv.approval_dispatches": "tenant_id,approval_id,command_id,created_at",
    "inv.tool_claims": "tenant_id,project_id,run_id,command_id,action_digest,recovery_epoch",
    "inv.execution_attempts": "tenant_id,project_id,run_id,command_id,attempt",
    "inv.result_commitments": "tenant_id,project_id,run_id,command_id,attempt,evidence_id",
    "inv.result_completions": "tenant_id,run_id,command_id,attempt,evidence_id",
}


def upgrade():
    op.execute(f"""
    DO $guard$ BEGIN
      IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='{OWNER}') THEN
        CREATE ROLE {OWNER} NOLOGIN NOINHERIT NOSUPERUSER NOBYPASSRLS NOCREATEROLE NOCREATEDB NOREPLICATION;
      END IF;
      IF EXISTS (SELECT FROM pg_roles WHERE rolname='{OWNER}' AND
        (rolsuper OR rolbypassrls OR rolcanlogin OR rolinherit OR rolcreatedb OR rolcreaterole OR rolreplication))
        OR EXISTS (SELECT FROM pg_auth_members WHERE '{OWNER}'::regrole IN (roleid,member))
        OR EXISTS (SELECT FROM pg_db_role_setting WHERE setrole='{OWNER}'::regrole)
        OR EXISTS (SELECT FROM pg_shdepend WHERE refclassid='pg_authid'::regclass AND refobjid='{OWNER}'::regrole
          AND (dbid IN (0,(SELECT oid FROM pg_database WHERE datname=current_database()))
          OR (deptype=$$o$$ AND classid<>$$pg_catalog.pg_proc$$::regclass))) THEN
        RAISE EXCEPTION 'unexpected lineage owner';
      END IF;
    END $guard$;
    GRANT CREATE ON SCHEMA public TO {OWNER};
    GRANT {OWNER} TO CURRENT_USER;
    GRANT USAGE ON SCHEMA public, inv TO {OWNER};
    """)
    for table, columns in READ.items():
        op.execute(f"GRANT SELECT({columns}) ON {table} TO {OWNER}")
        if table.startswith("public."):
            op.execute(f"CREATE POLICY model_execution ON {table} FOR SELECT TO {OWNER} USING ({SCOPE})")
    op.execute(f"""
    CREATE FUNCTION public.model_execution_confirmed(version_key text)
    RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $fn$
      SELECT EXISTS (
        SELECT 1 FROM public.model_versions v
        JOIN public.models m ON (m.tenant_id,m.model_id)=(v.tenant_id,v.model_id)
        JOIN inv.business_runs b ON (b.tenant_id,b.project_id,b.run_id)=
                                      (v.tenant_id,m.project_id,v.produced_by_run_id)
        JOIN inv.runs r ON (r.tenant_id,r.project_id,r.run_id)=(b.tenant_id,b.project_id,b.run_id)
        JOIN inv.approval_requests a ON (a.tenant_id,a.project_id,a.run_id)=(r.tenant_id,r.project_id,r.run_id)
        JOIN inv.approval_dispatches d ON (d.tenant_id,d.approval_id)=(a.tenant_id,a.approval_id)
        JOIN inv.tool_claims c ON (c.tenant_id,c.project_id,c.run_id,c.command_id)=
                                   (a.tenant_id,a.project_id,a.run_id,d.command_id)
        JOIN inv.execution_attempts e ON (e.tenant_id,e.project_id,e.run_id,e.command_id,e.attempt)=
                                         (c.tenant_id,c.project_id,c.run_id,c.command_id,r.attempt)
        JOIN inv.result_commitments k ON (k.tenant_id,k.project_id,k.run_id,k.command_id,k.attempt)=
                                          (e.tenant_id,e.project_id,e.run_id,e.command_id,e.attempt)
        JOIN inv.result_completions z ON (z.tenant_id,z.run_id,z.command_id,z.attempt,z.evidence_id)=
                                          (k.tenant_id,k.run_id,k.command_id,k.attempt,k.evidence_id)
        WHERE v.tenant_id=nullif(current_setting('inv.tenant_id',true),'')::uuid
          AND v.model_version_id=version_key AND r.state='succeeded' AND a.status='dispatched'
          AND c.action_digest=a.action_digest AND c.recovery_epoch=a.recovery_epoch
          AND d.created_at>=a.created_at AND d.created_at<a.expires_at
          AND (SELECT count(DISTINCT vote.actor_id) FROM inv.approval_votes vote
               WHERE vote.tenant_id=a.tenant_id AND vote.approval_id=a.approval_id
                 AND vote.decision='approve' AND vote.actor_id<>a.requester_id
                 AND vote.decided_at BETWEEN a.created_at AND d.created_at)>=a.required_approvals
      )
    $fn$;
    REVOKE ALL ON FUNCTION {SIG} FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION {SIG} TO inv_app;
    ALTER FUNCTION {SIG} OWNER TO {OWNER};
    REVOKE CREATE ON SCHEMA public FROM {OWNER};
    REVOKE {OWNER} FROM CURRENT_USER;
    """)


def downgrade():
    op.execute(f"DROP FUNCTION {SIG}")
    for table, columns in READ.items():
        if table.startswith("public."):
            op.execute(f"DROP POLICY model_execution ON {table}")
        op.execute(f"REVOKE SELECT({columns}) ON {table} FROM {OWNER}")
    op.execute(f"REVOKE USAGE ON SCHEMA public, inv FROM {OWNER}")
