"""Record a business Run in the transaction that prepares its first execution.

The screen can only ask for a first execution of a linked project when the business
Workload, Run and mapping exist, and nothing created them.  ``inv_kernel`` keeps its
read-only view of the business tables: this revision gives it one function, owned by a
role that can do nothing but insert these three rows and read what it must check first
(ADR-105).

The function checks who may ask and for what: it takes the tenant from the transaction,
derives the business user from the subject the kernel authenticated, and requires the
current grant, project, membership, a ready Workspace and an unstarted Run.  A row that is
absent or not visible is a refusal.  It never changes an existing mapping.  It does not
compare the rest of the submitted spec with its digest; the kernel, its only caller, does.

Downgrade removes the function and the rights.  Recorded rows are ordinary business
records and stay.  The NOLOGIN role is shared by the cluster and stays without rights.
Upgrade reuses it only when its comment, attributes and memberships are exactly as made
and it owns or may use nothing here, nor owns anything but functions in another database.

Revision ID: 0080_business_start_records
Revises: 0079_fixed_function_search_path
"""

from alembic import op

revision = "0080_business_start_records"
down_revision = "0079_fixed_function_search_path"
branch_labels = None
depends_on = None

OWNER = "inv_business_start_owner"
#: Written with the role, and the only proof that a role found under this name is ours.
MARK = "invion 0080 owner of inv.record_business_start"
FUNCTION = "inv.record_business_start"
SIGNATURE = f"{FUNCTION}(text,text,text,text,jsonb,text)"
TENANT = "NULLIF(pg_catalog.current_setting('inv.tenant_id', true), '')::pg_catalog.uuid"

# Relation -> the columns the checks read.  Each includes tenant_id and the primary key.
READS = {
    "inv.runs": "tenant_id, project_id, run_id, state, attempt",
    "inv.project_grants": "tenant_id, project_id, subject_id, enabled, can_request",
    "inv.business_projects": "tenant_id, project_id, enabled",
    "inv.business_subjects": "tenant_id, subject_id, user_id, enabled",
    "inv.business_runs": "tenant_id, project_id, run_id",
    "public.projects": "tenant_id, project_id, status",
    "public.users": "tenant_id, user_id, status",
    "public.project_members": "tenant_id, project_id, user_id, role_code",
    "public.workspaces": "tenant_id, workspace_id, project_id, status",
}
WRITES = {
    "public.workloads": "tenant_id, workload_id, project_id, kind, objective, spec, spec_sha256,"
                        " contract_version, created_by_user_id",
    "public.runs": "tenant_id, run_id, workload_id, workspace_id, state, requested_by_user_id",
    "inv.business_runs": "tenant_id, project_id, run_id, workspace_id",
}
# public tables admit named roles only; the inv tables already have one tenant policy for all.
POLICIES = {
    **{f"business_start_{name}_read": (f"public.{name}", "SELECT", f"USING (tenant_id = {TENANT})")
       for name in ("projects", "users", "project_members", "workspaces")},
    "business_start_workloads_append": (
        "public.workloads", "INSERT", f"WITH CHECK (tenant_id = {TENANT} AND kind = 'batch')"),
    "business_start_runs_append": (
        "public.runs", "INSERT", f"WITH CHECK (tenant_id = {TENANT} AND state = 'draft')"),
}

BODY = rf"""
CREATE OR REPLACE FUNCTION {FUNCTION}(
  p_subject_id text, p_project_id text, p_run_id text, p_objective text,
  p_spec jsonb, p_spec_sha256 text
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
  v_tenant uuid := {TENANT};
  v_user text;
  v_workload text;
  v_workspace text := p_spec->>'workspaceId';
BEGIN
  IF v_tenant IS NULL THEN
    RAISE EXCEPTION 'tenant scope is required' USING ERRCODE = '42501';
  END IF;
  -- The messages name the rule only: an objective never reaches a log through here.
  IF p_objective IS NULL
     OR pg_catalog.char_length(p_objective) NOT BETWEEN 1 AND 500
     OR p_objective ~ '[\u0001-\u001f\u007f-\u009f\u2028-\u202e\u2066-\u2069]'
     OR p_objective ~ '^\s|\s$' THEN
    RAISE EXCEPTION 'objective is not one plain line' USING ERRCODE = '22023';
  END IF;
  IF p_spec_sha256 IS NULL OR p_spec_sha256 !~ '^[0-9a-f]{{64}}$'
     OR p_spec->>'workloadId' IS NULL OR p_spec->>'workloadId' !~ '^wld_[0-9A-HJKMNP-TV-Z]{{26}}$'
     OR p_spec->>'tenantId' IS DISTINCT FROM v_tenant::text
     OR p_spec->>'projectId' IS DISTINCT FROM p_project_id
     OR p_spec ? 'workspaceStart' OR p_spec ? 'workspaceResume' THEN
    RAISE EXCEPTION 'workload scope differs' USING ERRCODE = '22023';
  END IF;
  -- Business rows use the wkl_ prefix; the same number keeps one row per submitted workload.
  v_workload := 'wkl_' || pg_catalog.substr(p_spec->>'workloadId', 5);

  SELECT s.user_id INTO v_user
    FROM inv.project_grants g
    JOIN inv.business_projects bp ON bp.tenant_id = g.tenant_id AND bp.project_id = g.project_id
    JOIN inv.business_subjects s ON s.tenant_id = g.tenant_id AND s.subject_id = g.subject_id
    JOIN public.projects p ON p.tenant_id = g.tenant_id AND p.project_id = g.project_id
    JOIN public.users u ON u.tenant_id = g.tenant_id AND u.user_id = s.user_id
    JOIN public.project_members m ON m.tenant_id = g.tenant_id AND m.project_id = g.project_id
     AND m.user_id = s.user_id
   WHERE g.tenant_id = v_tenant AND g.project_id = p_project_id AND g.subject_id = p_subject_id
     AND g.enabled AND g.can_request AND bp.enabled AND s.enabled
     AND p.status = 'active' AND u.status = 'active'
     AND m.role_code IN ('owner', 'maintainer', 'operator');
  IF v_user IS NULL THEN
    RAISE EXCEPTION 'current request permission is absent' USING ERRCODE = '42501';
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM public.workspaces w
     WHERE w.tenant_id = v_tenant AND w.workspace_id = v_workspace
       AND w.project_id = p_project_id AND w.status = 'ready') THEN
    RAISE EXCEPTION 'ready workspace is absent' USING ERRCODE = '42501';
  END IF;
  IF EXISTS (SELECT 1 FROM inv.business_runs b WHERE b.tenant_id = v_tenant AND b.run_id = p_run_id) THEN
    RAISE EXCEPTION 'run already has its business record' USING ERRCODE = '23505';
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM inv.runs r
     WHERE r.tenant_id = v_tenant AND r.project_id = p_project_id AND r.run_id = p_run_id
       AND r.state = 'draft' AND r.attempt = 0) THEN
    RAISE EXCEPTION 'unstarted run is absent' USING ERRCODE = '23514';
  END IF;

  INSERT INTO public.workloads (tenant_id, workload_id, project_id, kind, objective, spec,
      spec_sha256, contract_version, created_by_user_id)
    VALUES (v_tenant, v_workload, p_project_id, 'batch', p_objective, p_spec,
      p_spec_sha256, '1.0.0', v_user);
  INSERT INTO public.runs (tenant_id, run_id, workload_id, workspace_id, state, requested_by_user_id)
    VALUES (v_tenant, p_run_id, v_workload, v_workspace, 'draft', v_user);
  INSERT INTO inv.business_runs (tenant_id, project_id, run_id, workspace_id)
    VALUES (v_tenant, p_project_id, p_run_id, v_workspace);
END
$fn$;
"""


def upgrade() -> None:
    op.execute(f"""
    DO $$
    DECLARE owner_row record;
    BEGIN
      SELECT r.*, pg_catalog.shobj_description(r.oid, 'pg_authid') AS note INTO owner_row
        FROM pg_catalog.pg_roles r WHERE r.rolname = '{OWNER}';
      IF NOT FOUND THEN
        CREATE ROLE {OWNER} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;
        COMMENT ON ROLE {OWNER} IS '{MARK}';
      -- Another database of this cluster, or an earlier downgrade, may have left the role.
      -- Anything else under this name belongs to somebody: refuse it and change nothing.
      ELSIF owner_row.note IS DISTINCT FROM '{MARK}'
         OR owner_row.rolcanlogin OR owner_row.rolsuper OR owner_row.rolcreatedb OR owner_row.rolcreaterole
         OR owner_row.rolinherit OR owner_row.rolreplication OR owner_row.rolbypassrls
         OR owner_row.rolconnlimit <> -1 OR owner_row.rolvaliduntil IS NOT NULL OR owner_row.rolconfig IS NOT NULL
         OR EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members m WHERE owner_row.oid IN (m.roleid, m.member))
         OR EXISTS (SELECT 1 FROM pg_catalog.pg_shdepend d
                     WHERE d.refclassid = 'pg_catalog.pg_authid'::pg_catalog.regclass AND d.refobjid = owner_row.oid
                       AND (d.dbid IN (0, (SELECT b.oid FROM pg_catalog.pg_database b
                                            WHERE b.datname = pg_catalog.current_database()))
                            OR d.deptype = 'o' AND d.classid <> 'pg_catalog.pg_proc'::pg_catalog.regclass)) THEN
        RAISE EXCEPTION 'role {OWNER} exists and is not the one this revision makes; review it before migrating'
          USING ERRCODE = '42710';
      END IF;
    END $$;
    -- CREATE and the membership are needed only to hand the function over.
    GRANT USAGE, CREATE ON SCHEMA inv TO {OWNER};
    GRANT USAGE ON SCHEMA public TO {OWNER};
    GRANT {OWNER} TO CURRENT_USER;
    """)
    for right, tables in (("SELECT", READS), ("INSERT", WRITES)):
        for table, columns in tables.items():
            op.execute(f"GRANT {right} ({columns}) ON {table} TO {OWNER}")
    for name, (table, command, rule) in POLICIES.items():
        op.execute(f"DROP POLICY IF EXISTS {name} ON {table}")
        op.execute(f"CREATE POLICY {name} ON {table} FOR {command} TO {OWNER} {rule}")
    op.execute(BODY)
    op.execute(f"""
    ALTER FUNCTION {SIGNATURE} OWNER TO {OWNER};
    REVOKE ALL ON FUNCTION {SIGNATURE} FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION {SIGNATURE} TO inv_kernel;
    REVOKE CREATE ON SCHEMA inv FROM {OWNER};
    REVOKE {OWNER} FROM CURRENT_USER;
    """)


def downgrade() -> None:
    op.execute(f"DROP FUNCTION IF EXISTS {SIGNATURE}")
    for name, (table, _command, _rule) in POLICIES.items():
        op.execute(f"DROP POLICY IF EXISTS {name} ON {table}")
    for right, tables in (("SELECT", READS), ("INSERT", WRITES)):
        for table, columns in tables.items():
            op.execute(f"REVOKE {right} ({columns}) ON {table} FROM {OWNER}")
    op.execute(f"REVOKE USAGE ON SCHEMA inv, public FROM {OWNER}")
