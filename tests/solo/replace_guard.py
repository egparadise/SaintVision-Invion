"""Read-only replace mode. All messages are independent of record contents."""
import hashlib,json,os,re,stat,sys
from pathlib import Path
from psycopg import sql

EMPTY=("public.workspace_volumes public.artifacts public.data_locations inv.storage_objects "
       "inv.storage_parts inv.result_commitments inv.checkpoints inv.checkpoint_objects "
       "inv.workspace_restores inv.output_ingestions inv.workspace_checkouts "
       "inv.workspace_resumptions inv.workspace_edits").split()
TABLES=['public.workspaces','inv.workspace_starts',*EMPTY]
def need(ok):
    if not ok: raise ValueError("replace guard")
def sha(b):return hashlib.sha256(b).hexdigest()
def raw(p,pin):
    p=Path(p)
    st=p.lstat()
    need(p.is_absolute() and p.resolve()==p and stat.S_ISREG(st.st_mode) and st.st_nlink==1 and st.st_uid==0 and not st.st_mode&0o022)
    data=p.read_bytes()
    need(sha(data)==pin)
    return data
def folders(root,base,env,script):
    old=raw(root/'folders-empty',env['OLD_FOLDERS_SHA']).decode().splitlines()
    new=raw(root/'new-folders',env['NEW_FOLDERS_SHA']).decode().splitlines()
    need(len(old)==6 and old[0]=='OLD_FOLDERS_EMPTY|1' and re.fullmatch(r'API\|[0-9a-f]{64}',old[1]))
    need(old[2]=='MARK|0068_first_workspace_intent '+env['INV_RECOVERY_EPOCH'])
    need(len(new)==7 and new[:4]==['NEW_FOLDERS_EMPTY|1','OLD|'+env['OLD_FOLDERS_SHA'],'RELEASE|'+env['APPROVED_SHA'],'SCRIPT|'+sha(script.read_bytes())])
    seen=set()
    for lines,fresh in [(old[-3:],False),(new[-3:],True)]:
        for line,name in zip(lines,('working','objects','restore')):
            kind,d,*m,where=line.split('|')
            p=Path(d)
            need(kind=='FOLDER' and p.is_absolute() and p.resolve()==p and p.is_dir() and not any(p.iterdir()))
            st=p.stat()
            need(where==f'{st.st_dev}:{st.st_ino}' and where not in seen)
            seen.add(where)
            if fresh:need(p==base/name and m==['65532:65532:700'] and (st.st_uid,st.st_gid,stat.S_IMODE(st.st_mode))==(65532,65532,0o700))
            else:need(not m)
def config(home):
    api=json.loads((home/'api.json').read_bytes())
    worker=json.loads((home/'worker.json').read_bytes())
    need(set(api)=={'identity','business','allowedOrigins','approvalLogin'}|({'configurationReadiness'} if 'configurationReadiness' in api else set()))
    need(set(worker)=={'tenantId','tls','renewal'}|({'outputRoot'} if 'outputRoot' in worker else set()))
    names={'api.json','worker.json','jwks.json','product-receipt.pem','server-ca.pem','server-cert.pem','server-key.pem','renewal-key.pem','renewal-public.json'}
    if 'configurationReadiness' in api:names.add('object-store.json')
    need({x.name for x in home.iterdir()}==names)
    def check(x):
        if isinstance(x,dict):
            for k,v in x.items():
                need(k not in {'workspace','profile','policyVersion','signingKeyFile','destinations'})
                check(v)
        elif isinstance(x,list):
            for v in x:check(v)
    check(api);check(worker)
def inspect(c):
    for setting in ("TimeZone='UTC'","DateStyle='ISO, YMD'","IntervalStyle='postgres'","extra_float_digits=3","bytea_output='hex'","row_security=off","search_path=pg_catalog"):
        c.execute('set local '+setting)
    result={}
    for name in TABLES:
        table=sql.Identifier(*name.split('.'))
        q=sql.SQL("select encode(sha256(convert_to(row_to_json(x)::text,'UTF8')),'hex') from only {} x order by 1").format(table)
        values=c.execute(q).fetchall()
        need(not values or name not in EMPTY)
        result[name]=[len(values),sha(''.join(v[0] for v in values).encode())]
    for workload,snapshot in c.execute('select workload,snapshot from inv.workspace_starts'):
        need(set(workload)<=set('apiVersion kind workloadId tenantId projectId workspaceId targetNodeId imageDigest command resources timeoutSeconds workspaceStart'.split()))
        ref=workload['workspaceStart']
        need(set(ref)<=set('startId stepId inputSha256 inputSizeBytes nodeId profileVersion policyVersion cpuResourceId memoryResourceId'.split()))
        need(ref['inputSha256']==sha(bytes(snapshot)) and ref['inputSizeBytes']==len(snapshot))
        need(not re.search(r'file:|s3:|/(working|objects|restores?)(/|")|checkpoint|dataLocation|objectKey|volumeId|artifactId',json.dumps(workload),re.I))
    nodes=c.execute("select tenant_id::text,node_id,status,recovery_epoch::text,heartbeat_at::text from inv.nodes order by 1,2").fetchall()
    need(nodes and all(x[2]=='offline' for x in nodes))
    result['nodeHistory']=[len(nodes),sha(json.dumps(nodes).encode())]
    return result
def checked(c,p,pin):
    expected=json.loads(raw(p,pin))
    need(inspect(c)==expected)
    return expected
def locked(path,expected):
    info=path.lstat()
    need(path.resolve()==path and stat.S_ISREG(info.st_mode) and info.st_uid==0 and info.st_nlink==1 and stat.S_IMODE(info.st_mode)==0o600)
    need(json.loads(path.read_bytes())==expected)
def services(e,phase):
    import subprocess as sp
    def read(*args):
        return sp.check_output(args,text=True,stderr=sp.DEVNULL,timeout=12).strip()
    running={'ready':0,'upgrade':0,'start':0,'api':1,'worker':1,'observer':2,'verify':3}[phase]
    names=set(read('docker','ps','-a','--format','{{.Names}}').splitlines())
    need(not names.intersection(('saintvision-web','control-plane-approval-only')))
    for i,role in enumerate(('control-plane','worker','observer')):
        name='saintvision-'+role
        need((name in names)==(i<running))
        if i>=running:continue
        box,=json.loads(read('docker','inspect',name))
        need(box['Config']['Labels']['com.docker.compose.project']==e['INV_RELEASE_COMPOSE_PROJECT'])
        need(box['Image']==e[role.upper().replace('-','_')+'_ID'] and box['State']['Running'] and not box['State']['Paused'] and not box['State']['Restarting'])
        if role!='worker':need(box['State']['Health']['Status']=='healthy')
        if not i:
            need(box['NetworkSettings']['Ports']['8080/tcp']==[dict(HostIp='127.0.0.1',HostPort='8080')])
            need(not any(a for key,a in box['NetworkSettings']['Ports'].items() if key!='8080/tcp'))
    if running:
        ident,=json.loads(read('docker','inspect','saintvision-control-plane'))
        api=dict(container=ident['Id'],started=ident['State']['StartedAt'],archive=e['OLD_RUNS_PIN'],system=e['MOVE_SYSTEM'],oid=e['MOVE_OID'],epoch=e['INV_RECOVERY_EPOCH'],installation=e['INSTALL_PIN'])
        for n in ('postgres','minio'):
            data,=json.loads(read('docker','inspect','saintvision-'+n))
            need(data['State']['Running'] and not data['State']['Restarting'] and not data['State']['Paused'])
            api[n]=[data['Id'],data['State']['StartedAt']]
        home=Path('/var/lib/saintvision-old-runs')
        need(home.resolve()==home and home.stat().st_uid==0 and stat.S_IMODE(home.stat().st_mode)==0o700)
        receipt=home/'api-start.json'
        if phase!='api' or os.path.lexists(receipt):
            locked(receipt,api)
    if phase not in ('api','worker'):return
    import http.client
    entries=read('ss','-H','-lntp').splitlines()
    outside=sorted((r.split()[3],sorted(set(re.findall(r'"([^"]+)"',r)))) for r in entries if not r.split()[3].startswith(('127.','[::1]:')))
    need(sha(json.dumps(outside,sort_keys=True).encode())==e['LISTEN_PIN'])
    tool='/usr/local/sbin/sv-screen'
    raw(tool,'292ed558bca9c54a210b69693e7f709d35854ec12316138d7449bbff4cd94190')
    state=read(tool,'check')
    reg=Path('/home/sv-screen/.ssh/registered')
    made=Path('/var/lib/sv-screen/made')
    need(made.stat().st_uid==0 and stat.S_IMODE(made.stat().st_mode)==0o600 and made.resolve()==made)
    _,line=made.read_bytes().splitlines()
    need(reg.resolve()==reg and reg.read_bytes()==line+b'\n')
    need(read('ssh-keygen','-lf',str(reg)).split()[1]==e['SCREEN_KEY_PIN'])
    active=Path('/run/sv-screen/authorized_keys')
    need(state=='SCREEN CLOSED' and not os.path.lexists(active))
    if phase=='worker':return
    conn=http.client.HTTPConnection('127.0.0.1',8080,timeout=5)
    try:
        conn.request('POST','/v1/operations/kill-switch',b'{}',{'Content-Type':'application/json'})
        need(conn.getresponse().status==401)
    finally:conn.close()
    if phase=='api':
        if not os.path.lexists(receipt):
            import tempfile
            with tempfile.NamedTemporaryFile(dir=home,delete=False) as out:
                os.fchmod(out.fileno(),0o600)
                out.write((json.dumps(api,sort_keys=True)+'\n').encode())
                out.flush();os.fsync(out.fileno())
            os.link(out.name,receipt);os.unlink(out.name)
            fd=os.open(home,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            try:os.fsync(fd)
            finally:os.close(fd)
        locked(receipt,api)
        print('API_START_SHA',sha(receipt.read_bytes()))

def pending(c,e,phase):
    end=phase in ('observer','verify')
    closed=phase in ('worker','observer','verify')
    need(c.execute('select tenant_id::text,kill_switch from inv.tenant_controls').fetchall()==[(e['MOVE_TENANT'],closed)])
    if closed:need(c.execute('select approval_mode from inv.tenant_controls').fetchall()==[('single-operator',)])
    need(not c.execute("select 1 from inv.nodes where status is distinct from 'offline' or tenant_id::text<>%s or recovery_epoch::text is distinct from %s or heartbeat_at>=clock_timestamp()-interval '60 seconds'",(e['MOVE_TENANT'],e['INV_RECOVERY_EPOCH'])).fetchone())
    for table,condition in [('inv.resource_leases','released_at is null'),('inv.execution_sessions',"node_state is distinct from 'stopped'"),('inv.execution_deliveries',"phase<>'stopped'"),('inv.tool_claims','true'),('inv.run_attempts','true'),('public.workspace_edit_locks','released_at is null')]:
        if table=='inv.execution_sessions' and phase in ('ready','upgrade'):
            need(c.execute("select to_regclass('inv.execution_sessions') is null").fetchone()==(True,))
            continue
        need(not c.execute('select 1 from '+table+' where '+condition+' limit 1').fetchone())
    home=Path('/var/lib/saintvision-old-runs')
    need(home.resolve()==home and home.stat().st_uid==0 and stat.S_IMODE(home.stat().st_mode)==0o700)
    archives=[]
    for a in home.glob('archive-*.jsonl'):
        st=a.lstat()
        need(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and st.st_uid==0 and stat.S_IMODE(st.st_mode)==0o600)
        if sha(a.read_bytes())==e['OLD_RUNS_PIN']:archives.append(a)
    need(len(archives)==1)
    rows=[json.loads(l) for l in raw(archives[0],e['OLD_RUNS_PIN']).splitlines()]
    old=[x['row'] for x in rows if x['table']=='inv.runs']
    need(sorted(x['state'] for x in old)==['awaiting_approval','draft','draft','draft'])
    need(len({x['run_id'] for x in old})==4)
    need(c.execute("select count(*) from inv.runs where state not in ('succeeded','failed','cancelled')").fetchone()==(0 if end else 4,))
    for r in old:
        need(r['tenant_id']==e['MOVE_TENANT'] and r['attempt']==0)
        current,=c.execute("select to_jsonb(r) from inv.runs r where tenant_id=%s and run_id=%s",(r['tenant_id'],r['run_id'])).fetchone()
        if end:
            r.update(state='cancelled',version=r['version']+1,event_sequence=r['event_sequence']+2,updated_at=current['updated_at'])
        need(all(current[k]==x for k,x in r.items()))
    if closed:
        mark=dict(archive=e['OLD_RUNS_PIN'],system=e['MOVE_SYSTEM'],oid=e['MOVE_OID'],epoch=e['INV_RECOVERY_EPOCH'])
        locked(home/'s7-started',mark)
        if end:locked(home/'s7-checked',mark)
        else:need(not os.path.lexists(home/'s7-checked'))
    else:
        need(not any(os.path.lexists(home/n) for n in ('s7-started','s7-checked')))
    if phase in ('ready','upgrade','start'):need(not os.path.lexists(home/'api-start.json'))
    if phase in ('ready','upgrade','start','api'):
        need(not c.execute('select 1 from inv.approval_requests where expires_at>clock_timestamp()').fetchone())

def main():
    import psycopg
    e=os.environ
    if sys.argv[1]=='record':
        with psycopg.connect('') as c:
            c.execute('set transaction isolation level repeatable read read only')
            need(c.execute('select version_num from public.alembic_version').fetchall()==[('0068_first_workspace_intent',)])
            b=json.dumps(inspect(c),sort_keys=True,separators=(',',':')).encode()
        with open(sys.argv[2],'xb') as f:
            f.write(b);f.flush();os.fsync(f.fileno())
        print('REPLACE_REVIEW',sha(b))
        return
    if sys.argv[1]=='move':
        with psycopg.connect('') as c:
            c.execute('set transaction isolation level repeatable read read only')
            checked(c,e['SPACE_RECORD'],e['SPACE_PIN'])
        print('REPLACE_ROWS_OK')
        return
    old=json.loads(raw(e['OLD_API'],e['OLD_API_PIN']))
    need(isinstance(old['workspace'],dict) and old['workspace'] and old['identity']['tenant_id']==e['MOVE_TENANT'])
    phase=e['S4_PHASE']
    if phase in ('ready','upgrade','start'):folders(Path('/var/lib/sv-old-stack'),Path('/var/lib/saintvision'),e,Path.cwd()/'deploy/release/prepare-workspace-data.sh')
    if phase not in ('ready','upgrade'):config(Path(e['DIR']))
    services(e,phase)
    with psycopg.connect(e['INV_MIGRATION_DSN'].replace('postgresql+psycopg:','postgresql:',1)) as c:
        c.execute('set transaction isolation level repeatable read read only')
        checked(c,e['SPACE_RECORD'],e['SPACE_PIN'])
        pending(c,e,phase)
        need(c.execute('select epoch::text from inv.control_epoch where singleton').fetchall()==[(e['INV_RECOVERY_EPOCH'],)])
        need(c.execute('select version_num from public.alembic_version').fetchall()==[('0074_device_withdrawal' if phase in ('ready','upgrade') else '0091_single_operator_approval',)])
        need(c.execute("select system_identifier::text,current_database(),oid::text from pg_control_system(),pg_database where datname=current_database() and not pg_is_in_recovery()").fetchall()==[(e['MOVE_SYSTEM'],'saintvision',e['MOVE_OID'])])
    print('REPLACE_OK')
if __name__=='__main__':
    try:main()
    except Exception as exc:raise SystemExit('STOP replace '+type(exc).__name__) from None
