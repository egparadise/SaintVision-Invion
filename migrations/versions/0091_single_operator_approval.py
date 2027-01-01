"""One designated operator may approve, as an explicit, recorded exception to two people.

The default stays ``independent-two``. Only the installer's own database login can change
the mode; no product role, request, setting or environment variable can. Single-operator
decisions live in their own tables and never become votes.

* ``inv.tenant_controls`` is the common lock: products take it FOR SHARE, a mode change
  takes it FOR UPDATE, and every approval row pins the version it was made under.
* A business row's own state change consumes its approval, in the same statement.
* A consumed document must leave its work row in the same transaction.
"""
from alembic import op

revision = "0091_single_operator_approval"
down_revision = "0090_renewal_survivors"
branch_labels = depends_on = None

OWNER = "inv_single_approval_owner"
LINEAGE_OWNER = "inv_model_lineage_owner"
TENANT = "tenant_id=nullif(current_setting('inv.tenant_id',true),'')::uuid"
HEX = "~ '^[0-9a-f]{64}$'"
PINNED = ("approval_requests", "containment_approvals", "git_operations")
APPEND_ONLY = (
    "approval_mode_changes", "single_documents", "single_requests", "single_decisions",
    "single_uses", "single_document_works", "containment_suggestions", "admission_closures",
    "bootstrap_closures",
)
CLOSED_ONCE = ("single_challenges", "login_measurements")
TABLES = APPEND_ONLY + CLOSED_ONCE
READ = (
    "SELECT ON inv.operator_grants, inv.project_grants, inv.approval_requests, inv.approval_dispatches,"
    " inv.containment_approvals, inv.git_operations, inv.business_projects, inv.business_subjects, inv.nodes",
    "SELECT, UPDATE(updated_at) ON inv.tenant_controls",
    "SELECT(tenant_id) ON inv.tenants",
    "SELECT(tenant_id,project_id,status) ON public.projects",
    "SELECT(tenant_id,user_id,status) ON public.users",
    "SELECT(tenant_id,project_id,user_id,role_code) ON public.project_members",
)
PUBLIC_READ = ("projects", "users", "project_members")
KERNEL_FUNCTIONS = (
    "inv.lock_approval_mode(uuid)",
    "inv.open_single_request(uuid,text,text)",
    "inv.issue_single_challenge(uuid,uuid,text,text,text)",
    "inv.decide_single_request(uuid,uuid,text,text,text,text,text,timestamptz,text[])",
    "inv.start_login_measurement(uuid,text,text,text)",
    "inv.finish_login_measurement(uuid,uuid,text,text,text,timestamptz,text[])",
    "inv.suggest_containment(uuid,uuid,text,text,text,text)",
    "inv.single_use_proof(uuid,text,text)",
)
# The migration's own administrator runs these; the transition installer grants them to its
# ledger operator. No product role receives the two document functions.
INSTALLER_FUNCTIONS = (
    "inv.lock_approval_mode(uuid)",
    "inv.single_use_proof(uuid,text,text)",
    "inv.register_single_document(uuid,text,uuid,bytea)",
    "inv.consume_single_document(uuid,text,uuid,text,text)",
)
INTERNAL_FUNCTIONS = (
    "inv.grant_new_project_operator()",
    "inv.require_approval_tenant(uuid)",
    "inv.single_operator_permitted(uuid,text,text,text,text,uuid)",
    "inv.consume_single(uuid,text,text,text)",
    "inv.stamp_approval_mode()",
    "inv.enforce_approval_mode()",
    "inv.refuse_single_vote()",
    "inv.refuse_single_deployment()",
    "inv.refuse_single_contribution()",
    "inv.require_single_document_use()",
    "inv.require_single_document_work()",
)
OWNER_FUNCTIONS = tuple(dict.fromkeys(KERNEL_FUNCTIONS + INSTALLER_FUNCTIONS + INTERNAL_FUNCTIONS))
# Run with the installer's own rights: the product roles can never execute them.
INVOKER_FUNCTIONS = (
    "inv.single_record_immutable()",
    "inv.guard_single_closure()",
    "inv.change_approval_mode(uuid,text,bigint,uuid,text,text,uuid,text,text,bytea,text,text,text)",
    "inv.record_bootstrap_closure(uuid,text,text,text)",
    "inv.close_admission(uuid,text,text)",
)

# Three existing functions are replaced whole: a migration that edits stored text cannot be read by the
# role check before an upgrade. The text below is 0090's. Each pair is one fragment: (before, after).
APPROVAL = """CREATE OR REPLACE FUNCTION inv.guard_approval_request()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
BEGIN
 IF TG_OP='DELETE' THEN RAISE EXCEPTION 'approval history is immutable' USING ERRCODE='23514'; END IF;
 IF (to_jsonb(NEW)-'status') IS DISTINCT FROM (to_jsonb(OLD)-'status') THEN
  RAISE EXCEPTION 'approval scope is immutable; create a new run' USING ERRCODE='23514';
 END IF;
 IF NEW.status=OLD.status THEN RETURN NEW; END IF;
 IF NOT ((OLD.status='pending' AND NEW.status IN ('approved','rejected','expired')) OR
         (OLD.status='approved' AND NEW.status IN ('dispatched','expired'))) THEN
  RAISE EXCEPTION 'invalid approval transition' USING ERRCODE='23514';
 END IF;
 IF NEW.status='approved' AND (SELECT count(*) FROM inv.approval_votes WHERE tenant_id=NEW.tenant_id AND approval_id=NEW.approval_id AND decision='approve') < NEW.required_approvals THEN
  RAISE EXCEPTION 'approval quorum missing' USING ERRCODE='23514';
 END IF;
 IF NEW.status='dispatched' AND NOT EXISTS(SELECT 1 FROM inv.approval_dispatches WHERE tenant_id=NEW.tenant_id AND approval_id=NEW.approval_id) THEN
  RAISE EXCEPTION 'durable dispatch missing' USING ERRCODE='23514';
 END IF;
 RETURN NEW;
END; $function$;"""
BINDING = """CREATE OR REPLACE FUNCTION inv.guard_business_binding()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
BEGIN
 IF NOT EXISTS (
  SELECT 1 FROM public.workspace_edit_locks l
  JOIN inv.workspace_resumptions s ON s.tenant_id=l.tenant_id AND s.checkout_id=l.checkout_id
  JOIN inv.approval_requests a ON a.tenant_id=s.tenant_id AND a.run_id=s.run_id
  JOIN inv.runs r ON r.tenant_id=s.tenant_id AND r.run_id=s.run_id
  WHERE l.tenant_id=NEW.tenant_id AND l.lock_id=NEW.lock_id AND l.released_at IS NULL
   AND l.project_id=NEW.project_id AND l.run_id=NEW.run_id
   AND s.resume_id=NEW.resume_id AND a.approval_id=NEW.approval_id
   AND a.requester_id=l.held_by_subject_id AND a.status='pending'
   AND s.workspace_id=l.workspace_id AND s.run_id=l.run_id AND s.project_id=l.project_id
   AND l.content_sha256=s.workload->'workspaceResume'->>'inputSha256'
   AND l.input_size_bytes=(s.workload->'workspaceResume'->>'inputSizeBytes')::bigint
   AND a.bound_run_version=NEW.bound_run_version AND r.version=NEW.bound_run_version
   AND r.state='awaiting_approval' AND a.required_approvals=2
   AND s.recovery_epoch=NEW.recovery_epoch AND a.recovery_epoch=NEW.recovery_epoch
   AND l.recovery_epoch=NEW.recovery_epoch
   AND NEW.recovery_epoch=(SELECT epoch FROM inv.control_epoch WHERE singleton)
 ) THEN RAISE EXCEPTION 'Binding requires the actual frozen input and new approval' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END $function$;"""
LINEAGE = """CREATE OR REPLACE FUNCTION public.model_execution_confirmed(version_key text)
 RETURNS boolean
 LANGUAGE sql
 STABLE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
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
    $function$;"""

REPLACED = (
    ("inv.guard_approval_request()", APPROVAL, (
        ("IF NEW.status='approved' AND (SELECT",
         "IF NEW.status='approved' AND NEW.approval_mode='independent-two' AND (SELECT"),
    ), "da86ce03d1b602a27dfad165f18fdc1d9fe35bf8d2fb4209ac6b686428b4c48c",
     "7a34dc8fa814e06c6d47b74db8753332ab4de0fef1956efe52026d601c8ee846"),
    ("inv.guard_business_binding()", BINDING, (
        ('AND a.required_approvals=2',
         "AND a.required_approvals=CASE a.approval_mode WHEN 'single-operator' THEN 1 ELSE 2 END"),
    ), "804ba945a5be82a9d7546e82211256cdcee1bfc2245274797f17e33f9b42584e",
     "9ac512567261ea69c3d0c145bae5b90bfb1a5b904326931c86c0d03073e66ffb"),
    ("public.model_execution_confirmed(text)", LINEAGE, (
        ('AND (SELECT count(DISTINCT vote.actor_id)',
         "AND CASE WHEN a.approval_mode='single-operator' THEN EXISTS (\n"
         '              SELECT 1 FROM inv.single_uses u JOIN inv.single_decisions s\n'
         '                ON (s.tenant_id,s.request_id)=(u.tenant_id,u.request_id)\n'
         "              WHERE u.tenant_id=a.tenant_id AND u.kind='run' AND u.ref=a.approval_id\n"
         "                AND u.use_ref=d.command_id::text AND s.decision='approve')\n"
         '            ELSE (SELECT count(DISTINCT vote.actor_id)'),
        ('AND d.created_at)>=a.required_approvals',
         'AND d.created_at)>=a.required_approvals END'),
    ), "5efd39420cb18caf4f1266e09536c12683a3eb1bdb73ff160f1156fb178550f2",
     "051eea9836897fb7234db69850a214df1487201ee959a013ddf7402654610cad"),
)


def replace_functions(*, back=False):
    """Install the whole new text, only over the exact text it was written against."""
    op.execute(f"GRANT {LINEAGE_OWNER} TO CURRENT_USER")
    op.execute(f"GRANT CREATE ON SCHEMA public TO {LINEAGE_OWNER}")
    for signature, text, fragments, before, after in REPLACED:
        changed = text
        for fragment in fragments:
            if changed.count(fragment[0]) != 1:
                raise RuntimeError(f"unexpected fragment of {signature}")
            changed = changed.replace(*fragment)
        steps = ((after, None), (None, text), (before, None)) if back else ((before, None), (None, changed), (after, None))
        for digest, statement in steps:
            op.execute(statement or f"""
    DO $check$ BEGIN
      IF encode(sha256(convert_to(pg_get_functiondef('{signature}'::regprocedure),'UTF8')),'hex')<>'{digest}' THEN
        RAISE EXCEPTION 'unexpected definition of {signature}';
      END IF;
    END $check$;""")
    op.execute(f"REVOKE CREATE ON SCHEMA public FROM {LINEAGE_OWNER}")
    op.execute(f"REVOKE {LINEAGE_OWNER} FROM CURRENT_USER")


def create_owner():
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
          AND dbid IN (0,(SELECT oid FROM pg_database WHERE datname=current_database()))) THEN
        RAISE EXCEPTION 'unexpected single approval owner';
      END IF;
    END $guard$;
    GRANT CREATE ON SCHEMA inv TO {OWNER};
    GRANT {OWNER} TO CURRENT_USER;
    GRANT USAGE ON SCHEMA inv, public TO {OWNER};
    """)
    for right in READ:
        op.execute(f"GRANT {right} TO {OWNER}")
    for table in PUBLIC_READ:
        op.execute(f"CREATE POLICY single_approval ON public.{table} FOR SELECT TO {OWNER} USING ({TENANT})")


def create_tables():
    op.execute(f"""
    ALTER TABLE inv.project_grants
      ADD COLUMN created_as_owner boolean NOT NULL DEFAULT false,
      ADD COLUMN single_approval_version bigint CONSTRAINT positive_single_approval_version CHECK(single_approval_version>0);
    CREATE INDEX single_project_grants ON inv.project_grants(tenant_id) WHERE single_approval_version IS NOT NULL;
    ALTER TABLE inv.tenant_controls
      ADD COLUMN approval_mode text NOT NULL DEFAULT 'independent-two'
        CONSTRAINT tenant_approval_mode CHECK(approval_mode IN ('independent-two','single-operator')),
      ADD COLUMN approval_mode_version bigint NOT NULL DEFAULT 0
        CONSTRAINT tenant_approval_mode_version CHECK(approval_mode_version>=0
          AND (approval_mode='independent-two' OR approval_mode_version>0));

    CREATE TABLE inv.login_measurements (
      tenant_id uuid NOT NULL REFERENCES inv.tenants, measurement_id uuid NOT NULL,
      operator_person_id uuid NOT NULL,
      operator_subject text NOT NULL CHECK(length(operator_subject) BETWEEN 1 AND 200),
      operator_client_id text NOT NULL CHECK(length(operator_client_id) BETWEEN 1 AND 200),
      nonce_hash text NOT NULL CHECK(nonce_hash {HEX}),
      issued_at timestamptz NOT NULL, expires_at timestamptz NOT NULL CHECK(expires_at>issued_at),
      auth_time timestamptz, amr text[], passed boolean, result_sha256 text CHECK(result_sha256 {HEX}),
      finished_at timestamptz,
      PRIMARY KEY(tenant_id,measurement_id), UNIQUE(tenant_id,nonce_hash),
      CHECK((finished_at IS NULL)=(passed IS NULL) AND (finished_at IS NULL)=(result_sha256 IS NULL))
    );
    CREATE TABLE inv.approval_mode_changes (
      tenant_id uuid NOT NULL REFERENCES inv.tenants, version bigint NOT NULL CHECK(version>0),
      mode text NOT NULL CHECK(mode IN ('independent-two','single-operator')),
      operator_person_id uuid, operator_subject text, operator_client_id text,
      revoked_project_approvals jsonb NOT NULL DEFAULT '[]'::jsonb,
      measurement_id uuid, receipt_spki text CHECK(receipt_spki {HEX}),
      document bytea, document_sha256 text, signature text,
      reason text NOT NULL CHECK(length(btrim(reason)) BETWEEN 1 AND 300),
      changed_by text NOT NULL CHECK(length(changed_by) BETWEEN 1 AND 200),
      changed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
      PRIMARY KEY(tenant_id,version),
      FOREIGN KEY(tenant_id,measurement_id) REFERENCES inv.login_measurements,
      CHECK(document_sha256 IS NOT DISTINCT FROM encode(sha256(document),'hex')),
      CHECK((mode='single-operator')=(num_nulls(operator_person_id,operator_subject,operator_client_id,
             measurement_id,receipt_spki,document,signature)=0)),
      CHECK(mode='single-operator' OR num_nonnulls(operator_person_id,operator_subject,operator_client_id,
             measurement_id,receipt_spki,document,signature)=0)
    );
    CREATE TABLE inv.single_documents (
      tenant_id uuid NOT NULL REFERENCES inv.tenants, document_id uuid NOT NULL,
      purpose text NOT NULL CHECK(purpose IN ('founding-begin','founding-cancel','founding-succeed',
                                              'leaf-issuance','node-departure','node-withdrawal')),
      operation uuid NOT NULL,
      document bytea NOT NULL CHECK(octet_length(document) BETWEEN 2 AND 1048576),
      sha256 text NOT NULL CHECK(sha256=encode(sha256(document),'hex')),
      requester text NOT NULL, approval_mode_version bigint NOT NULL,
      created_at timestamptz NOT NULL, expires_at timestamptz NOT NULL,
      PRIMARY KEY(tenant_id,document_id), UNIQUE(tenant_id,purpose,operation),
      CHECK(expires_at>created_at AND expires_at<=created_at+interval '4 hours')
    );
    CREATE TABLE inv.single_requests (
      tenant_id uuid NOT NULL REFERENCES inv.tenants, request_id uuid NOT NULL,
      kind text NOT NULL CHECK(kind IN ('run','containment','git','document')),
      ref text NOT NULL CHECK(length(ref) BETWEEN 1 AND 100), project_id text,
      action text NOT NULL, risk text NOT NULL CHECK(risk IN ('protective','normal','high')),
      digest text NOT NULL CHECK(digest {HEX}), approval_mode_version bigint NOT NULL,
      requester text NOT NULL, operator_person_id uuid NOT NULL,
      operator_subject text NOT NULL, operator_client_id text NOT NULL,
      created_at timestamptz NOT NULL, not_before timestamptz NOT NULL, expires_at timestamptz NOT NULL,
      PRIMARY KEY(tenant_id,request_id), UNIQUE(tenant_id,kind,ref),
      FOREIGN KEY(tenant_id,approval_mode_version) REFERENCES inv.approval_mode_changes,
      CHECK(not_before>=created_at AND expires_at>not_before),
      CHECK((kind IN ('run','git'))=(project_id IS NOT NULL)),
      CHECK(risk<>'protective' OR kind='containment')
    );
    CREATE TABLE inv.single_challenges (
      tenant_id uuid NOT NULL, challenge_id uuid NOT NULL, request_id uuid NOT NULL,
      operator_subject text NOT NULL, operator_client_id text NOT NULL,
      approval_mode_version bigint NOT NULL, digest text NOT NULL,
      nonce_hash text NOT NULL CHECK(nonce_hash {HEX}),
      issued_at timestamptz NOT NULL, expires_at timestamptz NOT NULL CHECK(expires_at>issued_at),
      state text NOT NULL DEFAULT 'open' CHECK(state IN ('open','used','replaced')), closed_at timestamptz,
      PRIMARY KEY(tenant_id,challenge_id), UNIQUE(tenant_id,nonce_hash),
      FOREIGN KEY(tenant_id,request_id) REFERENCES inv.single_requests,
      CHECK((state='open')=(closed_at IS NULL))
    );
    CREATE UNIQUE INDEX single_challenge_open ON inv.single_challenges(tenant_id,operator_subject) WHERE state='open';
    CREATE TABLE inv.single_decisions (
      tenant_id uuid NOT NULL, request_id uuid NOT NULL,
      decision text NOT NULL CHECK(decision IN ('approve','reject','protective')),
      operator_person_id uuid NOT NULL, operator_subject text NOT NULL, self_requested boolean NOT NULL,
      decided_at timestamptz NOT NULL, challenge_id uuid, auth_time timestamptz, amr text[],
      PRIMARY KEY(tenant_id,request_id), UNIQUE(tenant_id,challenge_id),
      FOREIGN KEY(tenant_id,request_id) REFERENCES inv.single_requests,
      FOREIGN KEY(tenant_id,challenge_id) REFERENCES inv.single_challenges,
      CHECK(num_nonnulls(challenge_id,auth_time,amr)=CASE WHEN decision='approve' THEN 3 ELSE 0 END)
    );
    CREATE TABLE inv.single_uses (
      tenant_id uuid NOT NULL, request_id uuid NOT NULL, kind text NOT NULL, ref text NOT NULL,
      use_ref text NOT NULL CHECK(length(use_ref) BETWEEN 1 AND 100), approval_mode_version bigint NOT NULL,
      used_at timestamptz NOT NULL, used_xid xid8 NOT NULL DEFAULT pg_current_xact_id(),
      PRIMARY KEY(tenant_id,request_id), UNIQUE(tenant_id,kind,ref),
      FOREIGN KEY(tenant_id,request_id) REFERENCES inv.single_decisions
    );
    CREATE TABLE inv.single_document_works (
      tenant_id uuid NOT NULL, request_id uuid NOT NULL, work_table text NOT NULL,
      recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
      PRIMARY KEY(tenant_id,request_id),
      FOREIGN KEY(tenant_id,request_id) REFERENCES inv.single_uses
    );
    CREATE TABLE inv.containment_suggestions (
      tenant_id uuid NOT NULL REFERENCES inv.tenants, suggestion_id uuid NOT NULL,
      requester text NOT NULL CHECK(length(requester) BETWEEN 1 AND 200),
      operation text NOT NULL CHECK(operation IN ('kill','drain','quarantine')), node_id text,
      reason_code text NOT NULL CHECK(reason_code IN ('maintenance','incident','operator_request')),
      created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
      PRIMARY KEY(tenant_id,suggestion_id),
      FOREIGN KEY(tenant_id,node_id) REFERENCES inv.nodes,
      CHECK((operation='kill')=(node_id IS NULL))
    );
    CREATE TABLE inv.admission_closures (
      tenant_id uuid NOT NULL REFERENCES inv.tenants, closure_id uuid NOT NULL,
      gate_version bigint NOT NULL, reason text NOT NULL CHECK(length(btrim(reason)) BETWEEN 1 AND 300),
      closed_by text NOT NULL CHECK(length(closed_by) BETWEEN 1 AND 200),
      closed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
      PRIMARY KEY(tenant_id,closure_id)
    );
    CREATE TABLE inv.bootstrap_closures (
      tenant_id uuid PRIMARY KEY REFERENCES inv.tenants,
      plan_sha256 text NOT NULL CHECK(plan_sha256 {HEX}), ledger_sha256 text NOT NULL CHECK(ledger_sha256 {HEX}),
      closed_by text NOT NULL CHECK(length(closed_by) BETWEEN 1 AND 200),
      closed_at timestamptz NOT NULL DEFAULT clock_timestamp()
    );
    """)
    for table in PINNED:
        # The default only fills the rows that already exist. A new row that omits the
        # columns gets NULL and the stamp trigger fills in the current, locked values.
        op.execute(f"""
        ALTER TABLE inv.{table}
          ADD COLUMN approval_mode text NOT NULL DEFAULT 'independent-two'
            CONSTRAINT {table}_mode CHECK(approval_mode IN ('independent-two','single-operator')),
          ADD COLUMN approval_mode_version bigint NOT NULL DEFAULT 0
            CONSTRAINT {table}_mode_version CHECK(approval_mode_version>=0);
        ALTER TABLE inv.{table} ALTER COLUMN approval_mode DROP DEFAULT,
          ALTER COLUMN approval_mode_version DROP DEFAULT;
        """)
    op.execute("""
    ALTER TABLE inv.containment_approvals ADD COLUMN suggestion_id uuid,
      ADD CONSTRAINT containment_suggestion FOREIGN KEY(tenant_id,suggestion_id)
        REFERENCES inv.containment_suggestions;
    DO $expiry$ DECLARE c text; n integer; BEGIN
      SELECT count(*),min(conname) INTO n,c FROM pg_constraint
        WHERE conrelid='inv.containment_approvals'::regclass AND contype='c'
          AND pg_get_constraintdef(oid) LIKE '%expires_at%';
      IF n<>1 THEN RAISE EXCEPTION 'unexpected containment expiry rule'; END IF;
      EXECUTE format('ALTER TABLE inv.containment_approvals DROP CONSTRAINT %I',c);
    END $expiry$;
    ALTER TABLE inv.containment_approvals ADD CONSTRAINT containment_approvals_expiry CHECK(
      expires_at>created_at AND expires_at<=created_at+CASE
        WHEN approval_mode='single-operator' AND operation IN ('clear','resume') THEN interval '20 minutes'
        ELSE interval '5 minutes' END);
    """)
    for table in TABLES:
        op.execute(f"""
        ALTER TABLE inv.{table} ENABLE ROW LEVEL SECURITY;
        ALTER TABLE inv.{table} FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON inv.{table} USING ({TENANT}) WITH CHECK ({TENANT});
        REVOKE ALL ON inv.{table} FROM PUBLIC, inv_kernel, inv_app;
        GRANT SELECT ON inv.{table} TO inv_kernel, {OWNER};
        """)
    op.execute(f"""
    GRANT INSERT ON inv.single_documents, inv.single_requests, inv.single_challenges, inv.single_decisions,
      inv.single_uses, inv.single_document_works, inv.containment_suggestions, inv.login_measurements TO {OWNER};
    GRANT UPDATE(state,closed_at) ON inv.single_challenges TO {OWNER};
    GRANT UPDATE(auth_time,amr,passed,result_sha256,finished_at) ON inv.login_measurements TO {OWNER};
    GRANT SELECT(approval_mode) ON inv.approval_requests TO {LINEAGE_OWNER};
    GRANT SELECT(tenant_id,request_id,kind,ref,use_ref) ON inv.single_uses TO {LINEAGE_OWNER};
    GRANT SELECT(tenant_id,request_id,decision) ON inv.single_decisions TO {LINEAGE_OWNER};
    """)


DEFINER = "LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp"
INVOKER = "LANGUAGE plpgsql SECURITY INVOKER SET search_path=pg_catalog,pg_temp"


def create_functions():
    op.execute(f"""
    CREATE FUNCTION inv.require_approval_tenant(p_tenant uuid) RETURNS void {INVOKER} AS $fn$
    BEGIN
      IF p_tenant IS NULL OR p_tenant IS DISTINCT FROM nullif(current_setting('inv.tenant_id',true),'')::uuid THEN
        RAISE EXCEPTION 'approval tenant differs' USING ERRCODE='SA084';
      END IF;
    END $fn$;

    CREATE FUNCTION inv.lock_approval_mode(p_tenant uuid)
    RETURNS TABLE(mode text, version bigint, operator_person_id uuid, operator_subject text,
                  operator_client_id text, receipt_spki text, db_now timestamptz) {DEFINER} AS $fn$
    DECLARE c inv.approval_mode_changes%ROWTYPE; n bigint;
    BEGIN
      PERFORM inv.require_approval_tenant(p_tenant);
      SELECT t.approval_mode,t.approval_mode_version INTO mode,version
        FROM inv.tenant_controls t WHERE t.tenant_id=p_tenant FOR SHARE;
      IF NOT FOUND THEN RAISE EXCEPTION 'approval mode unavailable' USING ERRCODE='SA085'; END IF;
      -- Only after the lock: the history row that explains the current value.
      SELECT count(*) INTO n FROM inv.approval_mode_changes h WHERE h.tenant_id=p_tenant;
      SELECT h.* INTO c FROM inv.approval_mode_changes h WHERE h.tenant_id=p_tenant ORDER BY h.version DESC LIMIT 1;
      IF n<>version OR (version=0 AND mode<>'independent-two')
         OR (version>0 AND (c.version,c.mode) IS DISTINCT FROM (version,mode)) THEN
        RAISE EXCEPTION 'approval mode history is broken' USING ERRCODE='SA085';
      END IF;
      operator_person_id:=c.operator_person_id; operator_subject:=c.operator_subject;
      operator_client_id:=c.operator_client_id; receipt_spki:=c.receipt_spki; db_now:=clock_timestamp();
      RETURN NEXT;
    END $fn$;

    -- Only 0082 creates the project and its initial owner together. Never infer creation on upgrade.
    CREATE FUNCTION inv.grant_new_project_operator() RETURNS trigger {DEFINER} AS $fn$
    DECLARE m record;
    BEGIN
      PERFORM set_config('inv.new_project_approval','',true);
      NEW.created_as_owner:=true;
      SELECT * INTO STRICT m FROM inv.lock_approval_mode(NEW.tenant_id);
      IF m.mode='single-operator' AND NEW.subject_id=m.operator_subject
         AND NEW.enabled AND NEW.can_request AND NOT NEW.can_approve THEN
        -- Do not wait behind an installer that may itself be waiting for this actor.
        IF NOT pg_try_advisory_xact_lock_shared(hashtextextended(NEW.tenant_id::text,88)) THEN
          RAISE EXCEPTION 'operator grant changing' USING ERRCODE='55P03';
        END IF;
        IF EXISTS (
          SELECT FROM inv.operator_grants g
          JOIN inv.business_subjects b USING(tenant_id,subject_id)
          JOIN public.users u USING(tenant_id,user_id)
          JOIN public.project_members p USING(tenant_id,user_id)
          WHERE g.tenant_id=NEW.tenant_id AND g.subject_id=NEW.subject_id
            AND g.enabled AND g.can_approve AND g.person_id=m.operator_person_id
            AND b.enabled AND b.user_id=current_setting('inv.user_id',true) AND u.status='active'
            AND p.project_id=NEW.project_id AND p.role_code='owner'
        ) THEN
          NEW.can_approve:=true;
          NEW.single_approval_version:=m.version;
          PERFORM set_config('inv.new_project_approval',NEW.project_id,true);
        END IF;
      END IF;
      RETURN NEW;
    END $fn$;
    CREATE TRIGGER grant_new_project_operator BEFORE INSERT ON inv.project_grants
      FOR EACH ROW WHEN (current_user='inv_project_link_owner')
      EXECUTE FUNCTION inv.grant_new_project_operator();

    -- The same permissions two-person approval reads, for the designated operator, right now.
    CREATE FUNCTION inv.single_operator_permitted(p_tenant uuid,p_kind text,p_action text,p_project text,
                                                  p_subject text,p_person uuid) RETURNS boolean {DEFINER} AS $fn$
    DECLARE g inv.operator_grants%ROWTYPE; linked boolean;
    BEGIN
      SELECT o.* INTO g FROM inv.operator_grants o WHERE o.tenant_id=p_tenant AND o.subject_id=p_subject;
      IF NOT FOUND OR NOT g.enabled OR g.person_id IS DISTINCT FROM p_person THEN RETURN false; END IF;
      IF p_kind='document' THEN RETURN g.can_approve; END IF;
      IF p_kind='containment' THEN
        RETURN CASE WHEN p_action IN ('kill','drain','quarantine') THEN g.can_contain
                    WHEN p_action IN ('clear','resume') THEN g.can_approve AND g.can_resume ELSE false END;
      END IF;
      IF p_kind NOT IN ('run','git') OR (p_kind='git' AND NOT g.can_approve) THEN RETURN false; END IF;
      IF NOT EXISTS (SELECT FROM inv.project_grants p WHERE p.tenant_id=p_tenant AND p.project_id=p_project
                     AND p.subject_id=p_subject AND p.enabled AND p.can_approve) THEN RETURN false; END IF;
      SELECT b.enabled INTO linked FROM inv.business_projects b WHERE b.tenant_id=p_tenant AND b.project_id=p_project;
      IF NOT FOUND THEN RETURN true; END IF;
      RETURN linked AND EXISTS (
        SELECT FROM inv.business_subjects s
        JOIN public.projects p ON p.tenant_id=s.tenant_id AND p.project_id=p_project AND p.status='active'
        JOIN public.users u ON u.tenant_id=s.tenant_id AND u.user_id=s.user_id AND u.status='active'
        JOIN public.project_members m ON m.tenant_id=s.tenant_id AND m.project_id=p.project_id AND m.user_id=s.user_id
        WHERE s.tenant_id=p_tenant AND s.subject_id=p_subject AND s.enabled AND m.role_code IN ('owner','approver'));
    END $fn$;

    CREATE FUNCTION inv.open_single_request(p_tenant uuid,p_kind text,p_ref text)
    RETURNS TABLE(request_id uuid,risk text,digest text,not_before timestamptz,expires_at timestamptz) {DEFINER} AS $fn$
    DECLARE m record; r inv.single_requests%ROWTYPE; row_mode text; row_version bigint; row_state text;
    BEGIN
      SELECT * INTO STRICT m FROM inv.lock_approval_mode(p_tenant);
      IF m.mode<>'single-operator' THEN RAISE EXCEPTION 'two independent approvals are required' USING ERRCODE='SA083'; END IF;
      IF p_kind='run' THEN
        SELECT 'run',a.action_digest,a.requester_id,a.expires_at,a.project_id,a.approval_mode,a.approval_mode_version,a.status
          INTO r.action,r.digest,r.requester,r.expires_at,r.project_id,row_mode,row_version,row_state
          FROM inv.approval_requests a WHERE a.tenant_id=p_tenant AND a.approval_id=p_ref;
      ELSIF p_kind='containment' THEN
        SELECT a.operation,a.content_digest,a.requester_id,a.expires_at,NULL,a.approval_mode,a.approval_mode_version,a.status
          INTO r.action,r.digest,r.requester,r.expires_at,r.project_id,row_mode,row_version,row_state
          FROM inv.containment_approvals a WHERE a.tenant_id=p_tenant AND a.approval_id::text=p_ref;
      ELSIF p_kind='git' THEN
        SELECT 'git',a.content_digest,a.requester_id,a.expires_at,a.project_id,a.approval_mode,a.approval_mode_version,a.phase
          INTO r.action,r.digest,r.requester,r.expires_at,r.project_id,row_mode,row_version,row_state
          FROM inv.git_operations a WHERE a.tenant_id=p_tenant AND a.operation_id::text=p_ref;
      END IF;
      IF row_mode IS NULL OR row_state<>'pending' THEN
        RAISE EXCEPTION 'single approval target unavailable' USING ERRCODE='SA084';
      END IF;
      IF (row_mode,row_version) IS DISTINCT FROM (m.mode,m.version) THEN
        RAISE EXCEPTION 'approval mode changed' USING ERRCODE='SA083';
      END IF;
      r.risk:=CASE WHEN p_kind IN ('run','git') THEN 'normal'
                   WHEN r.action IN ('kill','drain','quarantine') THEN 'protective'
                   WHEN r.action IN ('clear','resume') THEN 'high' END;
      IF r.risk IS NULL THEN RAISE EXCEPTION 'unknown action' USING ERRCODE='SA084'; END IF;
      r.created_at:=clock_timestamp();
      r.not_before:=r.created_at+CASE r.risk WHEN 'normal' THEN interval '60 seconds'
                                             WHEN 'high' THEN interval '10 minutes' ELSE interval '0' END;
      IF r.expires_at<=r.not_before OR (r.risk='normal' AND r.expires_at<r.not_before+interval '120 seconds') THEN
        RAISE EXCEPTION 'too little time remains after the wait' USING ERRCODE='SA084';
      END IF;
      INSERT INTO inv.single_requests VALUES(p_tenant,gen_random_uuid(),p_kind,p_ref,r.project_id,r.action,r.risk,
        r.digest,m.version,r.requester,m.operator_person_id,m.operator_subject,m.operator_client_id,
        r.created_at,r.not_before,r.expires_at) ON CONFLICT ON CONSTRAINT single_requests_tenant_id_kind_ref_key DO NOTHING;
      RETURN QUERY SELECT q.request_id,q.risk,q.digest,q.not_before,q.expires_at FROM inv.single_requests q
        WHERE q.tenant_id=p_tenant AND q.kind=p_kind AND q.ref=p_ref;
    END $fn$;

    CREATE FUNCTION inv.issue_single_challenge(p_tenant uuid,p_request uuid,p_subject text,p_client text,p_nonce_hash text)
    RETURNS TABLE(challenge_id uuid,issued_at timestamptz,expires_at timestamptz) {DEFINER} AS $fn$
    DECLARE m record; r inv.single_requests%ROWTYPE; t timestamptz;
    BEGIN
      SELECT * INTO STRICT m FROM inv.lock_approval_mode(p_tenant);
      SELECT q.* INTO r FROM inv.single_requests q WHERE q.tenant_id=p_tenant AND q.request_id=p_request;
      IF NOT FOUND OR r.risk='protective' OR p_nonce_hash IS NULL OR p_nonce_hash !~ '^[0-9a-f]{{64}}$'
         OR (r.operator_subject,r.operator_client_id) IS DISTINCT FROM (p_subject,p_client) THEN
        RAISE EXCEPTION 'single approval challenge refused' USING ERRCODE='SA084';
      END IF;
      IF m.mode<>'single-operator' OR m.version<>r.approval_mode_version THEN
        RAISE EXCEPTION 'approval mode changed' USING ERRCODE='SA083';
      END IF;
      PERFORM pg_advisory_xact_lock(hashtextextended('single-challenge:'||p_tenant::text||':'||p_subject,0));
      t:=clock_timestamp();
      IF t<r.not_before THEN RAISE EXCEPTION 'the waiting time has not passed' USING ERRCODE='SA081'; END IF;
      IF t>=r.expires_at OR EXISTS (SELECT FROM inv.single_decisions d WHERE d.tenant_id=p_tenant AND d.request_id=p_request)
         OR NOT inv.single_operator_permitted(p_tenant,r.kind,r.action,r.project_id,r.operator_subject,r.operator_person_id) THEN
        RAISE EXCEPTION 'single approval challenge refused' USING ERRCODE='SA084';
      END IF;
      UPDATE inv.single_challenges c SET state='replaced',closed_at=t
        WHERE c.tenant_id=p_tenant AND c.operator_subject=p_subject AND c.state='open';
      challenge_id:=gen_random_uuid(); issued_at:=t; expires_at:=least(t+interval '5 minutes',r.expires_at);
      INSERT INTO inv.single_challenges VALUES(p_tenant,challenge_id,p_request,p_subject,p_client,m.version,r.digest,
        p_nonce_hash,issued_at,expires_at,'open',NULL);
      RETURN NEXT;
    END $fn$;

    CREATE FUNCTION inv.decide_single_request(p_tenant uuid,p_request uuid,p_decision text,p_digest text,p_subject text,
      p_client text,p_nonce_hash text,p_auth_time timestamptz,p_amr text[])
    RETURNS TABLE(decision text,decided_at timestamptz,risk text,self_requested boolean) {DEFINER} AS $fn$
    DECLARE m record; r inv.single_requests%ROWTYPE; c inv.single_challenges%ROWTYPE; t timestamptz;
    BEGIN
      SELECT * INTO STRICT m FROM inv.lock_approval_mode(p_tenant);
      SELECT q.* INTO r FROM inv.single_requests q WHERE q.tenant_id=p_tenant AND q.request_id=p_request;
      IF NOT FOUND OR r.operator_subject IS DISTINCT FROM p_subject OR r.digest IS DISTINCT FROM p_digest
         OR p_decision IS NULL OR p_decision NOT IN ('approve','reject','protective')
         OR (p_decision<>'reject' AND (p_decision='protective')<>(r.risk='protective'))
         OR (p_decision<>'approve' AND num_nonnulls(p_client,p_nonce_hash,p_auth_time,p_amr)<>0) THEN
        RAISE EXCEPTION 'single approval decision refused' USING ERRCODE='SA084';
      END IF;
      IF m.mode<>'single-operator' OR m.version<>r.approval_mode_version THEN
        RAISE EXCEPTION 'approval mode changed' USING ERRCODE='SA083';
      END IF;
      IF p_decision='approve' THEN
        SELECT q.* INTO c FROM inv.single_challenges q WHERE q.tenant_id=p_tenant AND q.nonce_hash=p_nonce_hash FOR UPDATE;
      END IF;
      t:=clock_timestamp();
      IF t>=r.expires_at OR EXISTS (SELECT FROM inv.single_decisions d WHERE d.tenant_id=p_tenant AND d.request_id=p_request)
         OR (p_decision='reject' AND NOT EXISTS (SELECT FROM inv.operator_grants g WHERE g.tenant_id=p_tenant
             AND g.subject_id=p_subject AND g.enabled AND g.person_id=r.operator_person_id))
         OR (p_decision<>'reject' AND NOT inv.single_operator_permitted(p_tenant,r.kind,r.action,r.project_id,
             r.operator_subject,r.operator_person_id)) THEN
        RAISE EXCEPTION 'single approval decision refused' USING ERRCODE='SA084';
      END IF;
      IF p_decision='approve' THEN
        -- The verified token must carry this request's own nonce, from a login begun after it was issued.
        IF c.challenge_id IS NULL OR c.state<>'open' OR t>=c.expires_at
           OR (c.request_id,c.operator_subject,c.operator_client_id,c.approval_mode_version,c.digest)
              IS DISTINCT FROM (p_request,p_subject,p_client,m.version,r.digest)
           OR (p_auth_time>c.issued_at AND p_auth_time<=t AND t-p_auth_time<=interval '300 seconds') IS NOT TRUE
           OR (p_amr @> ARRAY['pwd','otp']) IS NOT TRUE THEN
          RAISE EXCEPTION 'a new approval login is required' USING ERRCODE='SA082';
        END IF;
        UPDATE inv.single_challenges q SET state='used',closed_at=t
          WHERE q.tenant_id=p_tenant AND q.challenge_id=c.challenge_id;
      END IF;
      decision:=p_decision; decided_at:=t; risk:=r.risk;
      self_requested:=r.requester IN (r.operator_subject,r.operator_person_id::text);
      INSERT INTO inv.single_decisions VALUES(p_tenant,p_request,p_decision,r.operator_person_id,r.operator_subject,
        self_requested,t,c.challenge_id,p_auth_time,p_amr);
      RETURN NEXT;
    END $fn$;

    -- Never granted: only the triggers below and the document function reach it.
    CREATE FUNCTION inv.consume_single(p_tenant uuid,p_kind text,p_ref text,p_use_ref text)
    RETURNS inv.single_uses {DEFINER} AS $fn$
    DECLARE m record; r inv.single_requests%ROWTYPE; d inv.single_decisions%ROWTYPE; u inv.single_uses%ROWTYPE; t timestamptz;
    BEGIN
      SELECT * INTO STRICT m FROM inv.lock_approval_mode(p_tenant);
      SELECT q.* INTO r FROM inv.single_requests q WHERE q.tenant_id=p_tenant AND q.kind=p_kind AND q.ref=p_ref;
      IF NOT FOUND THEN RAISE EXCEPTION 'single approval missing' USING ERRCODE='SA084'; END IF;
      IF m.mode<>'single-operator' OR m.version<>r.approval_mode_version THEN
        RAISE EXCEPTION 'approval mode changed' USING ERRCODE='SA083';
      END IF;
      SELECT q.* INTO d FROM inv.single_decisions q WHERE q.tenant_id=p_tenant AND q.request_id=r.request_id;
      t:=clock_timestamp();
      IF NOT FOUND OR d.decision='reject' OR t>=r.expires_at
         OR NOT inv.single_operator_permitted(p_tenant,r.kind,r.action,r.project_id,r.operator_subject,r.operator_person_id) THEN
        RAISE EXCEPTION 'current single approval missing' USING ERRCODE='SA084';
      END IF;
      INSERT INTO inv.single_uses(tenant_id,request_id,kind,ref,use_ref,approval_mode_version,used_at)
        VALUES(p_tenant,r.request_id,p_kind,p_ref,p_use_ref,m.version,t) ON CONFLICT DO NOTHING RETURNING * INTO u;
      IF u.request_id IS NULL THEN RAISE EXCEPTION 'single approval already used' USING ERRCODE='SA084'; END IF;
      RETURN u;
    END $fn$;

    CREATE FUNCTION inv.single_use_proof(p_tenant uuid,p_kind text,p_ref text)
    RETURNS TABLE(request_id uuid,action text,digest text,approval_mode_version bigint,requester text,
      operator_person_id uuid,operator_subject text,decision text,decided_at timestamptz,use_ref text,
      used_at timestamptz,used_now boolean) {DEFINER} AS $fn$
    BEGIN
      PERFORM inv.require_approval_tenant(p_tenant);
      RETURN QUERY SELECT r.request_id,r.action,r.digest,u.approval_mode_version,r.requester,d.operator_person_id,
          d.operator_subject,d.decision,d.decided_at,u.use_ref,u.used_at,
          u.used_xid IS NOT DISTINCT FROM pg_current_xact_id_if_assigned()
        FROM inv.single_uses u JOIN inv.single_requests r USING(tenant_id,request_id)
        JOIN inv.single_decisions d USING(tenant_id,request_id)
        WHERE u.tenant_id=p_tenant AND u.kind=p_kind AND u.ref=p_ref;
    END $fn$;
    """)
    op.execute(f"""
    CREATE FUNCTION inv.register_single_document(p_tenant uuid,p_purpose text,p_operation uuid,p_document bytea)
    RETURNS TABLE(document_id uuid,request_id uuid,sha256 text,approval_mode_version bigint,
                  not_before timestamptz,expires_at timestamptz) {DEFINER} AS $fn$
    DECLARE m record; d jsonb; t timestamptz; who text;
    BEGIN
      SELECT * INTO STRICT m FROM inv.lock_approval_mode(p_tenant);
      IF m.mode<>'single-operator' THEN RAISE EXCEPTION 'two independent approvals are required' USING ERRCODE='SA083'; END IF;
      d:=convert_from(p_document,'UTF8')::jsonb;
      IF (d->>'tenant'=p_tenant::text AND d->>'approvalMode'='single-operator'
          AND jsonb_typeof(d->'approvalModeVersion')='number'
          AND p_operation::text=d->>(CASE WHEN p_purpose IN ('node-departure','node-withdrawal')
                                          THEN 'authorization' ELSE 'operation' END)) IS NOT TRUE THEN
        RAISE EXCEPTION 'single approval document differs' USING ERRCODE='SA084';
      END IF;
      -- As text from json, because jsonb would take 1.0 or 1e0 for the integer the tools require.
      IF convert_from(p_document,'UTF8')::json->>'approvalModeVersion' IS DISTINCT FROM m.version::text THEN
        RAISE EXCEPTION 'approval mode changed' USING ERRCODE='SA083';
      END IF;
      t:=clock_timestamp(); who:=coalesce(d->>'requester',session_user);
      not_before:=t+interval '10 minutes'; expires_at:=least(t+interval '4 hours',(d->>'expires')::timestamptz);
      IF expires_at<=not_before THEN RAISE EXCEPTION 'too little time remains after the wait' USING ERRCODE='SA084'; END IF;
      document_id:=gen_random_uuid(); request_id:=gen_random_uuid(); approval_mode_version:=m.version;
      sha256:=encode(pg_catalog.sha256(p_document),'hex');
      INSERT INTO inv.single_documents VALUES(p_tenant,document_id,p_purpose,p_operation,p_document,sha256,who,m.version,t,expires_at);
      INSERT INTO inv.single_requests VALUES(p_tenant,request_id,'document',p_purpose||'/'||p_operation::text,NULL,
        p_purpose,'high',sha256,m.version,who,m.operator_person_id,m.operator_subject,m.operator_client_id,t,not_before,expires_at);
      RETURN NEXT;
    END $fn$;

    CREATE FUNCTION inv.consume_single_document(p_tenant uuid,p_purpose text,p_operation uuid,p_sha256 text,p_use_ref text)
    RETURNS TABLE(request_id uuid,approval_mode_version bigint,operator_person_id uuid,decided_at timestamptz,
                  used_at timestamptz) {DEFINER} AS $fn$
    DECLARE u inv.single_uses;
    BEGIN
      PERFORM inv.require_approval_tenant(p_tenant);
      IF NOT EXISTS (SELECT FROM inv.single_documents d WHERE d.tenant_id=p_tenant AND d.purpose=p_purpose
                     AND d.operation=p_operation AND d.sha256=p_sha256) THEN
        RAISE EXCEPTION 'single approval document differs' USING ERRCODE='SA084';
      END IF;
      -- A plan has no work row to check later, so a wrong reference would spend it for nothing.
      IF p_use_ref IS DISTINCT FROM (CASE WHEN p_purpose='leaf-issuance' THEN p_sha256 ELSE p_operation::text END) THEN
        RAISE EXCEPTION 'single approval use differs' USING ERRCODE='SA084';
      END IF;
      u:=inv.consume_single(p_tenant,'document',p_purpose||'/'||p_operation::text,p_use_ref);
      RETURN QUERY SELECT u.request_id,u.approval_mode_version,d.operator_person_id,d.decided_at,u.used_at
        FROM inv.single_decisions d WHERE d.tenant_id=p_tenant AND d.request_id=u.request_id;
    END $fn$;

    CREATE FUNCTION inv.start_login_measurement(p_tenant uuid,p_subject text,p_client text,p_nonce_hash text)
    RETURNS TABLE(measurement_id uuid,issued_at timestamptz,expires_at timestamptz) {DEFINER} AS $fn$
    DECLARE person uuid;
    BEGIN
      PERFORM inv.require_approval_tenant(p_tenant);
      SELECT g.person_id INTO person FROM inv.operator_grants g WHERE g.tenant_id=p_tenant AND g.subject_id=p_subject
        AND g.enabled AND g.can_approve;
      IF person IS NULL THEN RAISE EXCEPTION 'login measurement refused' USING ERRCODE='SA084'; END IF;
      measurement_id:=gen_random_uuid(); issued_at:=clock_timestamp(); expires_at:=issued_at+interval '5 minutes';
      INSERT INTO inv.login_measurements VALUES(p_tenant,measurement_id,person,p_subject,p_client,p_nonce_hash,issued_at,expires_at);
      RETURN NEXT;
    END $fn$;

    CREATE FUNCTION inv.finish_login_measurement(p_tenant uuid,p_measurement uuid,p_subject text,p_client text,
      p_nonce_hash text,p_auth_time timestamptz,p_amr text[])
    RETURNS TABLE(passed boolean,result_sha256 text,finished_at timestamptz) {DEFINER} AS $fn$
    DECLARE r inv.login_measurements%ROWTYPE;
    BEGIN
      PERFORM inv.require_approval_tenant(p_tenant);
      SELECT q.* INTO r FROM inv.login_measurements q WHERE q.tenant_id=p_tenant AND q.measurement_id=p_measurement FOR UPDATE;
      finished_at:=clock_timestamp();
      IF r.measurement_id IS NULL OR r.finished_at IS NOT NULL OR finished_at>=r.expires_at
         OR (r.operator_subject,r.operator_client_id,r.nonce_hash) IS DISTINCT FROM (p_subject,p_client,p_nonce_hash) THEN
        RAISE EXCEPTION 'login measurement refused' USING ERRCODE='SA084';
      END IF;
      passed:=coalesce(p_auth_time>r.issued_at AND p_auth_time<=finished_at
        AND finished_at-p_auth_time<=interval '300 seconds' AND p_amr @> ARRAY['pwd','otp'],false);
      result_sha256:=encode(sha256(convert_to(jsonb_build_object('tenant',p_tenant,'measurement',p_measurement,
        'person',r.operator_person_id,'subject',p_subject,'client',p_client,'authTime',extract(epoch FROM p_auth_time),
        'amr',to_jsonb(p_amr),'passed',passed,'finishedAt',extract(epoch FROM finished_at))::text,'UTF8')),'hex');
      UPDATE inv.login_measurements q SET auth_time=p_auth_time,amr=p_amr,
          passed=finish_login_measurement.passed,result_sha256=finish_login_measurement.result_sha256,
          finished_at=finish_login_measurement.finished_at
        WHERE q.tenant_id=p_tenant AND q.measurement_id=p_measurement;
      RETURN NEXT;
    END $fn$;

    CREATE FUNCTION inv.suggest_containment(p_tenant uuid,p_suggestion uuid,p_requester text,p_operation text,p_node text,p_reason text)
    RETURNS TABLE(suggestion_id uuid,created_at timestamptz) {DEFINER} AS $fn$
    DECLARE s inv.containment_suggestions%ROWTYPE;
    BEGIN
      PERFORM inv.require_approval_tenant(p_tenant);
      IF NOT EXISTS (SELECT FROM inv.project_grants g WHERE g.tenant_id=p_tenant AND g.subject_id=p_requester
                     AND g.enabled AND g.can_request)
         AND NOT EXISTS (SELECT FROM inv.operator_grants g WHERE g.tenant_id=p_tenant AND g.subject_id=p_requester AND g.enabled) THEN
        RAISE EXCEPTION 'containment suggestion refused' USING ERRCODE='SA084';
      END IF;
      INSERT INTO inv.containment_suggestions(tenant_id,suggestion_id,requester,operation,node_id,reason_code)
        VALUES(p_tenant,p_suggestion,p_requester,p_operation,p_node,p_reason)
        ON CONFLICT ON CONSTRAINT containment_suggestions_pkey DO NOTHING;
      SELECT q.* INTO STRICT s FROM inv.containment_suggestions q WHERE q.tenant_id=p_tenant AND q.suggestion_id=p_suggestion;
      IF (s.requester,s.operation,s.node_id,s.reason_code) IS DISTINCT FROM (p_requester,p_operation,p_node,p_reason) THEN
        RAISE EXCEPTION 'containment suggestion differs' USING ERRCODE='SA084';
      END IF;
      suggestion_id:=s.suggestion_id; created_at:=s.created_at; RETURN NEXT;
    END $fn$;
    """)


def create_triggers():
    # A trigger already knows its row's tenant. It reads that tenant's rows whether or not the
    # session named it, and puts the session's value back. Row security still checks the row.
    op.execute(f"""
    CREATE FUNCTION inv.stamp_approval_mode() RETURNS trigger {DEFINER} AS $fn$
    DECLARE m record; before text := coalesce(current_setting('inv.tenant_id',true),''); row_data jsonb := to_jsonb(NEW);
    BEGIN
      PERFORM set_config('inv.tenant_id',NEW.tenant_id::text,true);
      SELECT * INTO STRICT m FROM inv.lock_approval_mode(NEW.tenant_id);
      PERFORM set_config('inv.tenant_id',before,true);
      IF (coalesce(NEW.approval_mode,m.mode),coalesce(NEW.approval_mode_version,m.version))
         IS DISTINCT FROM (m.mode,m.version) THEN
        RAISE EXCEPTION 'approval mode changed' USING ERRCODE='SA083';
      END IF;
      NEW.approval_mode:=m.mode; NEW.approval_mode_version:=m.version;
      IF m.mode='single-operator' AND (coalesce(row_data->>'status',row_data->>'phase')<>'pending'
         OR (TG_TABLE_NAME='approval_requests' AND row_data->>'required_approvals'<>'1')) THEN
        RAISE EXCEPTION 'a single approval starts pending' USING ERRCODE='SA084';
      END IF;
      RETURN NEW;
    END $fn$;

    CREATE FUNCTION inv.enforce_approval_mode() RETURNS trigger {DEFINER} AS $fn$
    DECLARE m record; before text := coalesce(current_setting('inv.tenant_id',true),'');
      was jsonb := to_jsonb(OLD); now_is jsonb := to_jsonb(NEW); old_state text; new_state text;
      row_kind text; row_ref text; used text; consuming boolean; needed text[];
    BEGIN
      old_state:=coalesce(was->>'status',was->>'phase'); new_state:=coalesce(now_is->>'status',now_is->>'phase');
      IF new_state=old_state THEN RETURN NEW; END IF;
      consuming:=new_state IN ('dispatched','consumed') OR (old_state='pending' AND new_state='completed');
      IF NOT consuming AND NOT (new_state='approved'
           OR (new_state='rejected' AND NEW.approval_mode='single-operator')) THEN RETURN NEW; END IF;
      PERFORM set_config('inv.tenant_id',NEW.tenant_id::text,true);
      IF new_state<>'rejected' THEN
        SELECT * INTO STRICT m FROM inv.lock_approval_mode(NEW.tenant_id);
        IF (m.mode,m.version) IS DISTINCT FROM (NEW.approval_mode,NEW.approval_mode_version) THEN
          RAISE EXCEPTION 'approval mode changed' USING ERRCODE='SA083';
        END IF;
      END IF;
      IF NEW.approval_mode='single-operator' THEN
        IF TG_TABLE_NAME='approval_requests' THEN
          row_kind:='run'; row_ref:=now_is->>'approval_id';
          SELECT d.command_id::text INTO used FROM inv.approval_dispatches d
            WHERE d.tenant_id=NEW.tenant_id AND d.approval_id=row_ref;
        ELSIF TG_TABLE_NAME='containment_approvals' THEN
          row_kind:='containment'; row_ref:=now_is->>'approval_id'; used:=now_is->>'consumed_request_id';
        ELSE row_kind:='git'; row_ref:=now_is->>'operation_id'; used:=row_ref; END IF;
        IF consuming THEN
          PERFORM inv.consume_single(NEW.tenant_id,row_kind,row_ref,used);
        ELSE
          needed:=CASE new_state WHEN 'approved' THEN ARRAY['approve','protective'] ELSE ARRAY['reject'] END;
          IF NOT EXISTS (SELECT FROM inv.single_requests r JOIN inv.single_decisions d USING(tenant_id,request_id)
             WHERE r.tenant_id=NEW.tenant_id AND r.kind=row_kind AND r.ref=row_ref AND d.decision=ANY(needed)) THEN
            RAISE EXCEPTION 'single approval decision missing' USING ERRCODE='SA084';
          END IF;
        END IF;
      END IF;
      PERFORM set_config('inv.tenant_id',before,true);
      RETURN NEW;
    END $fn$;

    CREATE FUNCTION inv.refuse_single_vote() RETURNS trigger {DEFINER} AS $fn$
    DECLARE before text := coalesce(current_setting('inv.tenant_id',true),''); found_mode text; v jsonb := to_jsonb(NEW);
    BEGIN
      PERFORM set_config('inv.tenant_id',NEW.tenant_id::text,true);
      IF TG_TABLE_NAME='approval_votes' THEN
        SELECT a.approval_mode INTO found_mode FROM inv.approval_requests a
          WHERE a.tenant_id=NEW.tenant_id AND a.approval_id=v->>'approval_id';
      ELSIF TG_TABLE_NAME='containment_votes' THEN
        SELECT a.approval_mode INTO found_mode FROM inv.containment_approvals a
          WHERE a.tenant_id=NEW.tenant_id AND a.approval_id=(v->>'approval_id')::uuid;
      ELSE
        SELECT a.approval_mode INTO found_mode FROM inv.git_operations a
          WHERE a.tenant_id=NEW.tenant_id AND a.operation_id=(v->>'operation_id')::uuid;
      END IF;
      PERFORM set_config('inv.tenant_id',before,true);
      IF found_mode='single-operator' THEN
        RAISE EXCEPTION 'a single approval takes no votes' USING ERRCODE='SA084';
      END IF;
      RETURN NEW;
    END $fn$;

    CREATE FUNCTION inv.refuse_single_deployment() RETURNS trigger {DEFINER} AS $fn$
    DECLARE m record; before text := coalesce(current_setting('inv.tenant_id',true),'');
    BEGIN
      PERFORM set_config('inv.tenant_id',NEW.tenant_id::text,true);
      SELECT * INTO STRICT m FROM inv.lock_approval_mode(NEW.tenant_id);
      PERFORM set_config('inv.tenant_id',before,true);
      IF m.mode<>'independent-two' THEN
        RAISE EXCEPTION 'model deployment approval needs two independent people' USING ERRCODE='SA084';
      END IF;
      RETURN NEW;
    END $fn$;

    -- Offering a folder needs two other people. Reading and withdrawing one stay as they are.
    -- The row lock makes a mode change and this statement take turns, whatever was checked earlier.
    CREATE FUNCTION inv.refuse_single_contribution() RETURNS trigger {DEFINER} AS $fn$
    DECLARE m record; before text := coalesce(current_setting('inv.tenant_id',true),''); kernel boolean;
    BEGIN
      PERFORM set_config('inv.tenant_id',NEW.tenant_id::text,true);
      SELECT EXISTS (SELECT FROM inv.tenants t WHERE t.tenant_id=NEW.tenant_id) INTO kernel;
      -- A catalogue-only tenant has no execution kernel, so no mode was ever chosen for it.
      IF kernel THEN
        SELECT * INTO STRICT m FROM inv.lock_approval_mode(NEW.tenant_id);
        IF m.mode<>'independent-two' THEN
          RAISE EXCEPTION 'offering a folder needs two independent people' USING ERRCODE='SA084';
        END IF;
      END IF;
      PERFORM set_config('inv.tenant_id',before,true);
      RETURN NEW;
    END $fn$;

    -- For inv.renewal_departures, and for the transition ledger tables that attach it themselves.
    CREATE FUNCTION inv.require_single_document_use() RETURNS trigger {DEFINER} AS $fn$
    DECLARE m record; d jsonb; u record; v jsonb := to_jsonb(NEW); before text := coalesce(current_setting('inv.tenant_id',true),'');
      t uuid; work uuid; purpose text; sha text;
    BEGIN
      IF TG_TABLE_NAME='fleet_foundings' THEN
        t:=split_part(v->>'scope','/',1)::uuid; work:=(v->>'operation')::uuid; purpose:='founding-'||(v->>'kind');
      ELSIF TG_TABLE_NAME IN ('renewal_departures','membership_withdrawals') THEN
        t:=(v->>'tenant')::uuid; work:=(v->>'authorization_id')::uuid;
        purpose:=CASE TG_TABLE_NAME WHEN 'renewal_departures' THEN 'node-departure' ELSE 'node-withdrawal' END;
      ELSE RAISE EXCEPTION 'unknown approved work' USING ERRCODE='SA084'; END IF;
      d:=convert_from(NEW.approval,'UTF8')::jsonb; sha:=encode(sha256(NEW.approval),'hex');
      PERFORM set_config('inv.tenant_id',t::text,true);
      SELECT * INTO STRICT m FROM inv.lock_approval_mode(t);
      IF m.mode IS DISTINCT FROM coalesce(d->>'approvalMode','independent-two')
         OR ((d ? 'approvalModeVersion' OR m.mode='single-operator')
             AND (jsonb_typeof(d->'approvalModeVersion')='number'
                  AND convert_from(NEW.approval,'UTF8')::json->>'approvalModeVersion'=m.version::text) IS NOT TRUE) THEN
        RAISE EXCEPTION 'approval mode changed' USING ERRCODE='SA083';
      END IF;
      IF m.mode='single-operator' THEN
        SELECT p.* INTO u FROM inv.single_use_proof(t,'document',purpose||'/'||work::text) p;
        IF NOT FOUND OR NOT u.used_now OR u.digest<>sha OR u.use_ref<>work::text
           OR u.approval_mode_version<>m.version OR v->'signatures' IS DISTINCT FROM '{{}}'::jsonb THEN
          RAISE EXCEPTION 'work has no single approval used in this transaction' USING ERRCODE='SA084';
        END IF;
        INSERT INTO inv.single_document_works(tenant_id,request_id,work_table)
          VALUES(t,u.request_id,TG_TABLE_SCHEMA||'.'||TG_TABLE_NAME);
      END IF;
      PERFORM set_config('inv.tenant_id',before,true);
      RETURN NULL;
    END $fn$;

    CREATE FUNCTION inv.require_single_document_work() RETURNS trigger {DEFINER} AS $fn$
    DECLARE before text := coalesce(current_setting('inv.tenant_id',true),''); missing boolean;
    BEGIN
      PERFORM set_config('inv.tenant_id',NEW.tenant_id::text,true);
      missing:=NOT EXISTS (SELECT FROM inv.single_document_works w
                           WHERE w.tenant_id=NEW.tenant_id AND w.request_id=NEW.request_id);
      PERFORM set_config('inv.tenant_id',before,true);
      IF missing THEN RAISE EXCEPTION 'a used document needs its work row' USING ERRCODE='SA084'; END IF;
      RETURN NULL;
    END $fn$;

    CREATE FUNCTION inv.single_record_immutable() RETURNS trigger {INVOKER} AS $fn$
    BEGIN RAISE EXCEPTION 'single approval history is immutable' USING ERRCODE='23514'; END $fn$;

    CREATE FUNCTION inv.guard_single_closure() RETURNS trigger {INVOKER} AS $fn$
    DECLARE open_columns text[] := CASE TG_TABLE_NAME WHEN 'single_challenges' THEN ARRAY['state','closed_at']
      ELSE ARRAY['auth_time','amr','passed','result_sha256','finished_at'] END;
    BEGIN
      IF TG_OP<>'UPDATE' OR coalesce(to_jsonb(OLD)->>'closed_at',to_jsonb(OLD)->>'finished_at') IS NOT NULL
         OR coalesce(to_jsonb(NEW)->>'closed_at',to_jsonb(NEW)->>'finished_at') IS NULL
         OR (to_jsonb(NEW)-open_columns) IS DISTINCT FROM (to_jsonb(OLD)-open_columns) THEN
        RAISE EXCEPTION 'single approval history is immutable' USING ERRCODE='23514';
      END IF;
      RETURN NEW;
    END $fn$;
    """)
    for table in PINNED:
        op.execute(f"""
        CREATE TRIGGER approval_mode_stamp BEFORE INSERT ON inv.{table}
          FOR EACH ROW EXECUTE FUNCTION inv.stamp_approval_mode();
        CREATE TRIGGER approval_mode_enforce BEFORE UPDATE ON inv.{table}
          FOR EACH ROW EXECUTE FUNCTION inv.enforce_approval_mode();
        """)
    for table in ("approval_votes", "containment_votes", "git_votes"):
        op.execute(f"""CREATE TRIGGER single_takes_no_votes BEFORE INSERT ON inv.{table}
          FOR EACH ROW EXECUTE FUNCTION inv.refuse_single_vote();""")
    op.execute("""
    CREATE TRIGGER two_people_only BEFORE INSERT ON public.deployment_approvals
      FOR EACH ROW EXECUTE FUNCTION inv.refuse_single_deployment();
    CREATE TRIGGER two_people_only_insert BEFORE INSERT ON public.storage_contributions
      FOR EACH ROW WHEN (NEW.status<>'revoked') EXECUTE FUNCTION inv.refuse_single_contribution();
    CREATE TRIGGER two_people_only_activate BEFORE UPDATE OF status ON public.storage_contributions
      FOR EACH ROW WHEN (NEW.status<>'revoked' AND NEW.status IS DISTINCT FROM OLD.status)
      EXECUTE FUNCTION inv.refuse_single_contribution();
    CREATE TRIGGER single_document_use AFTER INSERT ON inv.renewal_departures
      FOR EACH ROW EXECUTE FUNCTION inv.require_single_document_use();
    CREATE CONSTRAINT TRIGGER single_document_work AFTER INSERT ON inv.single_uses
      DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
      WHEN (NEW.kind='document' AND NEW.ref NOT LIKE 'leaf-issuance/%')
      EXECUTE FUNCTION inv.require_single_document_work();
    """)
    for table in APPEND_ONLY:
        op.execute(f"""CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON inv.{table}
          FOR EACH STATEMENT EXECUTE FUNCTION inv.single_record_immutable();""")
    for table in CLOSED_ONCE:
        op.execute(f"""
        CREATE TRIGGER closed_once BEFORE UPDATE OR DELETE ON inv.{table}
          FOR EACH ROW EXECUTE FUNCTION inv.guard_single_closure();
        CREATE TRIGGER immutable BEFORE TRUNCATE ON inv.{table}
          FOR EACH STATEMENT EXECUTE FUNCTION inv.single_record_immutable();""")


def create_installer_functions():
    op.execute(f"""
    -- The command verifies the owner's signature first; this checks everything the database knows.
    CREATE FUNCTION inv.change_approval_mode(p_tenant uuid,p_mode text,p_previous bigint,p_person uuid,p_subject text,
      p_client text,p_measurement uuid,p_result_sha256 text,p_receipt_spki text,p_document bytea,p_signature text,
      p_reason text,p_changed_by text) RETURNS bigint {INVOKER} AS $fn$
    DECLARE c record; n bigint; last inv.approval_mode_changes%ROWTYPE; t timestamptz;
            revoked jsonb := '[]'::jsonb;
    BEGIN
      PERFORM inv.require_approval_tenant(p_tenant);
      SELECT g.approval_mode,g.approval_mode_version INTO c FROM inv.tenant_controls g WHERE g.tenant_id=p_tenant FOR UPDATE;
      IF NOT FOUND THEN RAISE EXCEPTION 'approval mode unavailable' USING ERRCODE='SA085'; END IF;
      -- Checks the history under the same lock, so a broken one is never extended.
      PERFORM inv.lock_approval_mode(p_tenant);
      IF c.approval_mode_version IS DISTINCT FROM p_previous OR c.approval_mode=p_mode THEN
        RAISE EXCEPTION 'approval mode changed' USING ERRCODE='SA083';
      END IF;
      t:=clock_timestamp();
      IF p_mode='single-operator' THEN
        SELECT h.* INTO last FROM inv.approval_mode_changes h WHERE h.tenant_id=p_tenant ORDER BY h.version DESC LIMIT 1;
        IF NOT EXISTS (SELECT FROM inv.bootstrap_closures b WHERE b.tenant_id=p_tenant) THEN
          RAISE EXCEPTION 'close the first certificate path first' USING ERRCODE='SA084';
        END IF;
        IF NOT EXISTS (SELECT FROM inv.operator_grants g WHERE g.tenant_id=p_tenant AND g.subject_id=p_subject
                       AND g.person_id=p_person AND g.enabled AND g.can_approve) THEN
          RAISE EXCEPTION 'the operator is not a registered person' USING ERRCODE='SA084';
        END IF;
        IF NOT EXISTS (SELECT FROM inv.login_measurements q WHERE q.tenant_id=p_tenant AND q.measurement_id=p_measurement
             AND q.passed AND q.result_sha256=p_result_sha256 AND q.operator_person_id=p_person
             AND q.operator_subject=p_subject AND q.operator_client_id=p_client
             AND q.finished_at>t-interval '24 hours' AND (last.version IS NULL OR q.issued_at>last.changed_at)) THEN
          RAISE EXCEPTION 'a current passed login measurement is required' USING ERRCODE='SA084';
        END IF;
        SELECT (SELECT count(*) FROM inv.approval_requests a WHERE a.tenant_id=p_tenant
                  AND a.status IN ('pending','approved') AND a.expires_at>t)
             + (SELECT count(*) FROM inv.containment_approvals a WHERE a.tenant_id=p_tenant
                  AND a.status IN ('pending','approved') AND a.expires_at>t)
             + (SELECT count(*) FROM inv.git_operations a WHERE a.tenant_id=p_tenant
                  AND a.phase='pending' AND a.expires_at>t) INTO n;
        IF n>0 THEN RAISE EXCEPTION 'unused approvals are still open' USING ERRCODE='SA084'; END IF;
      ELSE
        -- Only permissions issued for this mode. Preserve manually held rights and all request flags.
        WITH removed AS (
          UPDATE inv.project_grants SET can_approve=false,single_approval_version=NULL
          WHERE tenant_id=p_tenant AND single_approval_version IS NOT NULL AND can_approve
          RETURNING project_id,subject_id
        )
        SELECT coalesce(jsonb_agg(jsonb_build_object('projectId',project_id,'subject',subject_id)
                        ORDER BY project_id,subject_id),'[]'::jsonb) INTO revoked FROM removed;
        -- 0089 may have withdrawn authority before this transition.
        UPDATE inv.project_grants SET single_approval_version=NULL
          WHERE tenant_id=p_tenant AND single_approval_version IS NOT NULL AND NOT can_approve;
      END IF;
      INSERT INTO inv.approval_mode_changes(tenant_id,version,mode,operator_person_id,operator_subject,operator_client_id,
          measurement_id,receipt_spki,document,document_sha256,signature,reason,changed_by,changed_at,revoked_project_approvals)
        VALUES(p_tenant,p_previous+1,p_mode,p_person,p_subject,p_client,p_measurement,p_receipt_spki,p_document,
          encode(sha256(p_document),'hex'),p_signature,p_reason,p_changed_by,t,revoked);
      UPDATE inv.tenant_controls SET approval_mode=p_mode,approval_mode_version=p_previous+1 WHERE tenant_id=p_tenant;
      RETURN p_previous+1;
    END $fn$;

    CREATE FUNCTION inv.record_bootstrap_closure(p_tenant uuid,p_plan_sha256 text,p_ledger_sha256 text,p_closed_by text)
    RETURNS timestamptz {INVOKER} AS $fn$
    DECLARE b inv.bootstrap_closures%ROWTYPE;
    BEGIN
      PERFORM inv.require_approval_tenant(p_tenant);
      INSERT INTO inv.bootstrap_closures(tenant_id,plan_sha256,ledger_sha256,closed_by)
        VALUES(p_tenant,p_plan_sha256,p_ledger_sha256,p_closed_by) ON CONFLICT DO NOTHING;
      SELECT q.* INTO STRICT b FROM inv.bootstrap_closures q WHERE q.tenant_id=p_tenant;
      IF (b.plan_sha256,b.ledger_sha256) IS DISTINCT FROM (p_plan_sha256,p_ledger_sha256) THEN
        RAISE EXCEPTION 'the first certificate path was closed with other evidence' USING ERRCODE='SA084';
      END IF;
      RETURN b.closed_at;
    END $fn$;

    -- Only ever closes. Never evidence of an approved containment.
    CREATE FUNCTION inv.close_admission(p_tenant uuid,p_reason text,p_closed_by text) RETURNS bigint {INVOKER} AS $fn$
    DECLARE c inv.tenant_controls%ROWTYPE; broken boolean := false;
    BEGIN
      PERFORM inv.require_approval_tenant(p_tenant);
      SELECT g.* INTO c FROM inv.tenant_controls g WHERE g.tenant_id=p_tenant FOR UPDATE;
      IF NOT FOUND THEN RAISE EXCEPTION 'approval mode unavailable' USING ERRCODE='SA085'; END IF;
      BEGIN PERFORM inv.lock_approval_mode(p_tenant);
      EXCEPTION WHEN SQLSTATE 'SA085' THEN broken:=true; END;
      IF c.approval_mode='independent-two' AND NOT broken THEN
        RAISE EXCEPTION 'two independent people close admission in this mode' USING ERRCODE='SA084';
      END IF;
      IF NOT c.kill_switch THEN
        UPDATE inv.tenant_controls SET kill_switch=true,version=version+1,updated_at=clock_timestamp()
          WHERE tenant_id=p_tenant RETURNING version INTO c.version;
      END IF;
      INSERT INTO inv.admission_closures(tenant_id,closure_id,gate_version,reason,closed_by)
        VALUES(p_tenant,gen_random_uuid(),c.version,p_reason,p_closed_by);
      RETURN c.version;
    END $fn$;
    """)


def upgrade():
    create_owner()
    create_tables()
    create_functions()
    create_triggers()
    create_installer_functions()
    for signature in OWNER_FUNCTIONS + INVOKER_FUNCTIONS:
        op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
    for signature in KERNEL_FUNCTIONS:
        op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO inv_kernel")
    for signature in OWNER_FUNCTIONS:
        op.execute(f"ALTER FUNCTION {signature} OWNER TO {OWNER}")
    reconnect_transition()
    replace_functions()
    op.execute(f"REVOKE CREATE ON SCHEMA inv FROM {OWNER}")
    op.execute(f"REVOKE {OWNER} FROM CURRENT_USER")


def reconnect_transition():
    """An installed transition ledger survives a round trip; restore what dropping 0091 removed."""
    op.execute("""
    DO $reconnect$ DECLARE r record; operator_role name; BEGIN
      IF to_regclass('sv_transition.membership_withdrawals') IS NOT NULL THEN
        CREATE TRIGGER single_document_use AFTER INSERT ON sv_transition.membership_withdrawals
          FOR EACH ROW EXECUTE FUNCTION inv.require_single_document_use();
      END IF;
      IF to_regclass('sv_transition.fleet_foundings') IS NOT NULL THEN
        CREATE TRIGGER single_document_use AFTER INSERT ON sv_transition.fleet_foundings
          FOR EACH ROW EXECUTE FUNCTION inv.require_single_document_use();
      END IF;
      IF to_regclass('sv_transition.installation_authority') IS NULL THEN RETURN; END IF;
      SELECT i.ledger_operator INTO operator_role FROM sv_transition.installation_authority i WHERE i.singleton;
      IF operator_role IS NOT NULL THEN
        EXECUTE format('GRANT EXECUTE ON FUNCTION inv.lock_approval_mode(uuid) TO %I',operator_role);
        EXECUTE format('GRANT EXECUTE ON FUNCTION inv.single_use_proof(uuid,text,text) TO %I',operator_role);
        EXECUTE format('GRANT EXECUTE ON FUNCTION inv.register_single_document(uuid,text,uuid,bytea) TO %I',operator_role);
        EXECUTE format('GRANT EXECUTE ON FUNCTION inv.consume_single_document(uuid,text,uuid,text,text) TO %I',operator_role);
      END IF;
      FOR r IN SELECT DISTINCT pg_get_userbyid(p.proowner) AS owner,p.prosrc LIKE '%inv.single_use_proof(%' AS proof,
                 p.prosrc LIKE '%inv.lock_approval_mode(%' AS locks,
                 p.prosrc LIKE '%inv.containment_approvals%' AS reads
               FROM pg_proc p WHERE p.pronamespace='sv_transition'::regnamespace AND p.prosrc LIKE '%approval_mode%' LOOP
        -- An owner that reads the whole table already has the new columns.
        IF r.reads AND NOT (has_column_privilege(r.owner,'inv.containment_approvals','approval_mode','SELECT')
            AND has_column_privilege(r.owner,'inv.containment_approvals','approval_mode_version','SELECT')) THEN
          EXECUTE format('GRANT SELECT(approval_mode,approval_mode_version) ON inv.containment_approvals TO %I',r.owner);
        END IF;
        IF r.proof THEN EXECUTE format('GRANT EXECUTE ON FUNCTION inv.single_use_proof(uuid,text,text) TO %I',r.owner); END IF;
        IF r.locks THEN EXECUTE format('GRANT EXECUTE ON FUNCTION inv.lock_approval_mode(uuid) TO %I',r.owner); END IF;
      END LOOP;
      -- Two roles the installer names after the database hold a right that no function body of theirs shows:
      -- the recovery login and the reader of renewal departures.
      FOR r IN SELECT a.rolname AS name,v.locks FROM pg_database d
               CROSS JOIN (VALUES ('operator',true),('departure',false)) v(part,locks)
               JOIN pg_roles a ON a.rolname='sv_overlap_'||v.part||'_'||d.oid::text
               WHERE d.datname=current_database() LOOP
        EXECUTE format('GRANT EXECUTE ON FUNCTION inv.single_use_proof(uuid,text,text) TO %I',r.name);
        IF r.locks THEN EXECUTE format('GRANT EXECUTE ON FUNCTION inv.lock_approval_mode(uuid) TO %I',r.name); END IF;
      END LOOP;
    END $reconnect$;""")


def downgrade():
    guarded = TABLES + PINNED + ("tenant_controls",)
    op.execute("LOCK TABLE " + ", ".join(f"inv.{t}" for t in guarded) + " IN ACCESS EXCLUSIVE MODE")
    filtered = " OR ".join(f"row_security_active('inv.{t}'::regclass)" for t in guarded)
    kept = " OR ".join([f"EXISTS(SELECT FROM inv.{t})" for t in TABLES]
                       + [f"EXISTS(SELECT FROM inv.{t} WHERE approval_mode_version<>0)" for t in PINNED + ("tenant_controls",)])
    op.execute(f"""DO $guard$ BEGIN
      IF {filtered} THEN RAISE EXCEPTION 'cannot inspect a filtered approval ledger'; END IF;
      IF {kept} THEN RAISE EXCEPTION 'single approval evidence must be retained'; END IF;
    END $guard$;""")
    op.execute("DROP TRIGGER grant_new_project_operator ON inv.project_grants")
    op.execute("ALTER TABLE inv.project_grants DROP COLUMN single_approval_version, DROP COLUMN created_as_owner")
    replace_functions(back=True)
    # Also on the transition ledger tables that attached it; upgrade attaches it again.
    op.execute("""DO $detach$ DECLARE r record; BEGIN
      FOR r IN SELECT tgrelid::regclass AS relation,tgname FROM pg_trigger
               WHERE tgfoid='inv.require_single_document_use()'::regprocedure LOOP
        EXECUTE format('DROP TRIGGER %I ON %s',r.tgname,r.relation);
      END LOOP;
    END $detach$;""")
    op.execute("DROP TRIGGER two_people_only ON public.deployment_approvals")
    op.execute("DROP TRIGGER two_people_only_insert ON public.storage_contributions")
    op.execute("DROP TRIGGER two_people_only_activate ON public.storage_contributions")
    for table in ("approval_votes", "containment_votes", "git_votes"):
        op.execute(f"DROP TRIGGER single_takes_no_votes ON inv.{table}")
    for table in PINNED:
        op.execute(f"DROP TRIGGER approval_mode_stamp ON inv.{table}")
        op.execute(f"DROP TRIGGER approval_mode_enforce ON inv.{table}")
    op.execute("""
    ALTER TABLE inv.containment_approvals DROP CONSTRAINT containment_approvals_expiry,
      DROP CONSTRAINT containment_suggestion, DROP COLUMN suggestion_id,
      ADD CHECK(expires_at>created_at AND expires_at<=created_at+interval '5 minutes');
    """)
    # consume_single returns the table's row type, so functions go before tables.
    for signature in reversed(INVOKER_FUNCTIONS[2:] + tuple(
            s for s in OWNER_FUNCTIONS if s != "inv.require_single_document_work()")):
        op.execute(f"DROP FUNCTION {signature}")
    for table in ("single_document_works", "single_uses", "single_decisions", "single_challenges", "single_requests",
                  "single_documents", "approval_mode_changes", "login_measurements", "containment_suggestions",
                  "admission_closures", "bootstrap_closures"):
        op.execute(f"DROP TABLE inv.{table}")
    for signature in ("inv.require_single_document_work()",) + INVOKER_FUNCTIONS[:2]:
        op.execute(f"DROP FUNCTION {signature}")
    for table in PINNED + ("tenant_controls",):
        op.execute(f"ALTER TABLE inv.{table} DROP COLUMN approval_mode, DROP COLUMN approval_mode_version")
    for table in PUBLIC_READ:
        op.execute(f"DROP POLICY single_approval ON public.{table}")
    for right in READ:
        op.execute(f"REVOKE {right} FROM {OWNER}")
    op.execute(f"REVOKE USAGE ON SCHEMA inv, public FROM {OWNER}")
