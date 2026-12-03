-- Ordinary logins get group membership and a database-local binding separately.
-- The owner has no login, memberships, BYPASSRLS or grant options.
DO $roles$
DECLARE r text;
BEGIN
    FOREACH r IN ARRAY ARRAY['inv_o6_guard','inv_o6_command','inv_o6_reader'] LOOP
        IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname=r) THEN
            EXECUTE format('CREATE ROLE %I NOLOGIN NOINHERIT', r);
        END IF;
        IF EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname=r AND
                   (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls OR rolcanlogin))
           OR pg_catalog.pg_has_role('inv_app',r,'MEMBER') OR pg_catalog.pg_has_role('inv_kernel',r,'MEMBER')
           OR EXISTS (SELECT FROM pg_catalog.pg_auth_members WHERE member=r::pg_catalog.regrole)
           OR (r='inv_o6_guard' AND EXISTS (SELECT FROM pg_catalog.pg_auth_members WHERE roleid=r::pg_catalog.regrole))
        THEN RAISE EXCEPTION 'unsafe existing O6 role'; END IF;
    END LOOP;
END $roles$;

SET LOCAL row_security=off;
LOCK TABLE public.outbox_events IN ACCESS EXCLUSIVE MODE;
CREATE SCHEMA o6;
REVOKE ALL ON SCHEMA o6 FROM PUBLIC;
GRANT USAGE ON SCHEMA o6 TO inv_o6_guard, inv_o6_command, inv_o6_reader;
CREATE TABLE o6.login_binding (
    login_oid oid PRIMARY KEY, login_name name NOT NULL UNIQUE,
    tenant_id uuid NOT NULL, purpose text NOT NULL CHECK (purpose IN ('command','reader'))
);
CREATE TABLE o6.coverage (started_at timestamptz NOT NULL);
INSERT INTO o6.coverage VALUES (clock_timestamp());
CREATE TABLE o6.journal (
    episode uuid NOT NULL, tenant_id uuid NOT NULL, outbox_id text NOT NULL,
    event_id text NOT NULL, kind text NOT NULL CHECK
        (kind IN ('baseline','failed','exit','delete','requeue','discard')),
    observed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    audit_id text, request_id uuid, request_hash bytea, login_oid oid,
    CHECK ((kind IN ('requeue','discard')) =
           (audit_id IS NOT NULL AND request_id IS NOT NULL AND request_hash IS NOT NULL AND login_oid IS NOT NULL)),
    PRIMARY KEY (episode,kind)
);
CREATE UNIQUE INDEX o6_one_entry ON o6.journal(episode) WHERE kind IN ('baseline','failed');
CREATE UNIQUE INDEX o6_one_exit ON o6.journal(episode) WHERE kind IN ('exit','delete');
CREATE UNIQUE INDEX o6_one_decision ON o6.journal(episode) WHERE kind IN ('requeue','discard');
CREATE UNIQUE INDEX o6_request ON o6.journal(tenant_id,request_id) WHERE request_id IS NOT NULL;
CREATE INDEX o6_window ON o6.journal(tenant_id,kind,observed_at);
ALTER TABLE public.outbox_events ADD COLUMN failure_episode uuid;
UPDATE public.outbox_events SET failure_episode=gen_random_uuid() WHERE status='failed';
INSERT INTO o6.journal(episode,tenant_id,outbox_id,event_id,kind)
SELECT failure_episode,tenant_id,outbox_id,event_id,'baseline' FROM public.outbox_events WHERE status='failed';
ALTER TABLE public.outbox_events ADD CHECK ((status='failed') = (failure_episode IS NOT NULL));

GRANT SELECT ON o6.login_binding,o6.coverage,o6.journal TO inv_o6_guard;
GRANT INSERT ON o6.journal TO inv_o6_guard;
GRANT UPDATE ON o6.coverage TO inv_o6_guard;
CREATE FUNCTION o6.assign_episode() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog, pg_temp AS $f$
BEGIN
    IF TG_OP='UPDATE' AND (OLD.tenant_id,OLD.outbox_id,OLD.event_id) IS DISTINCT FROM
                           (NEW.tenant_id,NEW.outbox_id,NEW.event_id) THEN
        RAISE EXCEPTION 'outbox identity is immutable';
    END IF;
    IF NEW.status='failed' AND (TG_OP='INSERT' OR OLD.status<>'failed') THEN
        NEW.failure_episode := gen_random_uuid();
    ELSIF NEW.status='failed' THEN NEW.failure_episode := OLD.failure_episode;
    ELSE NEW.failure_episode := NULL;
    END IF;
    RETURN NEW;
END $f$;
CREATE FUNCTION o6.capture() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog, pg_temp AS $f$

BEGIN
    IF TG_RELID <> 'public.outbox_events'::pg_catalog.regclass THEN RAISE EXCEPTION 'invalid source'; END IF;
    IF TG_OP='TRUNCATE' THEN
        -- A truncate is a coverage discontinuity. All earlier starts are incomplete.
        PERFORM pg_catalog.pg_advisory_xact_lock(hashtextextended('o6:coverage',0));
        UPDATE o6.coverage SET started_at=clock_timestamp();
        RETURN NULL;
    END IF;
    IF TG_OP='DELETE' OR (TG_OP='UPDATE' AND OLD.status='failed' AND NEW.status<>'failed') THEN
        IF OLD.status='failed' THEN
            PERFORM pg_catalog.pg_advisory_xact_lock_shared(hashtextextended('o6:'||OLD.tenant_id,0));
            INSERT INTO o6.journal(episode,tenant_id,outbox_id,event_id,kind)
            VALUES (OLD.failure_episode,OLD.tenant_id,OLD.outbox_id,OLD.event_id,
                    CASE WHEN TG_OP='DELETE' THEN 'delete' ELSE 'exit' END);
        END IF;
        IF TG_OP='DELETE' THEN RETURN OLD; END IF;
    END IF;
    IF NEW.status='failed' AND (TG_OP='INSERT' OR OLD.status<>'failed') THEN
        PERFORM pg_catalog.pg_advisory_xact_lock_shared(hashtextextended('o6:'||NEW.tenant_id,0));
        INSERT INTO o6.journal(episode,tenant_id,outbox_id,event_id,kind)
        VALUES (NEW.failure_episode,NEW.tenant_id,NEW.outbox_id,NEW.event_id,'failed');
    END IF;
    RETURN NULL;
END $f$;
CREATE TRIGGER o6_assign BEFORE INSERT OR UPDATE ON public.outbox_events
FOR EACH ROW EXECUTE FUNCTION o6.assign_episode();
ALTER TABLE public.outbox_events ENABLE ALWAYS TRIGGER o6_assign;
CREATE TRIGGER o6_capture AFTER INSERT OR UPDATE OR DELETE ON public.outbox_events
FOR EACH ROW EXECUTE FUNCTION o6.capture();
CREATE TRIGGER o6_reset BEFORE TRUNCATE ON public.outbox_events
FOR EACH STATEMENT EXECUTE FUNCTION o6.capture();
ALTER TABLE public.outbox_events ENABLE ALWAYS TRIGGER o6_capture;
ALTER TABLE public.outbox_events ENABLE ALWAYS TRIGGER o6_reset;

-- Narrow privileges for the implementation owner; the actual logins receive
-- only USAGE/EXECUTE and no underlying table privileges.
GRANT SELECT (outbox_id,event_id,tenant_id,status,failure_episode), UPDATE
    (status,publish_attempts,last_error,published_at) ON public.outbox_events TO inv_o6_guard;
GRANT INSERT, SELECT (event_id,occurred_at,tenant_id) ON public.audit_events TO inv_o6_guard;
GRANT SELECT, INSERT, UPDATE (request_sha256,response_body,expires_at)
    ON public.idempotency_records TO inv_o6_guard;
CREATE POLICY o6_outbox_scope ON public.outbox_events TO inv_o6_guard
    USING (tenant_id=(SELECT tenant_id FROM o6.login_binding WHERE login_oid=session_user::pg_catalog.regrole AND login_name=session_user AND purpose='command'));
CREATE POLICY o6_idempotency_scope ON public.idempotency_records TO inv_o6_guard
    USING (tenant_id=(SELECT tenant_id FROM o6.login_binding WHERE login_oid=session_user::pg_catalog.regrole AND login_name=session_user AND purpose='command'));
CREATE POLICY o6_audit_scope ON public.audit_events TO inv_o6_guard
    USING (tenant_id=(SELECT tenant_id FROM o6.login_binding WHERE login_oid=session_user::pg_catalog.regrole AND login_name=session_user));

CREATE FUNCTION o6.require_binding(t uuid, use_for text) RETURNS void
LANGUAGE plpgsql SECURITY INVOKER SET search_path=pg_catalog, pg_temp AS $f$
BEGIN
    IF NOT EXISTS (SELECT FROM o6.login_binding WHERE login_oid=session_user::pg_catalog.regrole
                   AND login_name=session_user AND tenant_id=t AND purpose=use_for)
    THEN RAISE insufficient_privilege USING MESSAGE='O6 tenant authorization required'; END IF;
    IF EXISTS (
        SELECT FROM pg_catalog.pg_roles r WHERE pg_catalog.pg_has_role(session_user,r.oid,'MEMBER') AND (
            r.rolsuper OR r.rolcreaterole OR r.rolbypassrls OR
            pg_catalog.has_schema_privilege(r.oid,'o6','CREATE') OR
            pg_catalog.has_any_column_privilege(r.oid,'o6.login_binding','INSERT, UPDATE') OR
            pg_catalog.has_table_privilege(r.oid,'o6.login_binding','DELETE, TRUNCATE') OR
            pg_catalog.has_any_column_privilege(r.oid,'o6.coverage','INSERT, UPDATE') OR
            pg_catalog.has_table_privilege(r.oid,'o6.coverage','DELETE, TRUNCATE') OR
            pg_catalog.has_any_column_privilege(r.oid,'public.outbox_events','INSERT, UPDATE') OR
            pg_catalog.has_table_privilege(r.oid,'public.outbox_events','DELETE, TRUNCATE, TRIGGER') OR
            pg_catalog.has_any_column_privilege(r.oid,'o6.journal','INSERT, UPDATE') OR
            pg_catalog.has_table_privilege(r.oid,'o6.journal','DELETE, TRUNCATE') OR
            pg_catalog.has_any_column_privilege(r.oid,'public.audit_events','SELECT, INSERT')
        )
    ) THEN RAISE insufficient_privilege USING MESSAGE='O6 login has incompatible direct privileges'; END IF;
END $f$;

-- Match saintvision.ids: a 48-bit millisecond clock and 80 random bits
-- encoded as 26 uppercase Crockford base32 characters.
CREATE FUNCTION o6.new_ulid() RETURNS text
LANGUAGE plpgsql VOLATILE SET search_path=pg_catalog, pg_temp AS $f$
DECLARE
    random_hex text := replace(gen_random_uuid()::text,'-','');
    bits bit(130);
    encoded text := '';
BEGIN
    bits := B'00' || floor(extract(epoch FROM clock_timestamp())*1000)::bigint::bit(48)
            || ('x'||left(random_hex,12)||right(random_hex,8))::bit(80);
    FOR i IN 0..25 LOOP
        encoded := encoded || substr('0123456789ABCDEFGHJKMNPQRSTVWXYZ',
                                     1+substring(bits FROM 1+5*i FOR 5)::int,1);
    END LOOP;
    RETURN encoded;
END $f$;

-- The database login authenticates the system request. A request UUID binds
-- actor, tenant, outbox, exact episode, disposition and reason on every replay.
CREATE FUNCTION o6.dispose(t uuid, row_id text, expected_episode uuid, request uuid,
                           decision text, cause text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog, pg_temp SET lock_timeout='5s' AS $f$
DECLARE
    prior o6.journal%ROWTYPE; event text; live_episode uuid; audit text;
    at_time timestamptz; digest bytea; state_key text; cycle int; terminal boolean;
BEGIN
    PERFORM o6.require_binding(t,'command');
    IF expected_episode IS NULL OR request IS NULL OR row_id IS NULL OR decision IS NULL OR
       decision NOT IN ('requeue','discard') OR cause IS NULL OR length(cause)>500 OR
       (decision='discard' AND btrim(cause)='') THEN RAISE EXCEPTION 'invalid O6 request'; END IF;
    digest := sha256(convert_to(jsonb_build_array(row_id,expected_episode,decision,cause)::text,'UTF8'));
    PERFORM pg_catalog.pg_advisory_xact_lock_shared(hashtextextended('o6:'||t,0));
    PERFORM pg_catalog.pg_advisory_xact_lock(hashtextextended('o6-request:'||t||request,0));
    SELECT * INTO prior FROM o6.journal WHERE tenant_id=t AND request_id=request;
    IF FOUND THEN
        IF prior.request_hash<>digest OR prior.login_oid<>session_user::pg_catalog.regrole THEN
            RAISE EXCEPTION 'O6 request conflict'; END IF;
        RETURN prior.audit_id;
    END IF;
    SELECT event_id,failure_episode INTO event,live_episode FROM public.outbox_events
    WHERE tenant_id=t AND outbox_id=row_id FOR UPDATE;
    IF live_episode IS DISTINCT FROM expected_episode OR EXISTS
       (SELECT FROM o6.journal WHERE episode=expected_episode AND kind IN ('requeue','discard')) THEN
        RAISE EXCEPTION 'failed episode is no longer eligible';
    END IF;
    state_key := 'outbox:'||row_id||':state';
    SELECT (response_body->>'cycle')::int,(response_body->>'terminal')::boolean INTO cycle,terminal
    FROM public.idempotency_records WHERE tenant_id=t AND project_id IS NULL AND
         endpoint='CMD outbox.dispose' AND idempotency_key=state_key FOR UPDATE;
    IF terminal THEN RAISE EXCEPTION 'outbox was already discarded'; END IF;
    cycle := coalesce(cycle,0)+1;
    audit := 'aud_'||o6.new_ulid();
    at_time := clock_timestamp();
    INSERT INTO public.audit_events(event_id,occurred_at,tenant_id,actor_type,actor_id,action,outcome,target_type,target_id,detail)
    VALUES (audit,at_time,t,'system','db-role:'||session_user,'outbox.disposition.'||decision,'allow','outbox_event',row_id,
            jsonb_build_object('episodeId',expected_episode,'eventId',event,'dispositionCycle',cycle,'rootCause',cause));
    INSERT INTO o6.journal(episode,tenant_id,outbox_id,event_id,kind,observed_at,audit_id,request_id,request_hash,login_oid)
    VALUES (expected_episode,t,row_id,event,decision,at_time,audit,request,digest,session_user::pg_catalog.regrole);
    INSERT INTO public.idempotency_records(record_id,tenant_id,project_id,endpoint,idempotency_key,request_sha256,response_status,response_body,created_at,expires_at)
    VALUES ('idm_'||o6.new_ulid(),t,NULL,'CMD outbox.dispose',state_key,encode(digest,'hex'),200,
      jsonb_build_object('cycle',cycle,'lastDisposition',decision,'lastAuditEventId',audit,'lastDecisionDigest',encode(digest,'hex'),'terminal',decision='discard'),
      at_time,at_time+interval '3650 days')
    ON CONFLICT (tenant_id,project_id,endpoint,idempotency_key) DO UPDATE SET
      response_body=excluded.response_body,request_sha256=excluded.request_sha256,expires_at=excluded.expires_at;
    IF decision='requeue' THEN
        UPDATE public.outbox_events SET status='pending',publish_attempts=0,last_error=NULL,published_at=NULL
        WHERE tenant_id=t AND outbox_id=row_id AND failure_episode=expected_episode;
        IF NOT FOUND THEN RAISE EXCEPTION 'episode transition missing'; END IF;
    END IF;
    RETURN audit;
END $f$;

CREATE FUNCTION o6.current_episode(t uuid,row_id text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog, pg_temp SET lock_timeout='5s' AS $f$
BEGIN
    PERFORM o6.require_binding(t,'command');
    RETURN (SELECT failure_episode FROM public.outbox_events WHERE tenant_id=t AND outbox_id=row_id);
END $f$;

CREATE FUNCTION o6.window_summary(t uuid, lo timestamptz, hi timestamptz, include_start boolean DEFAULT true)
RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path=pg_catalog, pg_temp SET lock_timeout='5s' SET timezone='UTC' SET datestyle='ISO, YMD' AS $f$
DECLARE result jsonb;
BEGIN
    PERFORM o6.require_binding(t,'reader');
    IF lo IS NULL OR hi IS NULL OR include_start IS NULL OR NOT isfinite(lo) OR NOT isfinite(hi)
       OR hi<lo OR hi>clock_timestamp() OR current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'O6 requires a closed window and a fresh read-committed snapshot';
    END IF;
    -- Wait for all writers that have assigned a time in this window to commit
    -- or abort. VOLATILE takes a fresh statement snapshot after this barrier.
    PERFORM pg_catalog.pg_advisory_xact_lock_shared(hashtextextended('o6:coverage',0));
    PERFORM pg_catalog.pg_advisory_xact_lock(hashtextextended('o6:'||t,0));
    WITH episodes AS (
        SELECT e.kind='baseline' AS baseline,e.observed_at AS entered,
               e.kind='failed' AND (e.observed_at>lo OR (include_start AND e.observed_at=lo)) AS in_window,
               c.kind AS decision,c.observed_at AS decided,x.observed_at AS exited,
               x.kind AS exit_kind,
               x.observed_at<=hi AND (x.observed_at>lo OR (include_start AND x.observed_at=lo))
                   AND c.kind IS DISTINCT FROM 'requeue' AS raw_exit_in_window,
               c.audit_id IS NOT NULL AND a.event_id IS NULL AS audit_missing
        FROM o6.journal e
        LEFT JOIN o6.journal c ON c.episode=e.episode AND c.kind IN ('requeue','discard')
        LEFT JOIN o6.journal x ON x.episode=e.episode AND x.kind IN ('exit','delete')
        LEFT JOIN public.audit_events a ON a.tenant_id=e.tenant_id AND a.event_id=c.audit_id
                                      AND a.occurred_at=c.observed_at
        WHERE e.tenant_id=t AND e.kind IN ('baseline','failed') AND e.observed_at<=hi
          AND e.observed_at >= (SELECT started_at FROM o6.coverage)
    ), counts AS (
        SELECT count(*) FILTER (WHERE in_window) AS episodes,
          count(*) FILTER (WHERE in_window AND decided<=hi AND NOT audit_missing) AS credited,
          count(*) FILTER (WHERE in_window AND exited<=hi AND (decided IS NULL OR decided>hi)) AS raw_exits,
          count(*) FILTER (WHERE in_window AND (decided IS NULL OR decided>hi) AND (exited IS NULL OR exited>hi)) AS unresolved,
          count(*) FILTER (WHERE decided<=hi AND audit_missing AND (in_window OR decided>=lo)) AS missing_audits,
          count(*) FILTER (WHERE in_window AND decided>hi) AS later_decisions,
          count(*) FILTER (WHERE in_window AND decision='discard' AND exited<=hi) AS post_discard_exits,
          count(*) FILTER (WHERE NOT in_window AND decided BETWEEN lo AND hi AND
               (include_start OR decided>lo) AND NOT audit_missing) AS carryover_closed,
          count(*) FILTER (WHERE NOT in_window AND baseline) AS unknown_age_entries,
          count(*) FILTER (WHERE NOT in_window AND (exited IS NULL OR exited>lo OR (include_start AND exited=lo))
                       AND (decided IS NULL OR decided>lo OR (include_start AND decided=lo))) AS opening_backlog,
          jsonb_build_object(
              'updates',count(*) FILTER (WHERE raw_exit_in_window AND exit_kind='exit'),
              'deletions',count(*) FILTER (WHERE raw_exit_in_window AND exit_kind='delete'),
              'carryover',count(*) FILTER (WHERE raw_exit_in_window AND NOT in_window),
              'after_discard',count(*) FILTER (WHERE raw_exit_in_window AND decision='discard')
          ) AS raw_exits_by_exit_time
        FROM episodes
    ), leaf_bounds AS (
        -- Decode only ordinary attached leaves of the single-column time range.
        -- pg_get_expr has no typed-bound equivalent; never execute its text.
        SELECT regexp_match(pg_catalog.pg_get_expr(leaf.relpartbound, leaf.oid),
            $bound$^FOR VALUES FROM \('([0-9]{4,6}-[0-9]{2}-[0-9]{2} [0-9:.]+[+]00)'\) TO \('([0-9]{4,6}-[0-9]{2}-[0-9]{2} [0-9:.]+[+]00)'\)$$bound$) AS bounds
        FROM pg_catalog.pg_partitioned_table parent
        JOIN pg_catalog.pg_attribute key ON key.attrelid=parent.partrelid
            AND key.attnum=parent.partattrs[0] AND key.attname='occurred_at'
            AND key.atttypid='pg_catalog.timestamptz'::pg_catalog.regtype
        JOIN pg_catalog.pg_inherits i ON i.inhparent=parent.partrelid AND NOT i.inhdetachpending
        JOIN pg_catalog.pg_class leaf ON leaf.oid=i.inhrelid AND leaf.relkind='r' AND leaf.relispartition
        WHERE parent.partrelid='public.audit_events'::pg_catalog.regclass
          AND parent.partstrat='r' AND parent.partnatts=1
    ), partition_coverage AS (
        SELECT range_agg(tstzrange(bounds[1]::timestamptz, bounds[2]::timestamptz, '[)'))
               FILTER (WHERE bounds IS NOT NULL) AS covered
        FROM leaf_bounds
    )
    SELECT to_jsonb(counts) || jsonb_build_object('coverage_start',s.started_at,
        'coverage_complete',lo>=s.started_at AND missing_audits=0 AND
          CASE WHEN NOT include_start AND lo=hi THEN false
               ELSE coalesce(covered @> tstzrange(
                   CASE WHEN include_start THEN lo ELSE lo + interval '1 microsecond' END,
                   hi, '[]'), false)
          END AND
          (SELECT count(*)=3 FROM pg_catalog.pg_trigger WHERE tgrelid='public.outbox_events'::pg_catalog.regclass
           AND tgname IN ('o6_assign','o6_capture','o6_reset') AND tgenabled='A'))
    INTO result FROM counts CROSS JOIN o6.coverage s CROSS JOIN partition_coverage;
    RETURN result;
END $f$;

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA o6 FROM PUBLIC;
GRANT EXECUTE ON FUNCTION o6.new_ulid(),o6.require_binding(uuid,text) TO inv_o6_guard;
GRANT EXECUTE ON FUNCTION o6.dispose(uuid,text,uuid,uuid,text,text),o6.current_episode(uuid,text) TO inv_o6_command;
GRANT EXECUTE ON FUNCTION o6.window_summary(uuid,timestamptz,timestamptz,boolean) TO inv_o6_reader;
GRANT CREATE ON SCHEMA o6 TO inv_o6_guard;
ALTER FUNCTION o6.capture() OWNER TO inv_o6_guard;
ALTER FUNCTION o6.dispose(uuid,text,uuid,uuid,text,text) OWNER TO inv_o6_guard;
ALTER FUNCTION o6.current_episode(uuid,text) OWNER TO inv_o6_guard;
ALTER FUNCTION o6.window_summary(uuid,timestamptz,timestamptz,boolean) OWNER TO inv_o6_guard;
REVOKE CREATE ON SCHEMA o6 FROM inv_o6_guard;
