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
    return result
def checked(c,p,pin):
    expected=json.loads(raw(p,pin))
    need(inspect(c)==expected)
    return expected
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
    if phase!='verify':folders(Path('/var/lib/sv-old-stack'),Path('/var/lib/saintvision'),e,Path.cwd()/'deploy/release/prepare-workspace-data.sh')
    if phase in ('start','verify'):config(Path(e['DIR']))
    with psycopg.connect(e['INV_MIGRATION_DSN'].replace('postgresql+psycopg:','postgresql:',1)) as c:
        c.execute('set transaction isolation level repeatable read read only')
        checked(c,e['SPACE_RECORD'],e['SPACE_PIN'])
        need(c.execute('select tenant_id::text,kill_switch from inv.tenant_controls').fetchall()==[(e['MOVE_TENANT'],True)])
        need(c.execute('select epoch::text from inv.control_epoch where singleton').fetchall()==[(e['INV_RECOVERY_EPOCH'],)])
        need(c.execute('select version_num from public.alembic_version').fetchall()==[('0074_device_withdrawal' if phase in ('ready','upgrade') else '0091_single_operator_approval',)])
        need(c.execute("select system_identifier::text,current_database(),oid::text from pg_control_system(),pg_database where datname=current_database() and not pg_is_in_recovery()").fetchall()==[(e['MOVE_SYSTEM'],'saintvision',e['MOVE_OID'])])
    print('REPLACE_OK')
if __name__=='__main__':
    try:main()
    except Exception as exc:raise SystemExit('STOP replace '+type(exc).__name__) from None
