"""Keep one immutable storage address per attempted part publication."""

from alembic import op

revision = "0081_storage_part_intents"
down_revision = "0079_fixed_function_search_path"  # Temporary standalone S11 test parent.
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE TABLE inv.storage_part_intents (
      tenant_id uuid NOT NULL, project_id text NOT NULL, object_id uuid NOT NULL,
      part_index integer NOT NULL CHECK(part_index BETWEEN 0 AND 3),
      attempt_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
      owner_tag uuid NOT NULL DEFAULT gen_random_uuid(),
      provider_id text NOT NULL, locator text NOT NULL UNIQUE,
      content_hash text NOT NULL CHECK(content_hash ~ '^[0-9a-f]{64}$'),
      size_bytes integer NOT NULL CHECK(size_bytes BETWEEN 1 AND 16777216),
      phase text NOT NULL DEFAULT 'pending'
        CHECK(phase IN ('pending','linked','failed','recheck','closed')),
      due_at timestamptz NOT NULL DEFAULT clock_timestamp()+interval '2 minutes',
      FOREIGN KEY(tenant_id,project_id,object_id)
        REFERENCES inv.storage_objects(tenant_id,project_id,object_id)
    );
    CREATE UNIQUE INDEX linked_part ON inv.storage_part_intents
        (tenant_id,project_id,object_id,part_index) WHERE phase='linked';
    CREATE INDEX due_part ON inv.storage_part_intents(tenant_id,due_at)
        WHERE phase IN ('pending','failed','recheck');
    ALTER TABLE inv.storage_part_intents ENABLE ROW LEVEL SECURITY;
    ALTER TABLE inv.storage_part_intents FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON inv.storage_part_intents
      USING (tenant_id=nullif(current_setting('inv.tenant_id',true),'')::uuid)
      WITH CHECK (tenant_id=nullif(current_setting('inv.tenant_id',true),'')::uuid);
    REVOKE ALL ON inv.storage_part_intents FROM PUBLIC, inv_kernel;
    GRANT SELECT,INSERT(tenant_id,project_id,object_id,part_index,attempt_id,
        provider_id,locator,content_hash,size_bytes),UPDATE(phase,due_at)
        ON inv.storage_part_intents TO inv_kernel;
    CREATE FUNCTION inv.guard_part_progress() RETURNS trigger LANGUAGE plpgsql
      SET search_path=pg_catalog, pg_temp AS $$
    BEGIN
      IF TG_OP='UPDATE' AND
         (to_jsonb(NEW)-'phase'-'due_at')=(to_jsonb(OLD)-'phase'-'due_at') AND
         ((OLD.phase='pending' AND NEW.phase IN ('failed','linked')) OR
          (OLD.phase='failed' AND NEW.phase='recheck') OR
          (OLD.phase='closed' AND NEW.phase='failed') OR
          (OLD.phase='recheck' AND NEW.phase IN ('recheck','closed')
           AND OLD.due_at<=clock_timestamp())) THEN
        IF NEW.phase='linked' AND NOT EXISTS (
          SELECT FROM inv.storage_parts WHERE tenant_id=NEW.tenant_id AND project_id=NEW.project_id
           AND object_id=NEW.object_id AND part_index=NEW.part_index
           AND content_hash=NEW.content_hash AND size_bytes=NEW.size_bytes
        ) THEN RAISE EXCEPTION 'missing committed part'; END IF;
        NEW.due_at := CASE WHEN NEW.phase='recheck' THEN clock_timestamp()+interval '2 minutes'
                           ELSE clock_timestamp() END;
        RETURN NEW;
      END IF;
      RAISE EXCEPTION 'immutable part publication' USING ERRCODE='23514';
    END $$;
    REVOKE ALL ON FUNCTION inv.guard_part_progress() FROM PUBLIC;
    CREATE TRIGGER check_part_progress BEFORE UPDATE OR DELETE ON inv.storage_part_intents
      FOR EACH ROW EXECUTE FUNCTION inv.guard_part_progress();
    """)


def downgrade():
    op.execute("""
    DO $$ BEGIN
      IF EXISTS (SELECT FROM inv.storage_part_intents) THEN
        RAISE EXCEPTION 'retained part addresses require 0081';
      END IF;
    END $$;
    DROP TABLE inv.storage_part_intents;
    DROP FUNCTION inv.guard_part_progress();
    """)
