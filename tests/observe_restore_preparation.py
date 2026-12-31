from psycopg import sql
import tempfile,os,time,psycopg,collections
from pg_restore_guard import database
import node_restore_guard as guard

mode=os.environ["MODE"]
counts=collections.Counter()
with psycopg.connect(dsn:=os.environ['TRANSITION_FIXTURE_DSN'],autocommit=True) as setup:
    setup.execute("CREATE EXTENSION pg_walinspect")
def quiet(a,c):
    a.execute("SELECT pg_stat_clear_snapshot()")
    return a.execute("""SELECT NOT EXISTS (SELECT FROM pg_stat_activity WHERE
           backend_type IN ('client backend','autovacuum worker','logical replication worker','parallel worker')
           AND pid NOT IN (pg_backend_pid(),%s)) AND NOT EXISTS (SELECT FROM pg_prepared_xacts)""",(c.reader.info.backend_pid,)).fetchone()[0]
def drain(a,c):
    until=time.monotonic()+12
    while not quiet(a,c):
        assert time.monotonic()<until
        time.sleep(.1)

for n in range(1,6):
 with database() as c, tempfile.TemporaryFile() as backup:
    backup.write(b"synthetic")
    backup.flush()
    a=c.admin
    assert a.execute("SHOW autovacuum").fetchone()==("off" if mode=="off" else "on",)
    name=sql.Identifier(c.db)
    a.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(name))
    a.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(name,sql.Identifier(c.role)))
    a.execute(sql.SQL("ALTER DATABASE {} CONNECTION LIMIT 1").format(name))
    c.gate(True)
    with psycopg.connect(c.dsn,autocommit=True) as p:
        p.execute("INSERT INTO public.work SELECT i,'shown','synthetic' FROM generate_series(10,2010) i")
        p.execute("SELECT pg_stat_force_next_flush()")
    targets=[r[0] for r in a.execute("SELECT datname FROM pg_database WHERE datallowconn ORDER BY datname")]
    assert set(targets)=={"postgres","template1",c.db}
    drain(a,c)
    for db in (targets if mode=="analyze" else [c.db]):
        with psycopg.connect(dsn,dbname=db,autocommit=True) as p:
            p.execute("VACUUM (FREEZE, ANALYZE)" if mode=="analyze" else "VACUUM (FREEZE)")
            p.execute("SELECT pg_stat_force_next_flush()")
    drain(a,c)
    if mode=="analyze":
        for db in targets:
            with psycopg.connect(dsn,dbname=db,autocommit=True) as p:
                p.execute("VACUUM (FREEZE)")
        drain(a,c)
    a.execute("CHECKPOINT")
    drain(a,c)
    start=a.execute("select pg_current_wal_insert_lsn()").fetchone()[0]
    original=guard.fence
    positions=[]
    def delayed(conn):
        row=original(conn)
        positions.append(row[1])
        if len(positions)==1:time.sleep(9)
        return row
    outcome="PASS"
    phase="begin"
    try:
        before=guard.begin(c.reader,c.inventory,1,c.key)
        phase="seal"
        guard.fence=delayed
        guard.seal(c.reader,c.inventory,1,c.key,before,backup)
    except guard.Refused as e:outcome=e.code
    finally:guard.fence=original
    end=a.execute("select pg_current_wal_insert_lsn()").fetchone()[0]
    counts[outcome]+=1
    time.sleep(.4)
    kinds=[] if start==end else a.execute("select resource_manager,record_type,count(*) from pg_get_wal_records_info(%s,%s) group by 1,2 order by 1,2",(start,end)).fetchall()
    p=c.reader.execute("SELECT autoanalyze_count,analyze_count FROM pg_stat_user_tables WHERE relname='work'").fetchone()
    print("trial",mode,n,phase,outcome,"auto/manual",*p,"bounds",len(positions),kinds,flush=True)
print("result",mode,dict(counts))
