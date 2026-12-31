-- transition operator check
SELECT c.relname, string_agg(a.attname, ',' ORDER BY a.attname) AS readable
FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped
WHERE c.relnamespace='inv'::regnamespace AND c.relkind='r'
  AND c.relname NOT IN ('nodes','node_channels','control_epoch')
  AND has_column_privilege(:'operator', c.oid, a.attnum, 'SELECT')
GROUP BY 1 ORDER BY 1;
