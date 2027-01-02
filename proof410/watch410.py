"""PC3 local Docker. A reboot or loss of Docker still requires operator recovery."""
import json,os,re,subprocess as sp,sys,time
import psycopg
from pathlib import Path
from uuid import uuid4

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

def nodes(text):
    parts=text.split(',')
    need(len(parts)==len(set(parts))==5 and all(re.fullmatch(r'nod_[0-9A-HJKMNP-TV-Z]{26}',v) for v in parts))
    return sorted(parts)

def timer(unit):
    return run('systemctl','show',unit,'--all','-p','ActiveState','-p','SubState','-p','LastTriggerUSecMonotonic').splitlines()

def waiting(unit):
    return sorted(timer(unit))==sorted(['ActiveState=active','SubState=waiting','LastTriggerUSecMonotonic=0'])

def same_set(expected,rows):
    return len(expected)==5 and sorted(r[0] for r in rows)==expected

def restart(cid,image,folder):
    # A missing timer or ticket must not prevent restart.
    valid=False
    try:
        saved=json.loads((folder/'pause').read_bytes())
        unit=saved['unit']
        st=state(cid,image)
        valid=(st['Status']=='exited' and st['FinishedAt']==saved['end'] and waiting(unit))
    except Exception:pass
    finally:resume(cid,image)
    need(valid and waiting(unit))
    run('systemctl','stop',unit)
    need(run('systemctl','show',unit,'-p','ActiveState','--value')=='inactive')
    with (folder/'manual').open('x') as f:f.write(state(cid,image)['StartedAt'])
    print('MANUAL_RESTART_VERIFIED',flush=True)

def fresh(cid,image,dsn,tenant,expected):
    resume(cid,image)
    with psycopg.connect(dsn,autocommit=True) as c:
        c.execute('SET default_transaction_read_only=on')
        at=c.execute('SELECT clock_timestamp()').fetchone()[0]
        for _ in range(45):
            n=c.execute("""SELECT DISTINCT p.node_id FROM inv.node_probes p
              JOIN inv.nodes n USING (tenant_id,node_id) JOIN inv.node_channels h USING (tenant_id,node_id)
              WHERE p.tenant_id=%s AND p.issued_at>%s AND p.consumed_at IS NOT NULL
              AND h.enabled AND n.status='online' AND n.heartbeat_at>%s AND h.recovery_epoch=n.recovery_epoch""",(tenant,at,at)).fetchall()
            st=state(cid,image)
            if same_set(expected,n) and st['Status']=='running' and st.get('Health',{}).get('Status','healthy')=='healthy':
                print('FIVE_FRESH_PROBES_OK');return
            time.sleep(1)
    raise ValueError('live probes')

if __name__=='__main__':
    try:
        mode,cid,image,tenant,*args=sys.argv[1:]
        need(re.fullmatch('[0-9a-f]{64}',cid))
        folder=Path('/run/sv410-'+cid)
        need(os.geteuid()==0)
        if mode=='resume':restart(cid,image,folder)
        else:
            dsn=os.environ['INV_READINESS_DSN']
            with psycopg.connect(dsn) as c:
                need(c.execute("SELECT current_database()='saintvision' AND current_user='postgres' AND NOT pg_is_in_recovery()").fetchone()==(True,))
            if mode=='fresh':
                expected=nodes(args[0])
                fresh(cid,image,dsn,tenant,expected)
                saved=json.loads((folder/'pause').read_bytes())
                need(saved['nodes']==expected and saved['tenant']==tenant and saved['image']==image)
                need((folder/'manual').read_text()==state(cid,image)['StartedAt'])
                folder.rename(folder.with_name(folder.name+'-'+uuid4().hex))
                print('OBSERVER_RETURNED')
            elif mode=='quiet':
                saved=json.loads((folder/'pause').read_bytes())
                need(saved['tenant']==tenant and saved['image']==image and waiting(saved['unit']))
                quiet(cid,image,dsn)
                need(state(cid,image)['FinishedAt']==saved['end'] and waiting(saved['unit']))
            elif mode=='pause':
                # Independent bounded outage, even if the operator shell disappears.
                need(state(cid,image)['Status']=='running')
                with psycopg.connect(dsn) as c:
                    c.execute('SET TRANSACTION READ ONLY')
                    idle(c)
                    expected=nodes(args[0])
                    need(same_set(expected,c.execute("SELECT node_id FROM inv.node_channels WHERE tenant_id=%s AND enabled",(tenant,)).fetchall()))
                folder.mkdir(mode=0o700)
                unit='sv410-'+uuid4().hex
                run('systemd-run','--on-active=120min','--unit='+unit,'/usr/bin/docker','--host','unix:///var/run/docker.sock','start',cid)
                unit+='.timer'
                print('WATCH_UNIT',unit,flush=True)
                need(waiting(unit))
                try:
                    pause(cid,image,dsn)
                    end=state(cid,image)['FinishedAt']
                    need(waiting(unit))
                    with (folder/'pause').open('x') as f:
                        json.dump(dict(nodes=expected,image=image,tenant=tenant,unit=unit,end=end),f)
                    print('PAUSE_GUARDED',end,unit)
                except BaseException:
                    resume(cid,image)
                    raise
            else:raise ValueError()
    except Exception as e:
        print('STOP_OBSERVER_GUARD',type(e).__name__);sys.exit(2)
