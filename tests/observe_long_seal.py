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
           AND pid NOT IN (pg_backend_pid(),%s)) AND NOT EXISTS (SELECT FROM pg_prepared_xacts)""",(-1,)).fetchone()[0]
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
time.sleep(int(timing))
import node_first_record as record, node_first_record_install as install, secrets, subprocess
from datetime import datetime,timedelta,timezone
with database() as c:
    a=c.admin
    c.reader.close()
    password=secrets.token_urlsafe(32)
    with c.writer() as w:
        w.execute("CREATE SCHEMA sv_transition")
        with w.transaction():install.install(w,"postgres")
        login,reader,_=record.roles(w)
        ident=sql.Identifier(login)
        c.inventory.update({"sv_transition.first_records":"other","sv_transition.admission_successions":"other"})
        w.execute("INSERT INTO public.work SELECT i,'shown','synthetic' FROM generate_series(10,2010) i")
        for k,v in dict(statement_timeout="120s",idle_in_transaction_session_timeout="15s",idle_session_timeout="30s",client_connection_check_interval="1s",tcp_keepalives_idle="10",tcp_keepalives_interval="3",tcp_keepalives_count="3").items():
            w.execute(sql.SQL("ALTER ROLE {} SET {} TO {}").format(ident,sql.Identifier(k),sql.Literal(v)))
    name=sql.Identifier(c.db)
    a.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(name))
    a.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(name,ident))
    a.execute(sql.SQL("ALTER DATABASE {} CONNECTION LIMIT 1").format(name))
    c.gate(True)
    t0=time.monotonic()
    expiry=a.execute("select clock_timestamp()+interval '15 minutes'").fetchone()[0]
    a.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {} VALID UNTIL {}").format(ident,sql.Literal(password),sql.Literal(expiry.isoformat())))
    def remaining():
        return float(a.execute("select extract(epoch from rolvaliduntil-clock_timestamp()) from pg_roles where rolname=%s",(login,)).fetchone()[0])
    def connect():
        return psycopg.connect(c.dsn,user=login,password=password,autocommit=True)
    assert a.execute("show autovacuum").fetchone()==("on",)
    assert a.execute("SHOW autovacuum_naptime").fetchone()[0] in ("1min","60s")
    assert a.execute("SELECT current_setting('archive_mode'),current_setting('archive_timeout')::interval=interval '300 seconds',current_setting('checkpoint_timeout')::interval=interval '300 seconds'").fetchone()==("on",True,True)
    def lsn():
        return a.execute("select pg_current_wal_insert_lsn()").fetchone()[0]
    def archived():
        count,failed,done=a.execute("select archived_count,failed_count,last_archived_wal from pg_stat_archiver").fetchone()
        assert not failed
        return count,done
    try:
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
        def wait_archive(limit):
            while time.monotonic()<limit:
                count,latest=archived()
                if count>old and latest==expected:return
                time.sleep(.5)
            raise TimeoutError("archive not observed")
        try:wait_archive(t0)
        except TimeoutError:pass
        else:raise AssertionError()
        wait_archive(t0+370)
        ready=time.monotonic()-t0
        time.sleep(30)
        settled=lsn()
        assert quiet(a,c)
        time.sleep(10)
        assert quiet(a,c) and lsn()==settled and remaining()>360
        print("ready",timing,case,round(ready,2),round(remaining(),2),flush=True)
        start=lsn()
        begun=time.monotonic()
        def budget(elapsed,left):
            if elapsed>300 or left<=0:raise TimeoutError("no admission")
        for args in [(301,500),(10,0)]:
            try:budget(*args)
            except TimeoutError:pass
            else:raise AssertionError()
        with connect() as r:before=record.baseline(r,c.inventory,1,c.key)
        orig=record.in_window
        def delayed(*args):
            result=orig(*args)
            if case=="scan" and not getattr(delayed,"once",False):
                delayed.once=True
                while time.monotonic()-begun<299.5:
                    time.sleep(max(0,min(4,299.5-(time.monotonic()-begun))))
                    args[0].execute("SELECT 1")
            return result
        with tempfile.TemporaryFile() as backup:
            subprocess.run(["pg_dump","--no-password","--format=custom","--role",reader],stdout=backup,check=True,timeout=40,env=dict(os.environ,PGUSER=login,PGPASSWORD=password,PGHOST=a.info.host,PGPORT=str(a.info.port),PGDATABASE=c.db))
            if case=="gap":time.sleep(max(0,299.5-(time.monotonic()-begun)))
            record.in_window=delayed
            with connect() as r:
                sealed=record.seal(r,c.inventory,1,c.key,before,backup)
                with record.measured(r,c.inventory,1,c.key,writing=True,prior=sealed["body"]["state"]) as (state,names):
                    guard.compare(sealed["body"]["state"],state)
                    assert orig(r,login)[1]==state["wal"]
                    guard.recheck_sequences(r,state,c.key)
            elapsed=time.monotonic()-begun
            budget(elapsed,remaining())
            assert start==lsn()
            print("result",timing,case,round(elapsed,3),round(time.monotonic()-t0,3),round(remaining(),3),"unchanged",flush=True)
    finally:
        end=lsn()
        a.execute(sql.SQL("ALTER ROLE {} NOLOGIN PASSWORD NULL").format(ident))
        assert not a.execute("select rolcanlogin from pg_roles where rolname=%s",(login,)).fetchone()[0]
        if "start" in locals() and start!=end:
            time.sleep(.6)
            print("before cleanup",a.execute("select resource_manager,record_type,count(*) from pg_get_wal_records_info(%s,%s) group by 1,2",(start,end)).fetchall())
