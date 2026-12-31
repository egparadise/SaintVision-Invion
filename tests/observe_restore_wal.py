"""Observe catalogue maintenance in an isolated PG16 service, without changing guard decisions."""
import collections
import os
import re
import tempfile
import time

import psycopg
import pytest
from pg_restore_guard import database
import node_restore_guard as guard

mode = os.environ["MODE"]
dsn = os.environ["TRANSITION_FIXTURE_DSN"]
with psycopg.connect(dsn, autocommit=True) as admin:
    assert admin.execute("SHOW autovacuum").fetchone() == (mode,)
    admin.execute("CREATE EXTENSION pg_walinspect")
    # Use the same eleven fixture lifecycles as the neighbours job.
    rc = pytest.main(["-q","--noconftest","tests/pg_restore_guard.py","-k",
                      "exact_backup_and_no_new or changes_refuse_before or filtered_reader_cannot"])
    assert rc == 0
    with database() as c, tempfile.TemporaryFile() as backup:
        backup.write(b"synthetic")
        backup.flush()
        before = guard.begin(c.reader,c.inventory,1,c.key)
        positions = []
        orig = guard.fence
        def delayed(conn):
            result = orig(conn)
            positions.append(result[1])
            if len(positions)==1:
                # Widen only the measurement window, never alter its endpoints.
                time.sleep(75)
            return result
        guard.fence = delayed
        outcome = "PASS"
        try:
            guard.seal(c.reader,c.inventory,1,c.key,before,backup)
        except guard.Refused as exc:
            outcome = exc.code
        finally:
            guard.fence = orig
        print("observed",mode,outcome,"positions",len(positions),flush=True)
        assert len(positions)==2
        time.sleep(1)
        dbs = dict(admin.execute("SELECT oid,datname FROM pg_database WHERE datname IN ('postgres','template1')"))
        relations = {}
        for oid,name in dbs.items():
            with psycopg.connect(dsn,dbname=name) as db:
                for rel,fileno,shared in db.execute("SELECT relname,pg_relation_filenode(oid),relisshared FROM pg_class WHERE relnamespace='pg_catalog'::regnamespace AND relkind IN ('r','i')"):
                    relations[0 if shared else oid,fileno]=rel
                for row in db.execute("SELECT relname, autoanalyze_count,autovacuum_count FROM pg_stat_sys_tables WHERE autoanalyze_count>0 OR autovacuum_count>0"):
                    print("stats",name,*row)
        groups = collections.defaultdict(collections.Counter)
        if positions[0]!=positions[1]:
            for xid,rm,typ,refs in admin.execute("SELECT xid::text,resource_manager,record_type,block_ref FROM pg_get_wal_records_info(%s,%s)",positions):
                items=re.findall(r"rel [0-9]+/([0-9]+)/([0-9]+)",refs or "")
                names=sorted({relations.get((int(d),int(r)),"unmapped") for d,r in items})
                groups[xid][rm,typ,",".join(names)]+=1
        for n,g in enumerate(groups.values()):
            print("group",mode,n,sorted(g.items()))
        print("matches",sum(sum(v for (r,t,_),v in g.items() if r=="Heap" and t=="UPDATE")==31 for g in groups.values()))
