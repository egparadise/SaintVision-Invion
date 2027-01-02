"""Reopen the existing API only, after a verified S4-api backup. Run with python -IB."""
import hashlib,json,os,re,shlex,stat,subprocess,sys,tempfile,time
from pathlib import Path
import psycopg
HOME=Path('/var/lib/saintvision-old-runs')
PIN='6462141b4c6362ff32ea45c9ab17884340b03786404dba26fb60fcbcc755736e'
def need(x):
    if not x:raise ValueError('resume stopped')
def sha(b):return hashlib.sha256(b).hexdigest()
def read(path,pin):
    st=path.lstat()
    need(path.is_absolute() and path.resolve()==path and st.st_uid==0 and st.st_nlink==1 and st.st_mode==stat.S_IFREG|0o600)
    raw=path.read_bytes()
    need(sha(raw)==pin)
    return raw
def fields(b):
    out={}
    for row in b.decode().splitlines():
        if not row.strip() or row.lstrip().startswith('#'):continue
        key,sep,value=row.removeprefix('export ').partition('=')
        need(sep and key not in out and re.fullmatch('[A-Z][A-Z0-9_]*',key))
        out[key],=shlex.split(value)
    return out
def command(*args):
    return subprocess.check_output(args,text=True,timeout=120,stderr=subprocess.DEVNULL).strip()
def box(name):
    info,=json.loads(command('docker','inspect','--type','container','saintvision-'+name))
    return info
def durable(path,data,prior=None):
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        os.fchmod(f.fileno(),0o600);f.write(data);f.flush();os.fsync(f.fileno())
    try:
        if prior is None:os.link(f.name,path)
        else:
            read(path,prior);os.replace(f.name,path)
    finally:Path(f.name).unlink(missing_ok=True)
    fd=os.open(path.parent,os.O_DIRECTORY|os.O_RDONLY|os.O_NOFOLLOW)
    try:os.fsync(fd)
    finally:os.close(fd)
def run():
    import fcntl
    need(os.geteuid()==0 and HOME.resolve()==HOME and HOME.stat().st_uid==0 and HOME.stat().st_mode==stat.S_IFDIR|0o700)
    lock=os.open(HOME,os.O_DIRECTORY|os.O_RDONLY|os.O_NOFOLLOW)
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    card,card_sha,env_sha,prior_sha,tool,d,pin,newcard=sys.argv[1:]
    card,tool,d,newcard=map(Path,(card,tool,d,newcard))
    need(newcard.is_absolute() and newcard.name not in ('','.','..') and newcard.parent.resolve()==newcard.parent)
    need(not os.path.lexists(newcard) and newcard.parent==card.parent and newcard.parent.stat().st_uid==0 and newcard.parent.stat().st_mode==stat.S_IFDIR|0o700)
    need(not any(os.path.lexists(HOME/n) for n in ['s7-started','s7-checked']))
    raw=read(card,card_sha);cfg=fields(raw)
    need(cfg['SPACE']=='replace' and Path(cfg['RECEIPT'])!=d/'receipt.json')
    env=fields(read(Path(cfg['NEW_ENV']),env_sha))
    stamp=HOME/'api-start.json'
    saved=read(stamp,prior_sha);old=json.loads(saved)
    need(old['installation']==cfg['INSTALL_PIN'] and old['archive']==cfg['OLD_RUNS_PIN'] and old['epoch']==env['INV_RECOVERY_EPOCH'])
    need(old['oid']==cfg['MOVE_OID'] and old['system']==cfg['MOVE_SYSTEM'])
    api=box('control-plane')
    need(api['Id']==old['container'] and api['State']['StartedAt']==old['started'] and api['State']['Status']=='exited' and api['Image']==cfg['CONTROL_PLANE_ID'])
    read(tool,PIN);read(d/'receipt.json',pin)
    values={k:env[k] for k in ('INV_POSTGRES_VOLUME','INV_MINIO_VOLUME','INV_MINIO_IMAGE','INV_RECOVERY_EPOCH')}
    values.update(PATH='/usr/bin:/bin',HOME='/root',API_CARD=str(card),API_CARD_SHA=card_sha,API_ENV_SHA=env_sha,API_CONTAINER=api['Id'],API_ENV=cfg['NEW_ENV'],APPROVED_SHA=cfg['APPROVED_SHA'],REPO=cfg['REPO'],PGSERVICEFILE='/root/sv-backup-db/service.conf',PGPASSFILE='/root/sv-backup-db/pass')
    expected=json.loads(read(Path(cfg['SPACE_RECORD']),cfg['SPACE_PIN']))['nodeHistory']
    def baseline():
        with psycopg.connect('service=sv_backup',connect_timeout=5) as conn:
            conn.execute('set transaction isolation level repeatable read read only')
            conn.execute("set local timezone='UTC'")
            conn.execute("set local datestyle='ISO, YMD'")
            nodes=conn.execute('select tenant_id::text,node_id,status,recovery_epoch::text,heartbeat_at::text from inv.nodes order by 1,2').fetchall()
            need(expected==[len(nodes),sha(json.dumps(nodes).encode())] and len(nodes)==4)
            row,=conn.execute("select system_identifier::text,oid::text,(select epoch::text from inv.control_epoch where singleton),(select tenant_id::text from inv.tenant_controls),(select kill_switch from inv.tenant_controls) from pg_control_system(),pg_database where datname=current_database() and not pg_is_in_recovery()").fetchall()
            need(row[:4]==(old['system'],old['oid'],old['epoch'],cfg['MOVE_TENANT']) and type(row[4]) is bool)
            return (row,conn.execute("select to_jsonb(r) from inv.runs r where state not in ('succeeded','failed','cancelled') order by tenant_id,run_id").fetchall(),conn.execute("select to_jsonb(n) from inv.nodes n order by tenant_id,node_id").fetchall())
    for key in list(os.environ):
        if key.startswith('PG'):del os.environ[key]
    os.environ.update(values)
    before=baseline()
    need(all(x[0]['tenant_id']==cfg['MOVE_TENANT'] for x in before[1]))
    need(len(before[1])==4 and before[2] and all(n['status']=='offline' and n['recovery_epoch']==old['epoch'] for n, in before[2]))
    need(len(before[2])==4)
    fresh=old.copy()
    screen=Path('/usr/local/sbin/sv-screen')
    need(stat.S_ISREG(screen.lstat().st_mode) and screen.stat().st_nlink==1)
    need(screen.resolve()==screen and screen.stat().st_uid==0 and not screen.stat().st_mode&0o022 and sha(screen.read_bytes())=='292ed558bca9c54a210b69693e7f709d35854ec12316138d7449bbff4cd94190')
    need(command('/usr/local/sbin/sv-screen','check')=='SCREEN CLOSED')
    need(api['HostConfig']['PortBindings'].get('8080/tcp')==[dict(HostIp='127.0.0.1',HostPort='8080')])
    for n in ('postgres','minio'):
        b=box(n);need(b['Id']==old[n][0] and b['State']['Running'])
        fresh[n]=[b['Id'],b['State']['StartedAt']]
    def isolation(active):
        need(not any(os.path.lexists(HOME/n) for n in ['s7-started','s7-checked']))
        need(not {'saintvision-worker','saintvision-observer','saintvision-web','control-plane-approval-only'}.intersection(command('docker','ps','-a','--format','{{.Names}}').splitlines()))
        need(command(str(screen),'check')=='SCREEN CLOSED' and not os.path.lexists('/run/sv-screen/authorized_keys'))
        reg=Path('/home/sv-screen/.ssh/registered')
        made=Path('/var/lib/sv-screen/made')
        need(made.resolve()==made and made.stat().st_uid==0 and made.stat().st_mode==stat.S_IFREG|0o600)
        _,line=made.read_bytes().splitlines()
        need(reg.resolve()==reg and reg.read_bytes()==line+b'\n' and command('ssh-keygen','-lf',str(reg)).split()[1]==cfg['SCREEN_KEY_PIN'])
        command('systemctl','is-active','--quiet','ssh.service')
        rows=command('ss','-H','-lntp').splitlines()
        outside=sorted((r.split()[3],sorted(set(re.findall(r'"([^"]+)"',r)))) for r in rows if not r.split()[3].startswith(('127.','[::1]:')))
        need(sha(json.dumps(outside,sort_keys=True).encode())==cfg['LISTEN_PIN'])
        a=box('control-plane')
        need(a['Id']==old['container'] and a['Image']==cfg['CONTROL_PLANE_ID'] and not a['State']['Paused'] and not a['State']['Restarting'])
        if active:need(a['RestartCount']==0 and a['State']['Running'] and a['State']['StartedAt']==now['State']['StartedAt'] and a['State']['Health']['Status']=='healthy')
        else:need(a['State']['Status']=='exited' and a['State']['StartedAt']==old['started'])
        ports=a['NetworkSettings']['Ports'] if active else a['HostConfig']['PortBindings']
        need({k:v for k,v in ports.items() if v}=={'8080/tcp':[dict(HostIp='127.0.0.1',HostPort='8080')]})
        for n in ('postgres','minio'):
            b=box(n)
            need(b['State']['Running'] and not b['State']['Paused'] and not b['State']['Restarting'] and [b['Id'],b['State']['StartedAt']]==fresh[n])
    answer=subprocess.check_output([sys.executable,'-IB',str(tool),'verify',str(d),pin],env=values,cwd=cfg['REPO'],timeout=150,stderr=subprocess.DEVNULL,text=True)
    need(answer.splitlines().count('S4_API_RECEIPT_ACCEPTED')==1)
    need(baseline()==before)
    isolation(False)
    durable(HOME/('attempt-'+prior_sha+'.json'),json.dumps(dict(old=prior_sha,card=card_sha,receipt=pin)).encode())
    command('docker','start',api['Id'])
    initial=box('control-plane')
    need(initial['Id']==api['Id'] and initial['RestartCount']==0 and initial['State']['StartedAt']!=old['started'])
    for _ in range(90):
        now=box('control-plane')
        need(now['State']['StartedAt']==initial['State']['StartedAt'] and now['RestartCount']==initial['RestartCount'])
        need(now['Id']==api['Id'] and now['State']['Running'])
        if now['State']['Health']['Status']=='healthy':break
        time.sleep(1)
    else:raise ValueError('API')
    need(baseline()==before)
    need(not {'saintvision-worker','saintvision-observer','saintvision-web','control-plane-approval-only'}.intersection(command('docker','ps','-a','--format','{{.Names}}').splitlines()))
    for n in ('postgres','minio'):
        b=box(n);need([b['Id'],b['State']['StartedAt']]==fresh[n])
    need(command('/usr/local/sbin/sv-screen','check')=='SCREEN CLOSED')
    need(now['NetworkSettings']['Ports']['8080/tcp']==[dict(HostIp='127.0.0.1',HostPort='8080')])
    isolation(True)
    import http.client
    test=http.client.HTTPConnection('127.0.0.1',8080,timeout=5)
    try:
        test.request('POST','/v1/operations/kill-switch',b'{}',{'Content-Type':'application/json'})
        need(test.getresponse().status==401)
    finally:test.close()
    isolation(True)
    need(baseline()==before)
    fresh['started']=now['State']['StartedAt']
    updated=(json.dumps(fresh,sort_keys=True)+'\n').encode()
    backup=HOME/('api-start-'+prior_sha+'.json')
    if os.path.lexists(backup):read(backup,prior_sha)
    else:durable(backup,saved)
    next_data=''.join(k+'='+shlex.quote(str(d/'receipt.json') if k=='RECEIPT' else value)+'\n' for k,value in cfg.items()).encode()
    durable(newcard,next_data)
    durable(stamp,updated,prior_sha)
    print('S4_API_RESUMED',sha(updated),sha(next_data),'CLOSED' if before[0][4] else 'OPEN')
if __name__=='__main__':
    try:run()
    except Exception as e:raise SystemExit('STOP resume '+type(e).__name__) from None
