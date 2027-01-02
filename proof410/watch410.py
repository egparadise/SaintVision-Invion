"""PC3 local Docker. A reboot or loss of Docker still requires operator recovery."""
import json,os,re,subprocess as sp,sys,time
import psycopg

def need(ok):
    if not ok:raise ValueError('guard')

docker=['docker','--host','unix:///var/run/docker.sock']
def run(*a):
    return sp.check_output(a,timeout=55,stderr=sp.DEVNULL,text=True).strip()
def state(cid,image):
    need(re.fullmatch('[0-9a-f]{64}',cid) and re.fullmatch('sha256:[0-9a-f]{64}',image))
    item,=json.loads(run(*docker,'inspect','--type','container',cid))
    need(item['Id']==cid and item['Image']==image and item['Name']=='/saintvision-observer')
    return item['State']
def idle(c):
    need(c.execute("""SELECT NOT EXISTS (SELECT FROM inv.runs WHERE state NOT IN ('succeeded','failed','cancelled'))
        AND NOT EXISTS (SELECT FROM inv.execution_deliveries WHERE phase IN ('queued','uncertain'))
        AND NOT EXISTS (SELECT FROM inv.resource_leases WHERE released_at IS NULL)
        AND NOT EXISTS (SELECT FROM inv.build_execution_intents WHERE status IN ('pending','claimed'))""").fetchone()==(True,))

def quiet(cid,image,dsn):
    def check():
        st=state(cid,image)
        need(st['Status']=='exited' and not st['Running'] and st['ExitCode']==0 and not st['OOMKilled'])
        with psycopg.connect(dsn) as c:
            c.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            idle(c)
            tables=c.execute("SELECT schemaname,tablename FROM pg_tables WHERE schemaname IN ('inv','public') ORDER BY 1,2").fetchall()
            need(('inv','node_probes') in tables)
            counts=[(s,t,c.execute(psycopg.sql.SQL("SELECT count(*) FROM {}").format(psycopg.sql.Identifier(s,t))).fetchone()[0]) for s,t in tables]
            return st['FinishedAt'],counts
    first=check()
    time.sleep(6)
    need(first==check())
    print('OBSERVER_STOPPED_COUNTS_STABLE',flush=True)

def resume(cid,image):
    st=state(cid,image)
    if st['Status']=='exited':run(*docker,'start',cid)
    need(state(cid,image)['Status']=='running')
    print('SAME_OBSERVER_RUNNING',flush=True)

def pause(cid,image,dsn):
    need(state(cid,image)['Status']=='running')
    try:
        run(*docker,'stop','--time','30',cid)
        quiet(cid,image,dsn)
    except BaseException:
        resume(cid,image)
        raise

def fresh(cid,image,dsn,tenant):
    resume(cid,image)
    with psycopg.connect(dsn,autocommit=True) as c:
        c.execute('SET default_transaction_read_only=on')
        at=c.execute('SELECT clock_timestamp()').fetchone()[0]
        for _ in range(45):
            n=c.execute("""SELECT count(DISTINCT p.node_id) FROM inv.node_probes p
              JOIN inv.nodes n USING (tenant_id,node_id) JOIN inv.node_channels h USING (tenant_id,node_id)
              WHERE p.tenant_id=%s AND p.issued_at>%s AND p.consumed_at IS NOT NULL
              AND h.enabled AND n.status='online' AND n.heartbeat_at>%s AND h.recovery_epoch=n.recovery_epoch""",(tenant,at,at)).fetchone()[0]
            st=state(cid,image)
            if n==5 and st['Status']=='running' and st.get('Health',{}).get('Status','healthy')=='healthy':
                print('FIVE_FRESH_PROBES_OK');return
            time.sleep(1)
    raise ValueError('live probes')

if __name__=='__main__':
    try:
        mode,cid,image,tenant=sys.argv[1:]
        need(os.geteuid()==0)
        if mode=='resume':resume(cid,image)
        else:
            dsn=os.environ['INV_READINESS_DSN']
            with psycopg.connect(dsn) as c:
                need(c.execute("SELECT current_database()='saintvision' AND current_user='postgres' AND NOT pg_is_in_recovery()").fetchone()==(True,))
            if mode=='fresh':fresh(cid,image,dsn,tenant)
            elif mode=='quiet':quiet(cid,image,dsn)
            elif mode=='pause':
                # Independent bounded outage, even if the operator shell disappears.
                need(state(cid,image)['Status']=='running')
                with psycopg.connect(dsn) as c:
                    c.execute('SET TRANSACTION READ ONLY')
                    idle(c)
                run('systemd-run','--on-active=120min','--unit=sv410-'+cid,'/usr/bin/docker','--host','unix:///var/run/docker.sock','start',cid)
                pause(cid,image,dsn)
            else:raise ValueError()
    except Exception as e:
        print('STOP_OBSERVER_GUARD',type(e).__name__);sys.exit(2)
