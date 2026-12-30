"""Separate, resumable project files. Never recycle a provider address."""

from alembic import op

revision = "0084_user_file_uploads"
down_revision = "0081_storage_part_intents"  # Isolated branch until 0083 lands.
branch_labels = depends_on = None


def upgrade():
    op.execute("""
    CREATE TABLE inv.user_upload_limits(
      tenant_id uuid PRIMARY KEY, max_active integer NOT NULL CHECK(max_active BETWEEN 1 AND 1000),
      max_bytes bigint NOT NULL CHECK(max_bytes>=0),
      maintenance_at timestamptz, maintenance_provider text
    );
    CREATE TABLE inv.user_uploads(
      tenant_id uuid NOT NULL REFERENCES inv.user_upload_limits, project_id text NOT NULL,
      upload_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), requester text NOT NULL,
      request_key text NOT NULL, name text NOT NULL, size_bytes bigint NOT NULL
        CHECK(size_bytes BETWEEN 1 AND 53687091200),
      object_id uuid UNIQUE NOT NULL DEFAULT gen_random_uuid(),
      version_id uuid UNIQUE NOT NULL DEFAULT gen_random_uuid(),
      state text NOT NULL DEFAULT 'uploading'
        CHECK(state IN ('uploading','verifying','ready','failed','cancelled','expired')),
      expires_at timestamptz NOT NULL DEFAULT clock_timestamp()+interval '24 hours',
      claim uuid, lease_until timestamptz, verified_bytes bigint NOT NULL DEFAULT 0
        CHECK(verified_bytes BETWEEN 0 AND size_bytes),
      content_hash text CHECK(content_hash ~ '^[0-9a-f]{64}$'),
      CHECK((state='ready')=(content_hash IS NOT NULL)),
      CHECK(state<>'ready' OR verified_bytes=size_bytes),
      UNIQUE(tenant_id,project_id,upload_id),
      UNIQUE(tenant_id,project_id,requester,request_key),
      FOREIGN KEY(tenant_id,project_id) REFERENCES inv.storage_budgets
    );
    CREATE TABLE inv.user_upload_parts(
      tenant_id uuid NOT NULL, project_id text NOT NULL, upload_id uuid NOT NULL,
      part_index integer NOT NULL CHECK(part_index BETWEEN 0 AND 3199),
      attempt_id uuid PRIMARY KEY, owner_tag uuid NOT NULL DEFAULT gen_random_uuid(),
      provider_id text NOT NULL, locator text NOT NULL UNIQUE,
      content_hash text NOT NULL CHECK(content_hash ~ '^[0-9a-f]{64}$'),
      size_bytes integer NOT NULL CHECK(size_bytes BETWEEN 1 AND 16777216),
      phase text NOT NULL DEFAULT 'pending'
        CHECK(phase IN ('pending','linked','failed','recheck','closed')),
      due_at timestamptz NOT NULL DEFAULT clock_timestamp()+interval '2 minutes',
      FOREIGN KEY(tenant_id,project_id,upload_id)
        REFERENCES inv.user_uploads(tenant_id,project_id,upload_id)
    );
    CREATE UNIQUE INDEX user_part_slot ON inv.user_upload_parts(upload_id,part_index)
      WHERE phase IN ('pending','linked','failed','recheck');
    CREATE INDEX user_part_due ON inv.user_upload_parts(tenant_id,due_at);
    CREATE FUNCTION inv.guard_user_file() RETURNS trigger LANGUAGE plpgsql
      SET search_path=pg_catalog, pg_temp AS $$
    DECLARE parent_state text;
    BEGIN
      IF TG_TABLE_NAME='user_uploads' THEN
        IF (OLD.state='uploading' AND NEW.state IN ('verifying','cancelled','expired'))
           OR (OLD.state='verifying' AND NEW.state IN
               ('verifying','ready','failed','expired','cancelled')) THEN RETURN NEW; END IF;
      ELSE
        SELECT state INTO parent_state FROM inv.user_uploads WHERE upload_id=NEW.upload_id
          FOR UPDATE;
        IF (OLD.phase='pending' AND NEW.phase='linked' AND parent_state='uploading')
          OR (OLD.phase='pending' AND NEW.phase='failed')
          OR (OLD.phase='linked' AND NEW.phase='failed'
              AND parent_state IN ('failed','cancelled','expired'))
          OR (OLD.phase='failed' AND NEW.phase='recheck')
          OR (OLD.phase='recheck' AND NEW.phase IN ('recheck','closed') AND OLD.due_at<=clock_timestamp())
          OR (OLD.phase=NEW.phase AND NEW.due_at>OLD.due_at) THEN
          RETURN NEW;
        END IF;
      END IF;
      RAISE EXCEPTION 'immutable file or attempt' USING ERRCODE='23514';
    END $$;
    REVOKE ALL ON FUNCTION inv.guard_user_file() FROM PUBLIC;
    CREATE TRIGGER file_state BEFORE UPDATE ON inv.user_uploads
      FOR EACH ROW EXECUTE FUNCTION inv.guard_user_file();
    CREATE TRIGGER file_part_state BEFORE UPDATE ON inv.user_upload_parts
      FOR EACH ROW EXECUTE FUNCTION inv.guard_user_file();
    """)
    for table in ("user_upload_limits", "user_uploads", "user_upload_parts"):
        op.execute(f"""
        ALTER TABLE inv.{table} ENABLE ROW LEVEL SECURITY;
        ALTER TABLE inv.{table} FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON inv.{table}
          USING (tenant_id=nullif(current_setting('inv.tenant_id',true),'')::uuid)
          WITH CHECK (tenant_id=nullif(current_setting('inv.tenant_id',true),'')::uuid);
        REVOKE ALL ON inv.{table} FROM PUBLIC, inv_kernel;
        GRANT SELECT ON inv.{table} TO inv_kernel;
        """)
    op.execute("""
    GRANT UPDATE(maintenance_at, maintenance_provider) ON inv.user_upload_limits TO inv_kernel;
    GRANT INSERT(tenant_id,project_id,requester,request_key,name,size_bytes),
      UPDATE(state,claim,lease_until,verified_bytes,content_hash) ON inv.user_uploads TO inv_kernel;
    GRANT INSERT(tenant_id,project_id,upload_id,attempt_id,part_index,provider_id,locator,
      size_bytes,content_hash),UPDATE(phase,due_at) ON inv.user_upload_parts TO inv_kernel;
    """)


def downgrade():
    op.execute("""
    DO $$ BEGIN
      IF EXISTS(SELECT FROM inv.user_upload_limits) THEN
        RAISE EXCEPTION 'preserve configured limits and file addresses';
      END IF;
    END $$;
    DROP TABLE inv.user_upload_parts, inv.user_uploads, inv.user_upload_limits;
    DROP FUNCTION inv.guard_user_file();
    """)
