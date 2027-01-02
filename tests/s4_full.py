import os,sys,traceback,time,inspect,textwrap,shlex,subprocess as sp,re,json,hashlib
from pathlib import Path
from types import SimpleNamespace as NS
from uuid import uuid4
import psycopg
import pg_founding_handover as h
import failed_upgrade as fu
driver=Path(os.environ['DRIVER'])
now=time.monotonic
start=last=now()
def log(*args):
    global last
    stamp=now()
    print(round(stamp-start,3),*args,'step',round(stamp-last,3),file=metrics,flush=True)
    last=stamp
metrics=os.fdopen(3,'w')
def fail(t,e,tb):
    log('FAIL',getattr(globals().get('realm'),'facts',{}).get('step','noidp'),t.__name__,[(Path(x.filename).name,x.lineno) for x in traceback.extract_tb(tb)[-6:]],getattr(e,'sqlstate',None))
sys.excepthook=fail
assert os.getuid()==0 and os.environ['RUNNER_ENVIRONMENT']=='github-hosted'
os.umask(0o077)
exec(Path('tests/release_journey.py').read_text().split("command('python','tools/prepare_server_config.py'")[0])
root=tmp_path
env=os.environ
def put(p,v):
    with p.open('wb' if p.name.startswith('terminal-') else 'xb') as f:f.write(v)
def run(*args,env=None,stdin=None,reject=False):
    r=sp.run(args,timeout=1200 if any(Path(str(a)).name.startswith('field-193') for a in args) else 240,input=stdin,capture_output=True,text=True,env=env)
    if bool(r.returncode)!=reject:
        for item in (driver/'founding_blocks').glob('*.bash'):
            loc=[i for i,line in enumerate(item.read_text().splitlines(),1) if any(len(m)>5 and m in r.stdout+r.stderr for m in re.findall(r'["\x27]([^"\x27]+)["\x27]',line) if any(ord(k)>127 for k in m))]
            if loc:log(item.stem,loc[:7])
        log('docker-diagnosis',[key for key in ('no space left','cgroup','cpu quota','quota period','cpu controller','limit','permission denied','oci runtime','runc create','failed to mount','namespace','read-only file system','cannot join','address already','operation not permitted','no such file','tmpfs','network mode','memory swappiness','invalid argument','not supported','not enabled','cpus','not running','device or resource busy') if key in r.stderr.lower()])
        log('codes',[(i,n) for i,n in enumerate(['GAP','S0_DECISION','Permission denied','Connection refused','not found','unhealthy','docker','mismatch','address already in use','port is already allocated','CANDIDATE','previous','preflight','INV_RECREATE_DATA','07','redirect','--manifest']) if n in (r.stdout+r.stderr)])
        log('command',Path(args[0]).name,r.returncode,re.findall(r'line \d+|STOP target \w+|STOP 01b \w+|[A-Za-z]+Error|ERROR:  [a-z]+|Stopped: \w+ \w+:\d+|[A-Z_]{6,}_OK',r.stdout+r.stderr)[-8:])
        if r.returncode==1 and "중단: saintvision-control-plane이 아직 켜져 있습니다" in r.stderr:
            raise RuntimeError('pending-control-plane')
        raise RuntimeError()
    return r.stdout+r.stderr
from card25_real_login import RealLogin
from official_install import served_prod_app,free_port
from inv.identity import public_subject
from fastapi import FastAPI
import pytest
env['INV_LOGIN_SECRET_VALUES']=str(root/'secrets-local')
auth=root/'auth'
auth.mkdir()
port=free_port()
realm=RealLogin.__new__(RealLogin)
realm.__init__(auth,port,pytest.MonkeyPatch())
origin,issuer=realm.origin,realm.issuer
login_app=FastAPI()
realm.add_return_address(login_app)
callback=served_prod_app(login_app,port,realm.tls['portal.test'])
callback.__enter__()
pw=sync_playwright().start()
realm.browser=pw.chromium.launch(headless=True,env={**env,'HOME':str(realm.home)})
jwt_fix=NS(issuer=issuer,audience=realm.audience,subject=lambda actor:public_subject(issuer,realm.subject(actor)),token=lambda **kwargs:realm._ask_token('requester'))
shutil.copyfile(realm.path,bundle/'jwks.json')
log('keycloak-tls-ready')
api=json.loads(api_config_path.read_bytes())
api['identity'].update(issuer=issuer,audience=jwt_fix.audience,client_ids=['sv-portal'])
api['workspace']['profile']={k:v for k,v in profile_dict.items() if k in 'version images executables max_cpu_millis max_memory_bytes max_timeout_seconds allow_terminal'.split()}
api_config_path.write_text(json.dumps(api))
setup=inspect.getsource(fu.previous).split('    run(*compose, "stop"')[0].replace('del api["workspace"]','pass').replace('("jwks.json",','("sign.key","ca.pem","client.key","client.pem","jwks.json",').replace('("tenantId", "tls")','("tenantId", "tls","outputRoot")')
if env['CASE']=='later':
    setup=setup.replace('    pass\n','    del api["workspace"]\n').replace('"sign.key","ca.pem","client.key","client.pem",','')
setup=setup.replace('"--sub", "requester"', '"--sub", realm.subject("requester")')
ns=dict(vars(fu),realm=realm)
exec(setup,ns)
log('old-build')
def prev(*args,**kwargs):
    if args[:2]==('docker','compose'):
        override=root/'prior-images.json'
        services=json.loads(override.read_bytes())
        for service,trees in [('worker',['objects']),('control-plane',['working','objects','restore'] if env['CASE']!='later' else [])]:
            services['services'][service]['volumes']=[dict(type='bind',source='/var/lib/saintvision/'+tree,target='/var/lib/saintvision/'+tree) for tree in trees]
        override.write_text(json.dumps(services))
    log('old-step',Path(args[0]).name,len(args))
    r=sp.run(args,**kwargs,capture_output=True,text=True,timeout=260)
    if r.returncode:
        for service in ('control-plane','worker'):
            logs=sp.run(['docker','logs','--tail','80','saintvision-'+service],capture_output=True,text=True)
            log(service,re.findall(r'[A-Za-z]+Error|line [0-9]+|unhealthy|Permission denied|DomainError|[A-Z]{3,5}-[0-9]{4}',logs.stderr+logs.stdout)[-14:])
        log('old-failure',re.findall(r'[A-Za-z]+Error|line [0-9]+|unhealthy|Permission denied|address already in use',r.stderr)[-10:])
        raise RuntimeError()
ns['run']=prev
ns['previous'](root,bundle,jwt_fix,owner_dsn,Path('/root/old74'))
log('old-verified')
def readapi():
    with httpx.Client(base_url='http://127.0.0.1:8080') as cl:
        hd=dict(Authorization='Bearer '+jwt_fix.token(claims={'client_id':'sv-portal'}))
        assert cl.get('/v1/session').status_code==401
        resp=cl.get('/v1/session',headers=hd)
        assert resp.status_code==200 and resp.json()['subjectId']==jwt_fix.subject('requester')
        projects=cl.get('/v1/projects',headers=hd)
        assert projects.status_code==200 and fu.PROJECT in projects.text
        return hd
readapi()
log('old-session')
# Separate read-only negative case against the untouched historical fixture, before S0.
with psycopg.connect(owner_dsn) as con:
    proj=new_id('prj')
    con.execute('insert into inv.projects values(%s,%s)',(tenant_id,proj))
    for _ in range(4):
        rid=new_id('run')
        con.execute('insert into inv.runs(tenant_id,project_id,run_id) values(%s,%s,%s)',(tenant_id,proj,rid))
    for status in ['validated','planned','awaiting_approval']:
        con.execute('update inv.runs set state=%s,version=version+1 where tenant_id=%s and run_id=%s',(status,tenant_id,rid))
mode="later" if env["CASE"]=="later" else "keep"
for_target=dict(env,SPACE=mode,CONTROL_PLANE_ID=env['BACKEND'],INV_AUDIT_DSN=owner_dsn)
probe=(driver/'01b-step.sh').read_text().split("python -I -B - <<'PY'\n")[1].split('\nPY\n')[0]
def target(role=None,dsn=None):
    out=run(sys.executable,'-IB','-',stdin=probe,env=for_target if not role else dict(for_target,**{'INV_'+role+'_DSN':dsn}),reject=bool(role))
    if role:assert 'STOP target '+('migration' if role=='MIGRATION' else 'session') in out
target()
other=owner_dsn.rsplit('/',1)[0]+'/postgres'
target('MIGRATION',other)
target('AUDIT',other)
database=h.conninfo_to_dict(owner_dsn)['dbname']
run('docker','run','--rm','-d','--name','s4-other','--network',env['INV_RELEASE_COMPOSE_PROJECT']+'_saintvision-net','-e','POSTGRES_PASSWORD','-e','POSTGRES_DB','-p','127.0.0.1:5433:5432','postgres:16-alpine',env=dict(env,POSTGRES_DB=database))
for i in range(60):
    if not sp.call(['docker','exec','s4-other','pg_isready','-h','127.0.0.1','-U','postgres']):break
    time.sleep(1)
target('MIGRATION',owner_dsn.replace(':5432/',':5433/'))
target('AUDIT',owner_dsn.replace(':5432/',':5433/'))
target('RUNTIME',owner_dsn.replace('127.0.0.1','s4-other'))
target('BUSINESS',owner_dsn.replace('127.0.0.1','s4-other'))
run('docker','rm','-f','s4-other')
log('targets-verified')
old=Path('/etc/saintvision/upload/previous.env')
old.parent.mkdir(parents=True)
settings={k:v for k,v in env.items() if k.startswith(('INV_','MINIO_ROOT_','POSTGRES_PASSWORD','SAINTVISION_')) and not k.startswith(('INV_LOGIN_','INV_RELEASE_BACKUP','INV_MIGRATION','INV_RELEASE_EXECUTE','INV_RELEASE_APPROVED','INV_RELEASE_SOURCE'))}
available=json.loads(run('docker','image','inspect','-f','{{json .RepoDigests}}',env['INV_MINIO_IMAGE']))
expected=env['INV_MINIO_IMAGE']
if expected not in available:
    raise ValueError('live MinIO digest differs')
settings.update(GITHUB_ACTIONS='true',INV_CONFIG_VOLUME='prior_api',INV_WORKER_CONFIG_VOLUME='prior_worker',INV_ROLLBACK_CONFIG_VOLUME='prior_api',INV_ROLLBACK_WORKER_CONFIG_VOLUME='prior_worker',INV_ROLLBACK_LOCAL_MODELS='0',INV_LOCAL_MODELS='0')
def render(v):return ''.join(k+'='+shlex.quote(str(x))+'\n' for k,x in v.items()).encode()
put(old,render(settings))
live=root/'login/admin.dsn'
live.parent.mkdir()
put(live,(runtime_dsn+'\n').encode())
ns=dict(vars(h),BLOCKS=driver/'founding_blocks')
src=inspect.getsource(h.Handover.block).replace('else "none",\n            SERVICE=', 'else self.after if step=="restore" else "none",\n            SERVICE=').replace('if installer else []','if installer or step=="restore" else []').replace('{"install":','{"restore":"ADMIN_DSN_RESTORED","install":')
exec(textwrap.dedent(src),ns)
exec(textwrap.dedent(inspect.getsource(h.Handover.install)).replace('upgrade(self.r.owner, HEAD)','pass'),ns)
class Driver(h.Handover):
    block=ns['block']
    install=ns['install']
a=Driver(NS(tmp=root,tenant=tenant_id,epoch=epoch_id,owner=owner_dsn,put=put),NS(dsn=live))
log('read-login')
def block(n,**v):
    values=dict(REPO=Path.cwd(),PYTHON_BIN=sys.executable,APPROVED_SHA=env['PRODUCT'],PRIVATE=root)
    values['ENV_FILE']=old
    values.update(v)
    s=''.join((driver/'founding_blocks'/('NB-'+key+'.bash')).read_text() for key in ['T0','T1',n])
    s=re.sub(r"([A-Z_0-9]+)='(?:<[^'>]+>|/opt/saintvision/venv/bin/python)'",lambda m:m[1]+'='+shlex.quote(str(values[m[1]])),s)

    s=s.replace('S4DB',database)
    s=s.replace('{{C19_PC3_RESTORE_SHA256}}',h.sha(Path('tools/pc3_restore.py')))
    args=[Path('/root/restore'),sys.executable,values.get('BACKUP'),a.role] if n=='51a' else [Path('/root/restore'),sys.executable,values.get('BACKUP'),env['INV_POSTGRES_IMAGE_ID'],values.get('PIN'),a.role] if n=='51b' else [Path('/root/restore'),sys.executable,values.get('BACKUP')] if n=='54a' else [Path('/root/restore'),values.get('BACKUP')] if n=='54b' else []
    if n=='restore':s=re.sub(r"([A-Z_0-9]+)=''",lambda m:m[1]+'='+shlex.quote(str(values[m[1]])),s)
    for item in args:s=re.sub(r"'<[^']+>'",shlex.quote(str(item)),s,count=1)
    f=root/('field-'+n+uuid4().hex)
    put(f,s.encode())
    out=run('bash',f,env=h.clean())
    log('NB-'+n)
    return out
cfg=dict(OLD_ENV=old,IMAGE=env['BACKEND'],ORIGIN=origin,POLICY='journey-policy:1',PROFILE=profile.version,SPACE=mode,BUSINESS='keep',MINIO='none',STORE='local',STORE_KEY='none',CA=bundle/'ca.pem',CERT=bundle/'client.pem',KEY=bundle/'client.key',PRODUCT=root/'receipt.pem',JWKS=bundle/'jwks.json',DSN_FILE=dsn,DIR=root/'settings',NEW_ENV=root/'candidate.env',API_VOLUME='candidate_api',WORKER_VOLUME='candidate_work')
put(cfg['PRODUCT'],Ed25519PrivateKey.generate().private_bytes(Encoding.PEM,PrivateFormat.PKCS8,NoEncryption()))
legacy=root/'previous.json'
m=json.loads(legacy.read_bytes())
m['services']['minio']['repoDigest']=settings['INV_MINIO_IMAGE']
m.update(sourceSha=env['PRODUCT'],alembicVersion=h.HEAD)
ids={}
for service in ['control-plane','worker','observer']:
    image=run('docker','image','inspect','-f','{{.Id}}',env['INV_RELEASE_COMPOSE_PROJECT']+'-'+service).strip()
    m['services'][service]=dict(container='saintvision-'+service,imageId=image)
    ids[service.upper().replace('-','_')+'_ID']=image
manifest=root/'candidate.json'
put(manifest,json.dumps(m).encode())
card=root/'card'
receipt=root/'workspace.original/receipt.json'
fields=dict(**ids,SPACE=mode,APPROVED_SHA=env['PRODUCT'],MANIFEST_SHA256=h.sha(manifest),REPO=Path.cwd(),PYTHON_BIN=sys.executable,CANDIDATE=manifest,OLD_ENV=old,LEGACY=legacy,NEW_ENV=cfg['NEW_ENV'],DIR=cfg['DIR'],ORIGIN=origin,ISSUER=issuer,RECEIPT=receipt,MIGRATION_FILE=root/'migration',AUDIT_FILE=root/'audit')
put(fields['MIGRATION_FILE'],env['INV_MIGRATION_DSN'].encode())
put(fields['AUDIT_FILE'],owner_dsn.encode())
def phase(name,*args,reject=False):
    out=run('bash',driver/'01b-step.sh',name,card,*args,env=dict(PATH=env['PATH'],HOME='/root'),reject=reject)
    log(name,'refused' if reject else 'accepted')
    return out
put(card,render(dict(fields,SPACE='keep' if mode=='later' else 'later')))
assert 'STOP 01b S0 workspace' in phase('pins',reject=True)
card.write_bytes(render(fields))
phase('pins')
for field in ['INV_CONFIG_VOLUME','INV_WORKER_CONFIG_VOLUME']:
    altered=root/field
    put(altered,render(dict(settings,**{field:'another_volume'})))
    card.write_bytes(render(dict(fields,OLD_ENV=altered)))
    assert 'STOP 01b prior volume' in phase('pins',reject=True)
card.write_bytes(render(fields))
if mode=='later':
    marker=Path('/var/lib/saintvision/objects/test-marker')
    put(marker,b'x')
    assert 'STOP 01b existing workspace data' in phase('pins',reject=True)
    marker.unlink()
assert 'S0_DECISION SPACE='+mode+' BUSINESS=keep STORE=local' in block('184',STEP='check',**cfg)


assert 'ENV_COMPLETE' in block('184',STEP='env',**cfg)
assert 'saintvision-observer' not in run('docker','ps','-a','--format','{{.Names}}').splitlines()
log('observer-absent')
nb=root/'release_receipt.py'
put(nb,(driver/'founding_blocks/receipt.in').read_bytes().replace(b'S4DB',database.encode()))
assert h.sha(nb)=='e01ed75fe61229887a6564fb3b039ce4d497eafcae000653c683bee61f39f807'
put(Path('/root/.pg_service.conf'),a.service.read_bytes())
put(Path('/root/.pgpass'),a.password.read_bytes())
# Injected as test driver functions only. Terminal functions and blocks are read from source.
def console(n,who,values,remote=False):
    script=(driver/'founding_blocks/NB-T0.bash').read_text()+'\n'+(driver/'founding_blocks'/('NB-'+n+'.bash')).read_text()
    for value in values:
        script,count=re.subn(r"'<[^']+>'",lambda _:shlex.quote(str(value)),script,count=1)
        assert count==1
    script=script.replace('{{C19_PC3_RESTORE_SHA256}}',h.sha(Path('tools/pc3_restore.py')))
    assert not re.search(r"'<[^']+>'",script)
    cmd=['docker','exec','-i','-u',who,'-w','/home/restore' if who=='restore' else '/root','pc4','bash','-c',script] if remote else ['runuser','-u',who,'--','bash','-c',script]
    log('begin-'+n)
    out=run(*cmd)
    log('exit0-'+n)
    return out

def hand(path,names):
    out=Path(run("runuser","-u","sender","--","mktemp","-d","/home/sender/send.XXXXXXXX").strip())
    for name in names:
        run("install","-o","sender","-g","sender","-m","600",path/name,out/name)
        assert h.sha(path/name)==h.sha(out/name)
    return out

def restore_pc4(backup,pin):
    work=console('work','restore',[],True).splitlines()[0]
    out=hand(backup,['manifest.json','snapshot.dump'])
    console('send','sender',[out,'pc4',work])
    im=env['INV_POSTGRES_IMAGE_ID']
    with sp.Popen(['docker','save',im],stdout=sp.PIPE,stderr=sp.DEVNULL) as save:
        sp.run(['docker','exec','-i','pc4','docker','load'],stdin=save.stdout,stdout=sp.DEVNULL,check=True)
        assert save.wait()==0
    result=console('54b','restore',[work,env['PRODUCT'],pin,im,'/opt/tools/bin/python','','/home/restore/product',work+'/copy'],True)
    rp,=[x.removeprefix('저장: ') for x in result.splitlines() if x.startswith("저장: ")]
    digest=run('docker','exec','-u','restore','pc4','sha256sum',rp).split()[0]
    folder=Path(console('return','sender',['pc4',work,rp,digest]).splitlines()[0])
    p=folder/'restore-result.json'
    assert h.sha(p)==digest
    return p

def store_pc4(path,pin):
    out=hand(Path(path).parent,['release.tar.age'])
    dest=run('docker','exec','pc4','mktemp','-d','/root/custody/box.XXXXXXXX').strip()
    work=run('docker','exec','-u','restore','pc4','mktemp','-d','/home/restore/in.XXXXXXXX').strip()
    run("runuser","-u","sender","--","scp","-B","-o","StrictHostKeyChecking=yes","-o","UpdateHostKeys=no",out/'release.tar.age','pc4:'+work+'/')
    run('docker','exec','pc4','install','-m600',work+'/release.tar.age',dest+'/release.tar.age')
    return console('193custody','root',[dest,'/root/custody/identity',pin],True)

recipient=run('docker','exec','pc4','age-keygen','-y','/root/custody/identity').strip()
def frozen():
    inputs=dict(NB193=nb,SERVICE='trial',RECIPIENT=recipient,STAGE='S4')
    out=block('193',STEP='copy',D='none',SET='none',REMOTE='none',**inputs)
    assert 'MINIO_RESTORE_OK' in out
    entry,=[r.split() for r in out.splitlines() if r.startswith('COPY_TO_CUSTODIAN ')]
    _,path,pin,_,stamp=entry
    folder=Path(path).parent
    assert folder.parent==root and stamp==h.sha(folder/'set.json')
    proof=store_pc4(path,pin)
    remote,=[line.split()[0] for line in proof.splitlines() if line.startswith(pin+' ')]
    verified=block('193',STEP='finish',D=folder,SET=stamp,REMOTE=remote,**inputs)
    receipt=folder/'receipt.json'
    assert 'RELEASE_RECEIPT_OK S4 '+str(receipt)+' '+h.sha(receipt) in verified
    if mode=='later':
        for k in ('working','objects','restore'):assert run('tar','tf',folder/(k+'.tar')).strip()==k+'/'
    return receipt
def verify_before_founding():
    original_dir=root/'s3-snapshot'
    capture=block('162a',SERVICE='trial',SERVICE_FILE=a.service,PASS_FILE=a.password,TENANT=tenant_id,EPOCH=epoch_id,ORIGINAL=original_dir)
    pin,archive=[h.sha(original_dir/f) for f in ('manifest.json','snapshot.dump')]
    assert pin in capture and archive in capture
    export=root/'approved-restore'
    built=console('163a','root',[Path('/root/restore'),env['PRODUCT'],export])
    tools=re.search(r'^TOOLS (sha256:[a-f0-9]{64})$',built,re.M)[1]
    pg=run('docker','image','inspect','-f','{{.Id}}','postgres:16').strip()
    # Preinstalled PC4 PG16, independently rechecked by NB-164b.
    assert run('docker','exec','pc4','docker','image','inspect','-f','{{.Id}}','postgres:16').strip()==pg
    work=re.search(r'^WORK (\S+)$',console('163b','restore',[],True),re.M)[1]
    out=hand(original_dir,['manifest.json','snapshot.dump'])
    hashes=[]
    for f in ('verify.tar','pc4_restore.py','pc4_founding_restore.py'):
        run('install','-o','sender','-g','sender','-m','600',export/f,out/f)
        assert h.sha(out/f)==h.sha(export/f) and h.sha(out/f) in built
        hashes.append(h.sha(out/f))
    console('191send','sender',[out,'pc4',work,'163b'])
    verified=console('164b','restore',[work,original_dir,tools,pg,*hashes,pin,archive],True)
    assert 'PC4_FOUNDING_RESTORE_OK' in verified
    result=Path(console('191return','sender',['pc4',work,'S3']).splitlines()[0])
    dest=root/'s3-returned'
    dest.mkdir(mode=0o700)
    compared=[]
    for f in ('result.json','witness.json'):
        run('install','-o','root','-g','root','-m','600',result/f,dest/f)
        compared.append(h.sha(dest/f))
        assert compared[-1] in verified
    block('162b',RESTORE=dest,RESULT_SHA=compared[0],WITNESS_SHA=compared[1])
    names=[re.search(pattern+'[a-f0-9]{32}',verified)[0] for pattern in ['pc4-verify-','sv-independent-restore-']]
    assert 'PC4_COPY_REMOVED' in console('165','restore',[work,*names,pin],True)
    log('S3-verified-and-returned')
    return dest

verify_before_founding()
