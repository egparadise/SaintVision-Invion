-- Install separately as a restricted operations owner. No grants to application roles.
CREATE SCHEMA sv_transition;
REVOKE ALL ON SCHEMA sv_transition FROM PUBLIC;
-- This identity is preserved when the installer transfers DDL ownership to the DBA.
CREATE TABLE sv_transition.installation_authority (
    singleton boolean PRIMARY KEY CHECK(singleton),
    ledger_operator name NOT NULL
);
INSERT INTO sv_transition.installation_authority VALUES (true, current_user);
CREATE TABLE sv_transition.operations (
    operation uuid PRIMARY KEY,
    scope text NOT NULL,
    batch text NOT NULL CHECK (batch ~ '^[0-9a-f]{64}$'),
    plan_digest text NOT NULL,
    predecessor uuid UNIQUE REFERENCES sv_transition.operations(operation),
    digest text NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
    phase text NOT NULL CHECK (phase IN ('prepared','staged','switched','complete','superseded'))
);
CREATE UNIQUE INDEX one_unfinished_transition ON sv_transition.operations(scope) WHERE phase NOT IN ('complete','superseded');
-- The signed transition document supplies the role and credential layout.
CREATE TABLE sv_transition.renewal_layouts (
    scope text NOT NULL,
    node_id text NOT NULL,
    fixed boolean NOT NULL,
    authority_digest text NOT NULL CHECK (authority_digest ~ '^[0-9a-f]{64}$'),
    PRIMARY KEY (scope,node_id)
);
CREATE TABLE sv_transition.reservations (
    operation uuid NOT NULL REFERENCES sv_transition.operations,
    scope text NOT NULL,
    slot text NOT NULL CHECK (slot IN ('node1','node5')),
    node_id text NOT NULL,
    csr_digest text CHECK (csr_digest ~ '^[0-9a-f]{64}$'),
    leaf_digest text CHECK (leaf_digest ~ '^[0-9a-f]{64}$'),
    CHECK ((csr_digest IS NULL) = (leaf_digest IS NULL)),
    PRIMARY KEY (operation,slot),
    UNIQUE(scope,node_id),
    UNIQUE(scope,csr_digest),
    UNIQUE(scope,leaf_digest)
);
CREATE TABLE sv_transition.preimages (
    operation uuid PRIMARY KEY REFERENCES sv_transition.operations,
    public_files jsonb NOT NULL
);

-- One signed addition per generation, with immutable grant and predecessor.
CREATE TABLE sv_transition.membership_additions (
    grant_id uuid PRIMARY KEY,
    tenant uuid NOT NULL,
    epoch uuid NOT NULL,
    generation bigint NOT NULL CHECK (generation > 0),
    grant_digest text NOT NULL CHECK (grant_digest ~ '^[0-9a-f]{64}$'),
    previous_archive text NOT NULL CHECK (previous_archive ~ '^[0-9a-f]{64}$'),
    before_nodes text[] NOT NULL,
    after_nodes text[] NOT NULL,
    added_node text NOT NULL,
    leaf_digest text NOT NULL CHECK (leaf_digest ~ '^[0-9a-f]{64}$'),
    phase text NOT NULL CHECK (phase IN ('claimed','enrolled','handed-over','cancelled')),
    attempt integer NOT NULL DEFAULT 1 CHECK (attempt > 0),
    UNIQUE (tenant, epoch, generation, attempt),
    UNIQUE (tenant, epoch, previous_archive),
    UNIQUE (tenant, epoch, added_node)
);

-- Cancelled credentials and their custody trail survive subsequent attempts.
CREATE TABLE sv_transition.membership_cancellations (
    grant_id uuid PRIMARY KEY REFERENCES sv_transition.membership_additions,
    authorization_id uuid NOT NULL UNIQUE,
    operation uuid NOT NULL,
    slot text NOT NULL,
    csr_spki text NOT NULL CHECK (csr_spki ~ '^[0-9a-f]{64}$'),
    signed_grant bytea NOT NULL,
    votes jsonb NOT NULL,
    FOREIGN KEY (operation,slot) REFERENCES sv_transition.reservations(operation,slot)
);

CREATE FUNCTION sv_transition.keep_cancelled_attempt() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog,pg_temp AS $$
BEGIN
    RAISE EXCEPTION 'cancelled admission evidence is immutable';
END
$$;
CREATE TRIGGER immutable_renewal_layouts BEFORE UPDATE OR DELETE OR TRUNCATE
ON sv_transition.renewal_layouts FOR EACH STATEMENT
EXECUTE FUNCTION sv_transition.keep_cancelled_attempt();
CREATE TRIGGER immutable_cancellation BEFORE UPDATE OR DELETE OR TRUNCATE
ON sv_transition.membership_cancellations FOR EACH STATEMENT
EXECUTE FUNCTION sv_transition.keep_cancelled_attempt();
CREATE TRIGGER immutable_cancelled_claim BEFORE UPDATE OR DELETE
ON sv_transition.membership_additions FOR EACH ROW WHEN (OLD.phase='cancelled')
EXECUTE FUNCTION sv_transition.keep_cancelled_attempt();

CREATE TABLE sv_transition.transition_closures (
    operation uuid PRIMARY KEY REFERENCES sv_transition.operations,
    nonce text UNIQUE NOT NULL CHECK (nonce ~ '^[0-9a-f]{64}$'),
    archive bytea,
    digest text UNIQUE CHECK (digest ~ '^[0-9a-f]{64}$'),
    CHECK ((archive IS NULL) = (digest IS NULL))
);

-- Written only by the verifier after checking the signed closing evidence for this node.
CREATE TABLE sv_transition.closed_node_steps (
    operation uuid NOT NULL REFERENCES sv_transition.operations,
    node_id text NOT NULL,
    certificate_sha256 text NOT NULL CHECK (certificate_sha256 ~ '^[0-9a-f]{64}$'),
    channel_version bigint NOT NULL CHECK (channel_version > 0),
    evidence_digest text NOT NULL CHECK (evidence_digest ~ '^[0-9a-f]{64}$'),
    PRIMARY KEY (operation,node_id,channel_version)
);
CREATE TABLE sv_transition.successor_batches (
    kind text NOT NULL CHECK (kind IN ('closure','membership')),
    authority_id uuid NOT NULL,
    grant_digest text NOT NULL CHECK (grant_digest ~ '^[0-9a-f]{64}$'),
    prior_digest text NOT NULL CHECK (prior_digest ~ '^[0-9a-f]{64}$'),
    candidate_digest text NOT NULL UNIQUE CHECK (candidate_digest ~ '^[0-9a-f]{64}$'),
    phase text NOT NULL CHECK (phase IN ('prepared','accepted')),
    node_evidence bytea,
    PRIMARY KEY(kind,authority_id)
);

-- Permanent preservation applies to the one named identity, even after transition closure.
CREATE TABLE sv_transition.preserved_registrations (
    authorization_id uuid PRIMARY KEY,
    tenant uuid NOT NULL,
    epoch uuid NOT NULL,
    node_id text NOT NULL,
    row_digest text NOT NULL CHECK (row_digest ~ '^[0-9a-f]{64}$'),
    grant_digest text NOT NULL CHECK (grant_digest ~ '^[0-9a-f]{64}$'),
    approval bytea NOT NULL,
    signatures jsonb NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE(tenant, node_id)
);
REVOKE ALL ON sv_transition.preserved_registrations FROM PUBLIC;

CREATE TABLE sv_transition.membership_succession (
    grant_id uuid NOT NULL REFERENCES sv_transition.membership_additions(grant_id),
    predecessor text PRIMARY KEY CHECK (predecessor ~ '^[0-9a-f]{64}$'),
    successor text UNIQUE NOT NULL CHECK (successor ~ '^[0-9a-f]{64}$' AND successor <> predecessor),
    signed_grant bytea NOT NULL,
    signature bytea NOT NULL,
    phase text NOT NULL CHECK (phase IN ('claimed','enrolled')),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
REVOKE ALL ON sv_transition.membership_succession FROM PUBLIC;
