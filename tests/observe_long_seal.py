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

import node_first_record_command as cli
seconds=int(os.environ["SECONDS_TEST"])
case=os.environ["CASE_TEST"]
assert seconds in (120,240,300,600) and case in ('scan','gap')
timing=os.environ["TIMING"]
if timing=="near":
    time.sleep(205)
t0=time.monotonic()
with database() as c:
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
    assert a.execute("SHOW autovacuum_naptime").fetchone()[0] in ("1min","60s")
    assert a.execute("SELECT current_setting('archive_mode'),current_setting('archive_timeout')::interval=interval '300 seconds',current_setting('checkpoint_timeout')::interval=interval '300 seconds'").fetchone()==("on",True,True)
    def lsn():
        return a.execute("select pg_current_wal_insert_lsn()").fetchone()[0]
    def archived():
        count,failed,done=a.execute("select archived_count,failed_count,last_archived_wal from pg_stat_archiver").fetchone()
        assert not failed
        return count,done
    for n in range(1,2):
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

        # Observe before any baseline, with writers still fenced. Never shift a captured boundary.
        expected=a.execute("SELECT pg_walfile_name(pg_current_wal_insert_lsn())").fetchone()[0]
        old=archived()[0]
        if timing=="switch":
            assert a.execute("SELECT pg_walfile_name(pg_switch_wal())").fetchone()==(expected,)
        if timing in ("switch","natural"):
            limit=time.monotonic()+335
            while archived()[1]!=expected:
                assert time.monotonic()<limit
                time.sleep(1)
            assert archived()[0]>old
        ready=time.monotonic()-t0
        pre=lsn()
        for tries in range(1,4):
            time.sleep(30)
            settled=lsn()
            time.sleep(10)
            if quiet(a,c) and lsn()==settled:break
        else:raise AssertionError("no quiet interval")
        start=lsn()
        def classify(x,y):
            if x==y:return []
            with a.transaction():
                return a.execute("select resource_manager,record_type,count(*) from pg_get_wal_records_info(%s,%s) group by 1,2 order by 1,2",(x,y)).fetchall()
        print("ready",timing,case,seconds,round(ready,1),tries,classify(pre,start),flush=True)
        positions=[]
        def observe(conn):
            row=guard.fence(conn)
            positions.append(row)
            if case=='scan' and len(positions)==1:
                until=time.monotonic()+seconds
                while time.monotonic()<until:
                    time.sleep(max(0,min(5,until-time.monotonic())))
                    conn.execute("SELECT 1")
            return row
        phase='begin'
        outcome='PASS'
        single=False
        with tempfile.TemporaryFile() as backup:
            backup.write(os.urandom(512))
            backup.flush()
            try:
                before=guard.begin(c.reader,c.inventory,1,c.key)
                prior=guard.authentic(c.key,b"before-backup",before)
                phase='seal'
                if case=='gap':time.sleep(seconds)
                guard.backup_hash(backup)
                with c.reader.transaction():
                    c.reader.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                    c.reader.execute("SET LOCAL search_path TO pg_catalog")
                    c.reader.execute("SET LOCAL row_security TO off")
                    c.reader.execute("SET LOCAL timezone TO 'UTC'")
                    c.reader.execute("SET LOCAL lock_timeout TO '3s'")
                    state=guard._sample_tables(c.reader,c.inventory,1,c.key,observe,first_record=True,prior=prior)
                    guard.compare(prior,state)
            except guard.Refused as exc:
                outcome=exc.code
                window=getattr(exc,'scan_window',None)
                if outcome=='INTERVENING_WAL':
                    window=(prior["db"],prior["wal"],positions[0][1])
                if window:
                    with a.transaction():
                        a.execute("SET TRANSACTION READ ONLY")
                        single=cli.single_standby_record(a,window)
        end=a.execute("select pg_current_wal_insert_lsn()").fetchone()[0]
        time.sleep(.5)
        kinds=classify(start,end)
        print("archive",timing,case,seconds,archived()[0]-old,archived()[1]==expected,flush=True)
        assert archived()[0]>old
        print("trial",case,seconds,n,phase,outcome,"single",single,"elapsed",round(time.monotonic()-t0,1),kinds,flush=True)
        if outcome=='PASS' or not (outcome=='INTERVENING_WAL' or single):break
    print("result",case,seconds,n,outcome,"within900",time.monotonic()-t0<900)
