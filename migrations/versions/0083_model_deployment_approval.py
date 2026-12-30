"""Two independent deployment votes. Execution decisions are never deployment votes."""
from alembic import op

revision = "0083_model_deployment_approval"
down_revision = "0082_project_kernel_link"
branch_labels = depends_on = None

OWNER = "inv_deployment_guard_owner"
TENANT = "tenant_id=nullif(current_setting('inv.tenant_id',true),'')::uuid"
RIGHTS = (
    "USAGE ON SCHEMA inv, public",
    "SELECT, UPDATE(singleton) ON inv.control_epoch",
    "SELECT, UPDATE(lock_sentinel) ON inv.business_projects, inv.business_subjects, inv.project_grants",
    "SELECT(tenant_id,project_id,status), UPDATE(kernel_lock_sentinel) ON public.projects",
    "SELECT(tenant_id,user_id,status,external_subject), UPDATE(kernel_lock_sentinel) ON public.users",
    "SELECT(tenant_id,project_id,user_id,role_code), UPDATE(kernel_lock_sentinel) ON public.project_members",
    "SELECT(tenant_id,model_id,project_id), UPDATE(deployment_lock) ON public.models",
    "SELECT(tenant_id,model_id,model_version_id,version,stage,content_sha256), UPDATE(deployment_lock) ON public.model_versions",
)
READ = ("projects", "users", "project_members", "models", "model_versions")


def upgrade():
    op.execute(f"""
    DO $guard$
    BEGIN
      IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname='{OWNER}') THEN
        CREATE ROLE {OWNER} NOLOGIN NOSUPERUSER NOBYPASSRLS NOINHERIT NOCREATEROLE NOCREATEDB NOREPLICATION;
      END IF;
      IF EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname='{OWNER}' AND
          (rolcanlogin OR rolsuper OR rolbypassrls OR rolinherit OR rolcreaterole OR rolcreatedb OR rolreplication))
         OR EXISTS (SELECT FROM pg_catalog.pg_auth_members WHERE '{OWNER}'::regrole IN (roleid,member))
         OR EXISTS (SELECT FROM pg_catalog.pg_shdepend WHERE refclassid='pg_authid'::regclass
                    AND refobjid='{OWNER}'::regrole
                    AND (dbid IN (0,(SELECT oid FROM pg_catalog.pg_database WHERE datname=current_database()))
                         OR (deptype=$$o$$ AND classid<>$$pg_catalog.pg_proc$$::pg_catalog.regclass)))
         OR EXISTS (SELECT FROM pg_catalog.pg_db_role_setting WHERE setrole='{OWNER}'::regrole) THEN
        RAISE EXCEPTION 'unsafe deployment guard owner';
      END IF;
    END $guard$;
    GRANT CREATE ON SCHEMA public TO {OWNER};
    GRANT {OWNER} TO CURRENT_USER;
    ALTER TABLE public.models ADD COLUMN deployment_lock boolean NOT NULL DEFAULT true CHECK(deployment_lock);
    ALTER TABLE public.model_versions ADD COLUMN deployment_lock boolean NOT NULL DEFAULT true CHECK(deployment_lock);

    CREATE TABLE public.deployment_approvals (
      tenant_id uuid NOT NULL, project_id text NOT NULL, approval_id char(30) NOT NULL,
      model_id char(30) NOT NULL, model_version_id char(30) NOT NULL, version text NOT NULL,
      environment text NOT NULL CHECK(environment IN ('lab','staging','pilot')),
      content_sha256 text NOT NULL CHECK(content_sha256 ~ '^[0-9a-f]{{64}}$'),
      requester text NOT NULL, recovery_epoch uuid NOT NULL,
      created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
      expires_at timestamptz NOT NULL CHECK(isfinite(expires_at) AND expires_at>created_at
                                            AND expires_at<=created_at+interval '5 minutes'),
      lock_sentinel boolean NOT NULL DEFAULT true CHECK(lock_sentinel),
      PRIMARY KEY(tenant_id,approval_id),
      FOREIGN KEY(tenant_id,project_id,requester) REFERENCES inv.project_grants,
      FOREIGN KEY(tenant_id,model_version_id) REFERENCES public.model_versions(tenant_id,model_version_id)
    );
    CREATE TABLE public.deployment_votes (
      tenant_id uuid NOT NULL, approval_id char(30) NOT NULL, voter text NOT NULL,
      decided_at timestamptz NOT NULL DEFAULT clock_timestamp(),
      PRIMARY KEY(tenant_id,approval_id,voter),
      FOREIGN KEY(tenant_id,approval_id) REFERENCES public.deployment_approvals,
      FOREIGN KEY(tenant_id,voter) REFERENCES inv.business_subjects
    );
    CREATE TABLE inv.deployment_uses (
      tenant_id uuid NOT NULL, approval_id char(30) NOT NULL, deployment_id char(30) NOT NULL,
      consumed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
      PRIMARY KEY(tenant_id,approval_id), UNIQUE(tenant_id,deployment_id),
      FOREIGN KEY(tenant_id,approval_id) REFERENCES public.deployment_approvals,
      FOREIGN KEY(tenant_id,deployment_id) REFERENCES public.deployments(tenant_id,deployment_id)
    );
    REVOKE ALL ON public.deployment_approvals,public.deployment_votes,inv.deployment_uses FROM PUBLIC,inv_app,inv_kernel;
    GRANT SELECT,INSERT ON public.deployment_approvals,public.deployment_votes TO inv_kernel;
    GRANT UPDATE(lock_sentinel) ON public.deployment_approvals TO inv_kernel,inv_app;
    GRANT SELECT ON public.deployment_approvals,public.deployment_votes TO inv_app,{OWNER};
    GRANT INSERT ON inv.deployment_uses TO {OWNER};
    REVOKE UPDATE,DELETE ON public.deployments FROM inv_app;
    GRANT UPDATE(status,superseded_at) ON public.deployments TO inv_app;
    """)
    for table in ("public.deployment_approvals", "public.deployment_votes", "inv.deployment_uses"):
        op.execute(f"""ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
            ALTER TABLE {table} FORCE ROW LEVEL SECURITY;
            CREATE POLICY tenant_isolation ON {table} USING ({TENANT}) WITH CHECK ({TENANT});""")
    for right in RIGHTS:
        op.execute(f"GRANT {right} TO {OWNER}")
    for table in READ:
        op.execute(f"CREATE POLICY deployment_guard ON public.{table} FOR ALL TO {OWNER} USING ({TENANT}) WITH CHECK ({TENANT})")
    op.execute(f"""
    CREATE FUNCTION public.guard_deployment_state() RETURNS trigger
    LANGUAGE plpgsql SECURITY INVOKER SET search_path=pg_catalog,pg_temp AS $state$
    BEGIN
      IF TG_OP='INSERT' THEN
        IF NEW.status='active' AND NEW.superseded_at IS NULL THEN RETURN NEW; END IF;
      ELSIF OLD.status='active' AND OLD.superseded_at IS NULL
        AND NEW.status='superseded' AND NEW.superseded_at IS NOT NULL
        AND isfinite(NEW.superseded_at) AND NEW.superseded_at>=OLD.deployed_at THEN
        RETURN NEW;
      END IF;
      RAISE EXCEPTION 'invalid deployment state transition' USING ERRCODE='23514';
    END $state$;
    REVOKE ALL ON FUNCTION public.guard_deployment_state() FROM PUBLIC;
    CREATE TRIGGER guard_deployment_state BEFORE INSERT OR UPDATE ON public.deployments
      FOR EACH ROW EXECUTE FUNCTION public.guard_deployment_state();

    CREATE FUNCTION public.consume_deployment_approval() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $fn$
    DECLARE
      a public.deployment_approvals%ROWTYPE;
      actor record;
      n integer := 0;
      deployed boolean := false;
    BEGIN
      IF NEW.tenant_id IS DISTINCT FROM nullif(current_setting('inv.tenant_id',true),'')::uuid
         OR NEW.deployed_by_user_id IS DISTINCT FROM current_setting('inv.user_id',true)
         OR NEW.status <> 'active' OR NEW.image_id IS NOT NULL THEN
        RAISE EXCEPTION 'deployment scope differs' USING ERRCODE='23514';
      END IF;
      SELECT r.* INTO a FROM public.deployment_approvals r
        JOIN inv.control_epoch e ON e.singleton AND e.epoch=r.recovery_epoch
        JOIN inv.business_projects b ON b.tenant_id=r.tenant_id AND b.project_id=r.project_id AND b.enabled
        JOIN public.projects p ON p.tenant_id=r.tenant_id AND p.project_id=r.project_id AND p.status='active'
        JOIN public.models m ON m.tenant_id=r.tenant_id AND m.project_id=r.project_id AND m.model_id=r.model_id
        JOIN public.model_versions v ON v.tenant_id=r.tenant_id AND v.model_id=m.model_id
          AND v.model_version_id=r.model_version_id AND v.version=r.version AND v.stage='released'
          AND v.content_sha256=r.content_sha256
        WHERE r.tenant_id=NEW.tenant_id AND r.approval_id=NEW.approval_id
          AND r.environment=NEW.environment AND r.content_sha256=NEW.deployed_digest
          AND r.model_version_id=NEW.model_version_id FOR SHARE OF e,b,p,m,v;
      IF NOT FOUND THEN RAISE EXCEPTION 'deployment approval unavailable' USING ERRCODE='23514'; END IF;
      FOR actor IN
        SELECT s.subject_id,s.user_id,g.can_request,g.can_approve,pm.role_code
        FROM inv.business_subjects s
        JOIN inv.project_grants g ON g.tenant_id=s.tenant_id AND g.subject_id=s.subject_id
          AND g.project_id=a.project_id AND g.enabled
        JOIN public.users u ON u.tenant_id=s.tenant_id AND u.user_id=s.user_id
          AND u.status='active' AND u.external_subject=s.subject_id
        JOIN public.project_members pm ON pm.tenant_id=s.tenant_id AND pm.user_id=s.user_id
          AND pm.project_id=a.project_id
        WHERE s.tenant_id=a.tenant_id AND s.enabled AND
          (s.subject_id=a.requester OR s.user_id=NEW.deployed_by_user_id OR EXISTS
           (SELECT FROM public.deployment_votes d WHERE d.tenant_id=a.tenant_id
            AND d.approval_id=a.approval_id AND d.voter=s.subject_id))
        ORDER BY s.subject_id FOR SHARE OF s,g,u,pm
      LOOP
        IF actor.user_id=NEW.deployed_by_user_id AND actor.can_approve
           AND actor.role_code IN ('owner','approver') THEN deployed := true; END IF;
        IF actor.subject_id=a.requester AND actor.can_request
           AND actor.role_code IN ('owner','maintainer','operator') THEN n := n+1;
        ELSIF actor.subject_id<>a.requester AND actor.can_approve AND actor.role_code IN ('owner','approver')
           AND EXISTS (SELECT FROM public.deployment_votes d WHERE d.tenant_id=a.tenant_id
             AND d.approval_id=a.approval_id AND d.voter=actor.subject_id
             AND d.decided_at>=a.created_at AND d.decided_at<=clock_timestamp()
             AND d.decided_at<a.expires_at) THEN n := n+1;
        END IF;
      END LOOP;
      IF NOT deployed OR n<>3 OR (SELECT count(*) FROM public.deployment_votes d
         WHERE d.tenant_id=a.tenant_id AND d.approval_id=a.approval_id)<>2 THEN
        RAISE EXCEPTION 'deployment quorum unavailable' USING ERRCODE='23514';
      END IF;
      INSERT INTO inv.deployment_uses(tenant_id,approval_id,deployment_id)
        VALUES(a.tenant_id,a.approval_id,NEW.deployment_id) ON CONFLICT DO NOTHING;
      IF NOT FOUND OR clock_timestamp()>=a.expires_at THEN
        RAISE EXCEPTION 'approval already used or expired' USING ERRCODE='23514';
      END IF;
      RETURN NEW;
    END $fn$;
    REVOKE ALL ON FUNCTION public.consume_deployment_approval() FROM PUBLIC;
    CREATE TRIGGER consume_deployment_approval AFTER INSERT ON public.deployments
      FOR EACH ROW EXECUTE FUNCTION public.consume_deployment_approval();
    ALTER FUNCTION public.consume_deployment_approval() OWNER TO {OWNER};
    REVOKE CREATE ON SCHEMA public FROM {OWNER};
    REVOKE {OWNER} FROM CURRENT_USER;
    """)


def downgrade():
    op.execute("""
    DO $$ BEGIN
      IF row_security_active('public.deployment_approvals') OR EXISTS (SELECT FROM public.deployment_approvals)
      THEN RAISE EXCEPTION 'deployment approval history must be retained'; END IF;
    END $$;
    DROP TRIGGER guard_deployment_state ON public.deployments;
    DROP FUNCTION public.guard_deployment_state();
    DROP TRIGGER consume_deployment_approval ON public.deployments;
    DROP FUNCTION public.consume_deployment_approval();
    DROP TABLE inv.deployment_uses,public.deployment_votes,public.deployment_approvals;
    REVOKE UPDATE(status,superseded_at) ON public.deployments FROM inv_app;
    GRANT UPDATE,DELETE ON public.deployments TO inv_app;
    """)
    for table in READ:
        op.execute(f"DROP POLICY deployment_guard ON public.{table}")
    for right in RIGHTS:
        op.execute(f"REVOKE {right} FROM {OWNER}")
    op.execute("""ALTER TABLE public.model_versions DROP COLUMN deployment_lock;
                  ALTER TABLE public.models DROP COLUMN deployment_lock;""")
