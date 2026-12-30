"""Serialize stop replies with admission release on an individual renewal."""

from alembic import op

revision = "0078_renewal_stop_proof"
down_revision = "0077_operator_quarantine"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        """
    ALTER TABLE inv.node_renewal_scopes ADD COLUMN container_id text CHECK(container_id ~ '^[a-f0-9]{64}$'),
        ADD COLUMN proposal_sha256 text CHECK(proposal_sha256 ~ '^[a-f0-9]{64}$');
    CREATE TABLE inv.renewal_stop_events(
        attempt_id uuid NOT NULL REFERENCES inv.node_renewal_fences,
        nonce text NOT NULL CHECK(nonce ~ '^[0-9a-f]{64}$'),
        kind text NOT NULL CHECK(kind IN ('issued','unchanged','restarted')),
        process_sha256 text NOT NULL CHECK(process_sha256 ~ '^[0-9a-f]{64}$'),
        executable_sha256 text NOT NULL CHECK(executable_sha256 ~ '^[0-9a-f]{64}$'),
        evidence_sha256 text NOT NULL CHECK(evidence_sha256 ~ '^[0-9a-f]{64}$'),
        issued_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        expires_at timestamptz,
        event_tx xid8 NOT NULL DEFAULT pg_current_xact_id(),
        PRIMARY KEY(attempt_id,nonce,kind),
        CHECK((kind='issued')=(expires_at IS NOT NULL)),
        CHECK(expires_at>issued_at AND expires_at<=issued_at+interval '30 seconds')
    );
    ALTER TABLE inv.renewal_stop_events ENABLE ROW LEVEL SECURITY;
    ALTER TABLE inv.renewal_stop_events FORCE ROW LEVEL SECURITY;
    CREATE POLICY stop_scope ON inv.renewal_stop_events TO inv_renewal_worker USING
        (EXISTS(SELECT FROM inv.node_renewal_scopes s WHERE s.attempt_id=renewal_stop_events.attempt_id));
    GRANT SELECT,INSERT(attempt_id,nonce,kind,process_sha256,executable_sha256,evidence_sha256,expires_at)
        ON inv.renewal_stop_events TO inv_renewal_worker;
    CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON inv.renewal_stop_events
        FOR EACH ROW EXECUTE FUNCTION inv.immutable_record();
    CREATE FUNCTION inv.require_restart_proof() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
    DECLARE reply inv.renewal_stop_events%ROWTYPE;
    BEGIN
        IF NEW.phase='verified' THEN
            SELECT * INTO reply FROM inv.renewal_stop_events WHERE attempt_id=OLD.attempt_id
                AND kind='issued' ORDER BY expires_at DESC LIMIT 1;
            IF NOT FOUND OR NEW.heartbeat_at<=reply.expires_at OR NOT EXISTS(
                SELECT FROM inv.renewal_stop_events o WHERE o.attempt_id=OLD.attempt_id
                AND o.nonce=reply.nonce AND o.kind='restarted' AND o.event_tx=pg_current_xact_id()
                AND o.process_sha256<>reply.process_sha256 AND o.issued_at>reply.expires_at
                AND o.executable_sha256=reply.executable_sha256 AND o.evidence_sha256=NEW.floor_sha256) THEN
                RAISE EXCEPTION 'fresh signed process transition required';
            END IF;
        END IF;
        RETURN NEW;
    END $$;
    REVOKE ALL ON FUNCTION inv.require_restart_proof() FROM PUBLIC;
    CREATE TRIGGER restart_proof BEFORE UPDATE ON inv.node_renewal_fences
        FOR EACH ROW EXECUTE FUNCTION inv.require_restart_proof();
    """
    )


def downgrade():
    op.execute(
        """
    LOCK TABLE inv.node_renewal_scopes,inv.node_renewal_fences,inv.renewal_stop_events IN ACCESS EXCLUSIVE MODE;
    DO $$ BEGIN
      IF row_security_active('inv.node_renewal_scopes'::regclass)
         OR row_security_active('inv.renewal_stop_events'::regclass)
         OR EXISTS(SELECT FROM inv.renewal_stop_events)
         OR EXISTS(SELECT FROM inv.node_renewal_scopes WHERE container_id IS NOT NULL OR proposal_sha256 IS NOT NULL)
         THEN RAISE EXCEPTION 'preserve renewal stop history'; END IF;
    END $$;
    DROP TRIGGER restart_proof ON inv.node_renewal_fences;
    DROP FUNCTION inv.require_restart_proof();
    DROP TABLE inv.renewal_stop_events;
    ALTER TABLE inv.node_renewal_scopes DROP COLUMN container_id,DROP COLUMN proposal_sha256;
    """
    )
