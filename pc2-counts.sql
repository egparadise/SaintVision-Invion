\set ON_ERROR_STOP on
BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL statement_timeout = '15s';
WITH per_realm AS (
 SELECT CASE WHEN r.name = 'master' THEN 'master' WHEN r.name = :'app_realm' THEN 'app' ELSE 'other' END AS bucket,
 (SELECT count(*) FROM :"idp_schema".user_entity u WHERE u.realm_id=r.id) AS users,
 (SELECT count(*) FROM :"idp_schema".client c WHERE c.realm_id=r.id) AS clients FROM :"idp_schema".realm r
)
SELECT json_build_object('bucket',bucket,'users',sum(users),'clients',sum(clients))
FROM per_realm GROUP BY bucket ORDER BY bucket;
COMMIT;

