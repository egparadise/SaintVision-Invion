"""Read-only, whole-database inventory gate for the 0089 recovery drill."""
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

import psycopg

SQL = """
WITH objects AS (
  SELECT tenant_id,project_id,object_id,size_bytes,content_hash
  FROM inv.storage_objects WHERE state='ready'
), uploads AS (
  SELECT tenant_id,project_id,upload_id,size_bytes
  FROM inv.user_uploads WHERE state='ready'
), component AS (
  SELECT 'snapshot' AS kind,o.object_id AS id,o.size_bytes AS total,
         p.part_index,p.size_bytes,p.content_hash
  FROM objects o LEFT JOIN inv.storage_parts p USING(tenant_id,project_id,object_id)
  UNION ALL
  SELECT 'upload',u.upload_id,u.size_bytes,p.part_index,p.size_bytes,p.content_hash
  FROM uploads u LEFT JOIN inv.user_upload_parts p
    ON p.tenant_id=u.tenant_id AND p.project_id=u.project_id
    AND p.upload_id=u.upload_id AND p.phase='linked'
), incomplete AS (
  SELECT 1 FROM component GROUP BY kind,id,total
  HAVING count(part_index)<>(total+16777215)/16777216
    OR count(DISTINCT part_index)<>count(part_index)
    OR coalesce(sum(size_bytes),0)<>total
    OR bool_or(part_index<0 OR size_bytes<>least(16777216,total-part_index::bigint*16777216))
), retained AS (
  SELECT size_bytes,content_hash FROM objects
  UNION ALL
  SELECT size_bytes,content_hash FROM component WHERE part_index IS NOT NULL
)
SELECT size_bytes,content_hash,count(*) FROM retained
WHERE NOT EXISTS (SELECT FROM incomplete)
  AND NOT EXISTS (SELECT FROM inv.build_preparations)
GROUP BY size_bytes,content_hash
"""

def unique(items):
    out = dict(items)
    if len(out) != len(items):
        raise ValueError()
    return out

def inventory(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError()
    doc = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    if set(doc) != {"schemaVersion","objects"} or doc["schemaVersion"] != "saintvision-object-inventory:1":
        raise ValueError()
    items = doc["objects"]
    if not isinstance(items, dict) or not items:
        raise ValueError()
    for name, row in items.items():
        if not name or set(row) != {"bytes","sha256"} or type(row["bytes"]) is not int or row["bytes"] < 0 or not re.fullmatch("[0-9a-f]{64}",row["sha256"]):
            raise ValueError()
    return items

def main():
    a,b = map(Path,sys.argv[1:])
    if a.samefile(b):
        raise ValueError()
    source,target = inventory(a),inventory(b)
    with psycopg.connect(os.environ["INVENTORY_DSN"],connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            cur.execute("SET LOCAL search_path=pg_catalog")
            cur.execute("SET LOCAL row_security=off")
            cur.execute("SET LOCAL statement_timeout='60s'")
            cur.execute("SELECT version_num FROM public.alembic_version")
            if cur.fetchall()!=[("0089_project_authority",)]:
                raise ValueError()
            cur.execute(SQL)
            expected=Counter({(size,digest):n for size,digest,n in cur})
    if not expected:
        raise ValueError()
    match = source == target
    for label,rows in [("database",expected),("source",source),("target",target)]:
        actual=expected if label=="database" else Counter((r["bytes"],r["sha256"]) for r in rows.values())
        print(label,sum(actual.values()),sum(size*n for (size,_),n in actual.items()),flush=True)
        match = match and actual == expected
    if not match:
        print("HOLD inventory mismatch",file=sys.stderr)
        return 1
    print("INVENTORY_MATCH")
    return 0

if __name__=="__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit("HOLD inventory unavailable, unsupported or incomplete")
