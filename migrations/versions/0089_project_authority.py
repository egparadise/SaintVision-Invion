"""Keep project authority within current membership."""
from alembic import op

revision = "0089_project_authority"
down_revision = "0088_account_only"
branch_labels = depends_on = None

OWNER = "inv_project_authority_owner"
SIG = "public.reduce_project_authority()"
RIGHTS = (
    "SELECT(tenant_id,project_id) ON inv.business_projects",
    "SELECT(tenant_id,user_id,subject_id) ON inv.business_subjects",
    "SELECT(tenant_id,project_id,subject_id,enabled,can_request,can_approve), "
    "UPDATE(enabled,can_request,can_approve) ON inv.project_grants",
)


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
        RAISE EXCEPTION 'unexpected project authority owner';
      END IF;
    END $guard$;
    GRANT CREATE ON SCHEMA public TO {OWNER};
    GRANT {OWNER} TO CURRENT_USER;
    GRANT USAGE ON SCHEMA public, inv TO {OWNER};
    """)
    for grant in RIGHTS:
        op.execute(f"GRANT {grant} TO {OWNER}")
    op.execute(f"""
    CREATE FUNCTION {SIG} RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path=pg_catalog,pg_temp AS $body$
    DECLARE
      prior text := current_setting('inv.tenant_id',true);
      subject text;
      project text;
      ask boolean := false;
      vote boolean := false;
    BEGIN
      IF TG_RELID='public.project_members'::regclass THEN
        project := OLD.project_id;
        IF TG_OP='UPDATE' THEN
          IF (NEW.tenant_id,NEW.project_id,NEW.user_id) IS DISTINCT FROM
             (OLD.tenant_id,OLD.project_id,OLD.user_id) THEN
            RAISE EXCEPTION 'Membership identity is fixed' USING ERRCODE='23514';
          END IF;
          IF NEW.role_code=OLD.role_code THEN RETURN NULL; END IF;
          ask := NEW.role_code IN ('owner','maintainer','operator');
          vote := NEW.role_code IN ('owner','approver');
        END IF;
      ELSIF TG_RELID='public.users'::regclass THEN
        IF TG_OP='UPDATE' AND NEW.status='active' AND NEW.external_subject IS NOT DISTINCT FROM OLD.external_subject
          THEN RETURN NULL; END IF;
      ELSIF TG_RELID='inv.business_subjects'::regclass THEN
        IF NEW.enabled THEN RETURN NULL; END IF;
      ELSE
        RAISE EXCEPTION 'Unexpected relation';
      END IF;
      PERFORM set_config('inv.tenant_id',OLD.tenant_id::text,true);
      SELECT b.subject_id INTO subject FROM inv.business_subjects b
        WHERE b.tenant_id=OLD.tenant_id AND b.user_id=OLD.user_id;
      -- Kernel readers lock grants before business rows. Never wait in reverse.
      PERFORM g.project_id FROM inv.project_grants g JOIN inv.business_projects b USING(tenant_id,project_id)
        WHERE g.tenant_id=OLD.tenant_id AND g.subject_id=subject
          AND (project IS NULL OR g.project_id=project)
        ORDER BY g.project_id FOR UPDATE OF g NOWAIT;
      UPDATE inv.project_grants g SET
        can_request=g.can_request AND ask, can_approve=g.can_approve AND vote,
        enabled=g.enabled AND ((g.can_request AND ask) OR (g.can_approve AND vote))
        WHERE g.tenant_id=OLD.tenant_id AND g.subject_id=subject
          AND (project IS NULL OR g.project_id=project)
          AND EXISTS(SELECT FROM inv.business_projects b
            WHERE b.tenant_id=g.tenant_id AND b.project_id=g.project_id);
      PERFORM set_config('inv.tenant_id',coalesce(prior,''),true);
      RETURN NULL;
    END $body$;
    REVOKE ALL ON FUNCTION {SIG} FROM PUBLIC;
    CREATE TRIGGER reduce_project_authority AFTER UPDATE OF role_code,tenant_id,project_id,user_id
      OR DELETE ON public.project_members FOR EACH ROW EXECUTE FUNCTION {SIG};
    CREATE TRIGGER reduce_project_authority AFTER UPDATE OF status,external_subject
      OR DELETE ON public.users FOR EACH ROW EXECUTE FUNCTION {SIG};
    CREATE TRIGGER reduce_project_authority AFTER UPDATE OF enabled
      ON inv.business_subjects FOR EACH ROW EXECUTE FUNCTION {SIG};
    ALTER FUNCTION {SIG} OWNER TO {OWNER};
    REVOKE CREATE ON SCHEMA public FROM {OWNER};
    REVOKE {OWNER} FROM CURRENT_USER;
    """)


def downgrade():
    for table in ("public.project_members", "public.users", "inv.business_subjects"):
        op.execute(f"DROP TRIGGER reduce_project_authority ON {table}")
    op.execute(f"DROP FUNCTION {SIG}")
    for grant in RIGHTS:
        op.execute(f"REVOKE {grant} FROM {OWNER}")
    op.execute(f"REVOKE USAGE ON SCHEMA public, inv FROM {OWNER}")
