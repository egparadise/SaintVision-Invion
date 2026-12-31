from psycopg import sql
import tempfile,os,time,psycopg,collections
from pg_restore_guard import database
import node_restore_guard as guard

mode=os.environ["MODE"]
counts=collections.Counter()
for n in range(1,5):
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
        p.execute("VACUUM (FREEZE, ANALYZE)" if mode=="analyze" else "VACUUM (FREEZE)")
        p.execute("SELECT pg_stat_force_next_flush()")
        if mode=="analyze":
            assert p.execute("SELECT count(*) FROM pg_stat_activity WHERE backend_type='autovacuum worker'").fetchone()==(0,)
        p.execute("CHECKPOINT")
    before=guard.begin(c.reader,c.inventory,1,c.key)
    original=guard.fence
    positions=[]
    def delayed(conn):
        row=original(conn)
        positions.append(row[1])
        if len(positions)==1:time.sleep(9)
        return row
    guard.fence=delayed
    outcome="PASS"
    try:guard.seal(c.reader,c.inventory,1,c.key,before,backup)
    except guard.Refused as e:outcome=e.code
    finally:guard.fence=original
    counts[outcome]+=1
    p=c.reader.execute("SELECT autoanalyze_count,analyze_count FROM pg_stat_user_tables WHERE relname='work'").fetchone()
    print("trial",mode,n,outcome,"auto/manual",*p,"bounds",len(positions),flush=True)
print("result",mode,dict(counts))
