"""Keep server measurements of immutable file versions distinct from node observations."""
from alembic import op

revision = "0085_stored_model_measurement"
down_revision = "0084_user_file_uploads"
branch_labels = depends_on = None

OWNER = "inv_stored_measurement_owner"
SIG = "public.bind_stored_model(uuid,text,text,uuid,uuid,text,bigint)"
SCOPE = "tenant_id=nullif(current_setting('inv.tenant_id',true),'')::uuid"
RIGHTS = (
    "USAGE ON SCHEMA public, inv",
    "SELECT(tenant_id,project_id,upload_id,object_id,version_id,content_hash,size_bytes,state) ON inv.user_uploads",
    "SELECT(tenant_id,model_id,project_id), UPDATE(stored_model_lock) ON public.models",
    "SELECT(tenant_id,model_id,model_version_id,stage,content_sha256,byte_size,verified_at,stored_measurement_id), UPDATE(stored_measurement_id) ON public.model_versions",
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
        RAISE EXCEPTION 'unexpected measurement owner';
      END IF;
    END $guard$;
    GRANT CREATE ON SCHEMA public TO {OWNER};
    GRANT {OWNER} TO CURRENT_USER;
    REVOKE UPDATE ON public.models FROM inv_app;
    GRANT UPDATE(name,task,description) ON public.models TO inv_app;
    DO $scope$ BEGIN
      IF has_column_privilege('inv_app','public.models','tenant_id','UPDATE')
         OR has_column_privilege('inv_app','public.models','project_id','UPDATE')
         OR has_column_privilege('inv_app','public.models','model_id','UPDATE')
         OR has_column_privilege('inv_app','public.model_versions','model_id','UPDATE')
         OR has_column_privilege('inv_app','public.model_versions','tenant_id','UPDATE') THEN
        RAISE EXCEPTION 'unexpected model scope privileges';
      END IF;
    END $scope$;
    ALTER TABLE public.models ADD COLUMN stored_model_lock boolean NOT NULL DEFAULT true CHECK(stored_model_lock);
    CREATE TABLE public.stored_model_measurements(
      tenant_id uuid NOT NULL, project_id text NOT NULL, model_version_id char(30) NOT NULL,
      measurement_id text NOT NULL DEFAULT gen_random_uuid()::text,
      object_id uuid NOT NULL, version_id uuid NOT NULL,
      content_sha256 text NOT NULL CHECK(content_sha256 ~ '^[0-9a-f]{{64}}$'),
      byte_size bigint NOT NULL CHECK(byte_size>0),
      measured_at timestamptz NOT NULL DEFAULT clock_timestamp(),
      PRIMARY KEY(tenant_id,model_version_id),
      UNIQUE(tenant_id,model_version_id,measurement_id,content_sha256,byte_size),
      FOREIGN KEY(tenant_id,model_version_id) REFERENCES public.model_versions(tenant_id,model_version_id),
      FOREIGN KEY(object_id) REFERENCES inv.user_uploads(object_id),
      FOREIGN KEY(version_id) REFERENCES inv.user_uploads(version_id)
    );
    ALTER TABLE public.stored_model_measurements ENABLE ROW LEVEL SECURITY;
    ALTER TABLE public.stored_model_measurements FORCE ROW LEVEL SECURITY;
    CREATE POLICY stored_measurement ON public.stored_model_measurements USING ({SCOPE}) WITH CHECK ({SCOPE});
    REVOKE ALL ON public.stored_model_measurements FROM PUBLIC,inv_kernel,inv_app;
    GRANT SELECT ON public.stored_model_measurements TO inv_app;
    GRANT SELECT,INSERT ON public.stored_model_measurements TO {OWNER};
    ALTER TABLE public.model_versions
      ADD COLUMN stored_measurement_id text,
      ADD CONSTRAINT fk_stored_measurement FOREIGN KEY
        (tenant_id,model_version_id,stored_measurement_id,content_sha256,byte_size)
        REFERENCES public.stored_model_measurements(tenant_id,model_version_id,measurement_id,content_sha256,byte_size),
      ADD CONSTRAINT one_measurement_kind CHECK(verified_at IS NULL OR stored_measurement_id IS NULL),
      DROP CONSTRAINT ck_model_versions_release_requires_verification_and_pin,
      ADD CONSTRAINT ck_model_versions_release_requires_verification_and_pin CHECK
        (stage <> 'released' OR ((verified_at IS NOT NULL OR stored_measurement_id IS NOT NULL)
                                  AND retention_pinned_until IS NOT NULL));
    CREATE POLICY stored_measurement ON public.models TO {OWNER} USING ({SCOPE}) WITH CHECK ({SCOPE});
    CREATE POLICY stored_measurement ON public.model_versions TO {OWNER} USING ({SCOPE}) WITH CHECK ({SCOPE});
    """)
    for right in RIGHTS:
        op.execute(f"GRANT {right} TO {OWNER}")
    op.execute(f"""
    CREATE FUNCTION public.bind_stored_model(t uuid,p text,v text,o uuid,b uuid,h text,n bigint)
    RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $fn$
    DECLARE bound text;
    BEGIN
      IF t IS DISTINCT FROM nullif(current_setting('inv.tenant_id',true),'')::uuid THEN
        RAISE EXCEPTION 'tenant required' USING ERRCODE='42501';
      END IF;
      SELECT mv.stored_measurement_id INTO bound FROM public.model_versions mv
        JOIN public.models m ON m.tenant_id=mv.tenant_id AND m.model_id=mv.model_id
        JOIN inv.user_uploads u ON u.tenant_id=m.tenant_id AND u.project_id=m.project_id
        WHERE mv.tenant_id=t AND mv.model_version_id=v AND m.project_id=p
          AND mv.content_sha256=h AND mv.byte_size=n AND mv.verified_at IS NULL
          AND u.state='ready' AND u.object_id=o AND u.version_id=b AND u.content_hash=h AND u.size_bytes=n
          AND mv.stage IN ('draft','candidate') FOR UPDATE OF mv FOR SHARE OF m;
      IF NOT FOUND THEN RAISE EXCEPTION 'stored model differs' USING ERRCODE='23514'; END IF;
      IF bound IS NOT NULL THEN
        IF NOT EXISTS(SELECT FROM public.stored_model_measurements s WHERE s.tenant_id=t
          AND s.project_id=p AND s.model_version_id=v AND s.measurement_id=bound
          AND s.object_id=o AND s.version_id=b) THEN
          RAISE EXCEPTION 'already measured elsewhere' USING ERRCODE='23514';
        END IF;
        RETURN bound;
      END IF;
      INSERT INTO public.stored_model_measurements
        (tenant_id,project_id,model_version_id,object_id,version_id,content_sha256,byte_size)
        VALUES(t,p,v,o,b,h,n) RETURNING measurement_id INTO bound;
      UPDATE public.model_versions SET stored_measurement_id=bound WHERE tenant_id=t AND model_version_id=v;
      IF NOT FOUND THEN RAISE EXCEPTION 'binding unavailable' USING ERRCODE='23514'; END IF;
      RETURN bound;
    END $fn$;
    REVOKE ALL ON FUNCTION {SIG} FROM PUBLIC,inv_app;
    GRANT EXECUTE ON FUNCTION {SIG} TO inv_kernel;
    ALTER FUNCTION {SIG} OWNER TO {OWNER};
    REVOKE CREATE ON SCHEMA public FROM {OWNER};
    REVOKE {OWNER} FROM CURRENT_USER;
    """)


def downgrade():
    op.execute(f"""
    DO $$ BEGIN
      IF row_security_active('public.stored_model_measurements') OR EXISTS (SELECT FROM public.stored_model_measurements)
      THEN RAISE EXCEPTION 'retain stored model evidence'; END IF;
    END $$;
    DROP FUNCTION {SIG};
    DROP POLICY stored_measurement ON public.models;
    DROP POLICY stored_measurement ON public.model_versions;
    """)
    for right in RIGHTS:
        op.execute(f"REVOKE {right} FROM {OWNER}")
    op.execute("""
    ALTER TABLE public.model_versions DROP COLUMN stored_measurement_id,
      ADD CONSTRAINT ck_model_versions_release_requires_verification_and_pin CHECK
        (stage <> 'released' OR (verified_at IS NOT NULL AND retention_pinned_until IS NOT NULL));
    DROP TABLE public.stored_model_measurements;
    ALTER TABLE public.models DROP COLUMN stored_model_lock;
    REVOKE UPDATE(name,task,description) ON public.models FROM inv_app;
    GRANT UPDATE ON public.models TO inv_app;
    """)
