-- Provision signed batch scopes using the installation owner. The runtime login
-- receives membership only in inv_renewal_worker. Scope grants survive retries.
CREATE ROLE inv_renewal_worker NOLOGIN NOINHERIT;
GRANT USAGE ON SCHEMA inv TO inv_renewal_worker;
CREATE TABLE inv.node_renewal_scopes (
    attempt_id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL,
    node_id text NOT NULL,
    epoch uuid NOT NULL,
    batch_sha256 text NOT NULL CHECK (batch_sha256 ~ '^[0-9a-f]{64}$'),
    publication text NOT NULL CHECK (publication IN ('install','finalize')),
    policy_version bigint NOT NULL CHECK (policy_version > 0),
    worker_oid oid NOT NULL,
    FOREIGN KEY (tenant_id,node_id) REFERENCES inv.nodes,
    UNIQUE (tenant_id,node_id,epoch,batch_sha256,publication),
    UNIQUE (attempt_id,tenant_id,node_id)
);
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON inv.node_renewal_scopes
FOR EACH ROW EXECUTE FUNCTION inv.immutable_record();

CREATE TABLE inv.node_renewal_fences (
    attempt_id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL,
    node_id text NOT NULL,
    phase text NOT NULL DEFAULT 'waiting'
        CHECK (phase IN ('waiting','restarting','abandoned','verified')),
    actor name NOT NULL DEFAULT session_user,
    held_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    wait_until timestamptz NOT NULL,
    restart_at timestamptz,
    ended_at timestamptz,
    floor_sha256 text CHECK (floor_sha256 ~ '^[0-9a-f]{64}$'),
    heartbeat_at timestamptz,
    FOREIGN KEY (attempt_id,tenant_id,node_id) REFERENCES inv.node_renewal_scopes(attempt_id,tenant_id,node_id),
    CHECK (wait_until > held_at),
    CHECK ((phase IN ('restarting','verified')) = (restart_at IS NOT NULL)),
    CHECK ((phase IN ('abandoned','verified')) = (ended_at IS NOT NULL)),
    CHECK ((phase='verified') = (floor_sha256 IS NOT NULL)),
    CHECK ((phase='verified') = (heartbeat_at IS NOT NULL))
);
CREATE UNIQUE INDEX node_renewal_one_active ON inv.node_renewal_fences(tenant_id)
    WHERE phase IN ('waiting','restarting');

ALTER TABLE inv.node_renewal_scopes ENABLE ROW LEVEL SECURITY;
ALTER TABLE inv.node_renewal_fences ENABLE ROW LEVEL SECURITY;
CREATE POLICY renewal_scope ON inv.node_renewal_scopes FOR SELECT TO inv_renewal_worker
    USING (worker_oid = (session_user::pg_catalog.regrole)::oid);
CREATE POLICY renewal_owner ON inv.node_renewal_fences TO inv_renewal_worker
    USING (EXISTS (SELECT 1 FROM inv.node_renewal_scopes s WHERE s.attempt_id=node_renewal_fences.attempt_id))
    WITH CHECK (EXISTS (SELECT 1 FROM inv.node_renewal_scopes s WHERE s.attempt_id=node_renewal_fences.attempt_id));
CREATE POLICY renewal_admission ON inv.node_renewal_fences FOR SELECT TO inv_kernel
    USING (tenant_id=nullif(current_setting('inv.tenant_id',true),'')::uuid);
GRANT SELECT ON inv.node_renewal_fences TO inv_kernel;
GRANT SELECT ON inv.node_renewal_scopes, inv.node_renewal_fences TO inv_renewal_worker;
GRANT INSERT (attempt_id,tenant_id,node_id,wait_until),
      UPDATE (phase,floor_sha256,heartbeat_at) ON inv.node_renewal_fences TO inv_renewal_worker;

CREATE FUNCTION inv.guard_node_renewal_phase() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    IF OLD.phase='waiting' AND NEW.phase='restarting' AND clock_timestamp()<OLD.wait_until THEN
        NEW.restart_at := clock_timestamp();
    ELSIF OLD.phase='waiting' AND NEW.phase='abandoned' AND clock_timestamp()>=OLD.wait_until THEN
        NEW.ended_at := clock_timestamp();
    ELSIF OLD.phase='restarting' AND NEW.phase='verified'
          AND NEW.heartbeat_at >= OLD.restart_at AND NEW.heartbeat_at <= clock_timestamp() THEN
        NEW.ended_at := clock_timestamp();
    ELSE
        RAISE EXCEPTION 'invalid regular renewal phase';
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION inv.guard_node_renewal_phase() FROM PUBLIC;
CREATE TRIGGER guard_phase BEFORE UPDATE ON inv.node_renewal_fences
FOR EACH ROW EXECUTE FUNCTION inv.guard_node_renewal_phase();

