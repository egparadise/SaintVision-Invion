"""Create a new business project and its request-only kernel projection atomically."""
from alembic import op

revision = "0082_project_kernel_link"
down_revision = "0081_storage_part_intents"
branch_labels = None
depends_on = None

OWNER = "inv_project_link_owner"
SIG = "public.create_linked_project(uuid,text,text,text,text)"
RIGHTS = (
    "USAGE ON SCHEMA inv, public",
    "SELECT(tenant_id,user_id,status,external_subject) ON public.users",
    "SELECT(tenant_id,user_id,subject_id,enabled), UPDATE(lock_sentinel) ON inv.business_subjects",
    "INSERT(tenant_id,project_id,code,display_name,status,version) ON public.projects",
    "INSERT(tenant_id,project_id,user_id,role_code) ON public.project_members",
    "INSERT(tenant_id,project_id) ON inv.projects",
    "INSERT(tenant_id,project_id) ON inv.business_projects",
    "INSERT(tenant_id,project_id,subject_id,can_request,can_approve) ON inv.project_grants",
)


def upgrade():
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
               -- The role is shared by the cluster: another database may already use it for its own copy of
               -- this function. Here it must own and use nothing.
               AND (dbid IN (0,(SELECT oid FROM pg_catalog.pg_database
                                 WHERE datname=pg_catalog.current_database()))
                    OR deptype='o' AND classid<>'pg_catalog.pg_proc'::pg_catalog.regclass))
         OR EXISTS (SELECT FROM pg_catalog.pg_db_role_setting
             WHERE setrole='{OWNER}'::pg_catalog.regrole) THEN
        RAISE EXCEPTION 'unsafe project link owner';
      END IF;
    END $guard$;
    GRANT CREATE ON SCHEMA public TO {OWNER};
    GRANT {OWNER} TO CURRENT_USER;
    """)
    for grant in RIGHTS:
        op.execute(f"GRANT {grant} TO {OWNER}")
    op.execute(f"""
    CREATE POLICY link_active_user ON public.users FOR SELECT TO {OWNER}
      USING (tenant_id=NULLIF(pg_catalog.current_setting('inv.tenant_id',true),'')::pg_catalog.uuid
             AND user_id=pg_catalog.current_setting('inv.user_id',true) AND status='active');
    CREATE POLICY link_new_project ON public.projects FOR INSERT TO {OWNER}
      WITH CHECK (tenant_id=NULLIF(pg_catalog.current_setting('inv.tenant_id',true),'')::pg_catalog.uuid
                  AND status='active');
    CREATE POLICY link_new_owner ON public.project_members FOR INSERT TO {OWNER}
      WITH CHECK (tenant_id=NULLIF(pg_catalog.current_setting('inv.tenant_id',true),'')::pg_catalog.uuid
                  AND user_id=pg_catalog.current_setting('inv.user_id',true) AND role_code='owner');
    CREATE FUNCTION public.hold_contribution_identity() RETURNS trigger
    LANGUAGE plpgsql SECURITY INVOKER SET search_path=pg_catalog,pg_temp AS $guard$
    BEGIN
      IF (OLD.tenant_id,OLD.contribution_id,OLD.registered_by_user_id,OLD.node_id,
          OLD.declared_path,OLD.normalized_path,OLD.mode) IS DISTINCT FROM
         (NEW.tenant_id,NEW.contribution_id,NEW.registered_by_user_id,NEW.node_id,
          NEW.declared_path,NEW.normalized_path,NEW.mode) THEN
        RAISE EXCEPTION 'immutable contribution identity' USING ERRCODE='23514';
      END IF;
      RETURN NEW;
    END $guard$;
    REVOKE ALL ON FUNCTION public.hold_contribution_identity() FROM PUBLIC;
    CREATE TRIGGER hold_contribution_identity BEFORE UPDATE ON public.storage_contributions
      FOR EACH ROW EXECUTE FUNCTION public.hold_contribution_identity();
    CREATE FUNCTION public.create_linked_project(p_tenant uuid,p_actor text,p_project text,p_code text,p_name text)
    RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $body$
    DECLARE subject pg_catalog.text;
    BEGIN
      IF p_tenant IS NULL OR p_tenant IS DISTINCT FROM
           NULLIF(pg_catalog.current_setting('inv.tenant_id',true),'')::pg_catalog.uuid
         OR p_actor IS NULL OR p_actor IS DISTINCT FROM NULLIF(pg_catalog.current_setting('inv.user_id',true),'')
         OR p_project IS NULL OR p_project !~ '^prj_[0-9A-HJKMNP-TV-Z]{{26}}$'
         OR p_code !~ '^[a-z][a-z0-9-]{{1,62}}[a-z0-9]$' OR pg_catalog.btrim(p_name)='' THEN
        RAISE EXCEPTION 'invalid project scope' USING ERRCODE='42501';
      END IF;
      SELECT s.subject_id INTO subject FROM inv.business_subjects s
      JOIN public.users u ON (u.tenant_id,u.user_id,u.external_subject)=(s.tenant_id,s.user_id,s.subject_id)
      WHERE s.tenant_id=p_tenant AND s.user_id=p_actor AND s.enabled AND u.status='active'
      FOR SHARE OF s;
      IF NOT FOUND THEN RAISE EXCEPTION 'active account link required' USING ERRCODE='42501'; END IF;
      -- Only INSERT. Neither a preexisting public project nor an existing
      -- kernel project can acquire a new owner or grant through this function.
      INSERT INTO public.projects(tenant_id,project_id,code,display_name,status,version)
        VALUES(p_tenant,p_project,p_code,p_name,'active',1);
      INSERT INTO public.project_members(tenant_id,project_id,user_id,role_code)
        VALUES(p_tenant,p_project,p_actor,'owner');
      INSERT INTO inv.projects(tenant_id,project_id) VALUES(p_tenant,p_project);
      INSERT INTO inv.business_projects(tenant_id,project_id) VALUES(p_tenant,p_project);
      INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,can_request,can_approve)
        VALUES(p_tenant,p_project,subject,true,false);
    END $body$;
    REVOKE ALL ON FUNCTION {SIG} FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION {SIG} TO inv_app;
    ALTER FUNCTION {SIG} OWNER TO {OWNER};
    REVOKE CREATE ON SCHEMA public FROM {OWNER};
    REVOKE {OWNER} FROM CURRENT_USER;
    """)


def downgrade():
    op.execute(f"DROP FUNCTION {SIG}")
    op.execute("""
    DROP TRIGGER hold_contribution_identity ON public.storage_contributions;
    DROP FUNCTION public.hold_contribution_identity();
    DROP POLICY link_active_user ON public.users;
    DROP POLICY link_new_project ON public.projects;
    DROP POLICY link_new_owner ON public.project_members;
    """)
    for grant in reversed(RIGHTS):
        op.execute(f"REVOKE {grant} FROM {OWNER}")
