-- Installed as the independent DBA in the same transaction as the founding ledger.
DO $install$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='sv_founding_target_reader') THEN
        CREATE ROLE sv_founding_target_reader NOLOGIN NOINHERIT NOSUPERUSER
            NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
    END IF;
    IF EXISTS (SELECT FROM pg_roles r WHERE rolname='sv_founding_target_reader'
        AND (r.rolcanlogin OR r.rolsuper OR r.rolinherit OR r.rolcreatedb OR r.rolcreaterole
             OR r.rolreplication OR r.rolbypassrls OR EXISTS
             (SELECT FROM pg_auth_members m WHERE m.member=r.oid OR m.roleid=r.oid))) THEN
        RAISE EXCEPTION 'unexpected founding target reader privileges';
    END IF;
END
$install$;

GRANT USAGE ON SCHEMA sv_transition, inv TO sv_founding_target_reader;
GRANT SELECT (singleton, epoch) ON inv.control_epoch TO sv_founding_target_reader;
GRANT SELECT (scope,operation,predecessor,digest,batch,phase)
    ON sv_transition.operations TO sv_founding_target_reader;
GRANT SELECT (scope,operation,kind,approval)
    ON sv_transition.fleet_foundings TO sv_founding_target_reader;

CREATE FUNCTION sv_transition.approval_target_matches(
    tenant uuid, epoch uuid, previous uuid, digest text, phase text, plan_digest text, new_leaf boolean
) RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $target$
DECLARE target_scope text := $1::text || '/' || $2::text;
BEGIN
    IF $1 IS NULL OR $2 IS NULL OR $3 IS NULL OR $7 IS NULL
       OR current_setting('inv.tenant_id',true) IS DISTINCT FROM $1::text
       OR $4 IS NULL OR $4 !~ '^[a-f0-9]{64}$' OR $6 IS NULL OR $6 !~ '^[a-f0-9]{64}$'
       OR $5 IS NULL OR $5 NOT IN ('prepared','switched','superseded')
       OR ($5='switched' AND NOT $7) THEN
        RETURN false;
    END IF;
    IF NOT pg_try_advisory_xact_lock_shared(hashtextextended(target_scope,0)) THEN
        RETURN false;
    END IF;
    RETURN (SELECT count(*)=1 AND coalesce(bool_and(
        o.operation=$3 AND o.digest=$4 AND o.phase=$5 AND f.operation IS NOT NULL
        AND CASE WHEN $5='superseded' THEN f.kind='cancel' ELSE f.kind IN ('begin','succeed') END
        AND encode(sha256(f.approval),'hex')=o.digest
        AND convert_from(f.approval,'UTF8')::jsonb->>'planDigest'=o.batch
        AND (o.batch<>$6)=$7
    ),false)
    FROM sv_transition.operations o
    LEFT JOIN sv_transition.fleet_foundings f USING(operation,scope)
    WHERE o.scope=target_scope AND NOT EXISTS
        (SELECT FROM sv_transition.operations n WHERE n.predecessor=o.operation)
        AND EXISTS (SELECT FROM inv.control_epoch c WHERE c.singleton AND c.epoch=$2));
END
$target$;
ALTER FUNCTION sv_transition.approval_target_matches(uuid,uuid,uuid,text,text,text,boolean)
    OWNER TO sv_founding_target_reader;
REVOKE ALL ON FUNCTION sv_transition.approval_target_matches(uuid,uuid,uuid,text,text,text,boolean) FROM PUBLIC;
GRANT USAGE ON SCHEMA sv_transition TO inv_kernel;
GRANT EXECUTE ON FUNCTION sv_transition.approval_target_matches(uuid,uuid,uuid,text,text,text,boolean) TO inv_kernel;
