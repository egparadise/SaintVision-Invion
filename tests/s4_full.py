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
import test_portal_login_journey_harness as fixture_tls
exec('def _generate_test_ca(cn: str):\n    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)\n    now = dt.datetime.now(dt.timezone.utc)\n    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])\n    cert = (\n        x509.CertificateBuilder()\n        .subject_name(name)\n        .issuer_name(name)\n        .public_key(key.public_key())\n        .serial_number(x509.random_serial_number())\n        .not_valid_before(now - dt.timedelta(hours=1))\n        .not_valid_after(now + dt.timedelta(days=3))\n        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)\n        .add_extension(\n            x509.KeyUsage(False, False, False, False, False, True, True, False, False),\n            critical=True,\n        )\n        .add_extension(\n            x509.SubjectKeyIdentifier.from_public_key(key.public_key()),\n            critical=False,\n        )\n        .sign(key, hashes.SHA256())\n    )\n    pem = cert.public_bytes(serialization.Encoding.PEM)\n    fp = cert.fingerprint(hashes.SHA256()).hex().lower()\n    return key, cert, pem, fp\ndef _generate_server_cert(ca_key, ca_cert, hostname: str = "localhost"):\n    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)\n    now = dt.datetime.now(dt.timezone.utc)\n    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)])\n    try:\n        ip_obj = ipaddress.ip_address(hostname)\n        san_list = [x509.IPAddress(ip_obj)]\n    except ValueError:\n        san_list = [x509.DNSName(hostname)]\n    cert = (\n        x509.CertificateBuilder()\n        .subject_name(name)\n        .issuer_name(ca_cert.subject)\n        .public_key(key.public_key())\n        .serial_number(x509.random_serial_number())\n        .not_valid_before(now - dt.timedelta(hours=1))\n        .not_valid_after(now + dt.timedelta(days=2))\n        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)\n        .add_extension(\n            x509.KeyUsage(True, False, False, False, False, False, False, False, False),\n            critical=True,\n        )\n        .add_extension(\n            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),\n            critical=True,\n        )\n        .add_extension(\n            x509.SubjectAlternativeName(san_list),\n            critical=False,\n        )\n        .add_extension(\n            x509.SubjectKeyIdentifier.from_public_key(key.public_key()),\n            critical=False,\n        )\n        .add_extension(\n            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_cert.public_key()),\n            critical=False,\n        )\n        .sign(ca_key, hashes.SHA256())\n    )\n    cert_pem = cert.public_bytes(serialization.Encoding.PEM)\n    key_pem = key.private_bytes(\n        serialization.Encoding.PEM,\n        serialization.PrivateFormat.PKCS8,\n        serialization.NoEncryption(),\n    )\n    return cert, cert_pem, key_pem',vars(fixture_tls))

port=free_port()
# Synthetic S0 boot only. Never rewrite a participant's pending actions.
class LegacyLogin(RealLogin):
    client_id="trial-previous"
    actors=("requester","peer")
    def _realm(self):
        import card25_real_login as fixture
        account=self.folder/'accounts'
        account.touch(mode=0o600)
        try:
            account.write_text("".join(f"SV_USER{i}=ci.{actor}\nSV_USER{i}_PASSWORD={self.passwords[actor]}\n" for i,actor in enumerate(self.actors,1)))
            for name,url in (("sv-portal","https://portal.sv.lan"),(self.client_id,self.origin)):
                self._command('bash','deploy/intranet/idp-realm.sh',SV_IDP_USERS_ENV=str(account),
                              SV_IDP_PORTAL_CLIENT=name,SV_IDP_PORTAL_ORIGINS=url,
                              SV_REALM_CHECKER=str(Path('tools/check_idp_realm_config.py').resolve()))
        finally:
            account.unlink()
        users=json.loads(self._kc('get','users','-r','saintvision','--fields','id,username'))
        self.subjects={actor:next(u['id'] for u in users if u['username']=='ci.'+actor) for actor in self.actors}
        self._kc('update','users/'+self.subject('requester'),'-r','saintvision','-f','-',record={'requiredActions':['CONFIGURE_TOTP']})
        self._command(sys.executable,'tools/make_oidc_trust_bundle.py','--issuer',self.issuer,'--jwks-url',fixture.OIDC+'certs','--output',self.path)

from r7_synthetic import r7_trial
def report_cold(*args,**kwargs):
    if args and args[0].startswith('R7_SYNTHETIC_ONLY'):
        log(*args)
r7_trial.print=report_cold
LegacyLogin._server=r7_trial.server
realm=LegacyLogin.__new__(LegacyLogin)
realm.__init__(auth,port,pytest.MonkeyPatch())
origin, issuer = 'https://127.0.0.1:18443', realm.issuer
login_app=FastAPI()
@login_app.get('/status')
def status():
    return {'ready':True}

realm.add_return_address(login_app)
callback=served_prod_app(login_app,port,realm.tls['portal.test'])
callback.__enter__()
pw=sync_playwright().start()
realm.browser=pw.chromium.launch(headless=True,env={**env,'HOME':str(realm.home)})
jwt_fix=NS(issuer=issuer,audience=realm.audience,subject=lambda actor:public_subject(issuer,realm.subject(actor)),token=lambda **kwargs:realm._ask_token('requester'))
shutil.copyfile(realm.path,bundle/'jwks.json')
log('keycloak-tls-ready')
api=json.loads(api_config_path.read_bytes())
api['identity'].update(issuer=issuer,audience=jwt_fix.audience,client_ids=['sv-portal',realm.client_id])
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
# Dedicated legacy environment, before S0. Host is a disposable hosted runner.
def gateway_fixture():
    import ssl
    from cryptography import x509
    import types
    gw=types.ModuleType('legacy_tls')
    source=Path('tests/integration/test_role_gateway_live.py').read_text()
    exec(source[:source.index('import psycopg')]+source[source.index('def write_certificate'):source.index('def request')]+source[source.index('def render'):source.index('def portal_candidate')],gw.__dict__)
    folder=root/'gateway'
    folder.mkdir()
    tls=folder/'certs'
    gw.certificates(tls)
    live=folder/'live'
    live.mkdir()
    main=folder/'nginx.conf'
    nginx=Path('deploy/release/nginx')
    shutil.copyfile(nginx/'nginx.conf',main)
    gw.render(nginx/'default-gateway.conf.template',live/'default-gateway.conf',8080,8443)
    put(live/'cp-gateway.conf',b"""server {
 listen 8443 ssl;
 server_name cp.sv.lan;
 ssl_certificate /etc/nginx/certs/cp.crt;
 ssl_certificate_key /etc/nginx/certs/cp.key;
 access_log off;
 location / { proxy_pass http://saintvision-control-plane:8080; }
}
""")
    with open('/etc/hosts','a') as out:
        out.write('\n127.0.0.1 portal.sv.lan cp.sv.lan\n')
    run('docker','run','--restart','unless-stopped','--name','previous-edge','--network',env['INV_RELEASE_COMPOSE_PROJECT']+'_saintvision-net','-d','-p','127.0.0.1:443:8443',
        '-v',f'{main}:/etc/nginx/nginx.conf:ro','-v',f'{live}:/etc/nginx/conf.d:ro',
        '-v',f'{tls}:/etc/nginx/certs:ro','-v',f'{live}:/usr/share/nginx:ro','nginx:1.27-alpine')
    for _ in range(30):
        try:
            response=httpx.get('https://cp.sv.lan/readyz',verify=ssl.create_default_context(cafile=str(tls/'ca.crt')),trust_env=False)
            if response.status_code==200: break
        except httpx.TransportError:pass
        time.sleep(1)
    else:raise RuntimeError('legacy gateway')
    leaf=hashlib.sha256(ssl.PEM_cert_to_DER_cert((tls/'cp.crt').read_text())).hexdigest()
    kit=folder/'kit'
    kit.mkdir()
    for tool in ('s0_portal.py','s2_loopback.py','s0_login.py'):
        shutil.copyfile(driver/'login-kit'/tool,kit/tool)
    return dict(LIVE=live,INV_GATEWAY_MANAGER='container:previous-edge',INV_GATEWAY_IPV4='127.0.0.1',
                REPO=Path.cwd(),PYTHON_BIN=sys.executable,S2_KIT=kit,S0_CA=tls/'ca.crt',S0_CA_SHA256=h.sha(tls/'ca.crt'),S0_LEAF_SHA256=leaf)


# No terminal transcripts. Keep human answers and generated data on this runner.
import pexpect
def terminal(name,command,pairs,expected=(),context=None,timeout=240):
    started=now()
    log('begin-'+name)
    f=root/('terminal-'+uuid4().hex)
    put(f,command.encode('utf8'))
    proc=pexpect.spawn('/bin/bash',[str(f)],encoding='utf-8',timeout=timeout,env=context,echo=False)
    try:
        for prompt,answer in pairs:
            proc.expect(prompt)
            proc.sendline(answer(proc.match) if callable(answer) else answer)
        for result in expected:
            proc.expect_exact(result)
        proc.expect(pexpect.EOF)
        proc.close()
        assert proc.exitstatus==0 and proc.signalstatus is None
        log(name,'command-count',1,'elapsed',round(now()-started,3))
    except Exception:
        text=str(proc.before)
        codes=re.findall(r'STOP (?:S0_LOGIN|S2|S0|[0-9]+)|Permission denied|No such file|not found|OK preflight|PORTAL_MATCH [01] OTHER_OTP_PENDING [0-9]+|ADMIN_SESSION_CLEARED',text)
        log('terminal-failed',name,codes[-4:])
        raise
    finally:
        proc.close(force=True)
def original(n,**values):
    s=(driver/'founding_blocks'/('NB-'+n+'.bash')).read_text()
    return re.sub(r"([A-Z_0-9]+)='<[^'>]+>'",lambda m:m[1]+'='+shlex.quote(str(values[m[1]])),s)
def login_stop(cid,admin):
    terminal("NB-166",original("T0")+'\n'+original("166",IDP_ID=cid,ADMIN=admin),[],['ADMIN_SESSION_CLEARED'])
def pre_login(ctx,admin,admin_password):
    cid=ctx['IDP_ID']
    args=[ctx[k] for k in ['IDP_ID','REALM','REALM_ID','OWNER_ID']]
    terminal('NB-200t',ctx['BOOT']+'\n'+original("200t"),list(zip(
        ['컨테이너 번호: ','영역 이름: ','영역 번호: ','소유자 번호: ','관리자 로그인 이름: ','(?i)password:'],[*args,admin,admin_password])),
        ['PORTAL_MATCH 1 OTHER_OTP_PENDING 0','OK S0_LOGIN'])
    login_stop(cid,admin)
def registration(ctx):
    vals={k:str(v) for k,v in ctx.items() if k!='BOOT'}
    command=ctx['BOOT']+'\n'+original("200a",**vals)
    de=dict(env,**vals)
    de.pop('IMPACT_ACCEPTED',None)
    terminal('NB-200a',command,[],['OK preflight'],context=de)
    for step in ('inspect','open','assign','close','flow','password','otp','client'):
        if step=='open':de['IMPACT_ACCEPTED']='yes'
        if step=='close':
            readapi()
            log('OTP-confirmed')
        output=run('bash','deploy/intranet/idp-approval-client.sh',step,env=de)
        assert 'OK '+step in output
        if step=='inspect':
            assert 'others_pending False' in output and 'owner_registered True' in output
        log('S2-'+step)
    terminal('NB-200b',ctx['BOOT']+'\n'+original('200b'),
             [(r'번호 ([0-9]{4}): ',lambda m:'sv-portal '+m[1])],['OK register','OK check'],context=de)

def admin_login(ctx,admin,pwd):
    command,=[l for l in original('200t').splitlines() if l.startswith('docker exec -it ') and 'config credentials' in l]
    terminal('S2-admin',command,[('(?i)password:',pwd)],context=dict(env,IDP_ID=ctx['IDP_ID'],ADMIN=admin))

# Independent check for the hosted synthetic test only. Keep raw material in memory.
def inspect_registration_copy(r7_trial, archive):
    import tarfile,io
    r7_trial.guard()
    assert env['R7_SYNTHETIC_ONLY']=='1' and env['RUNNER_ENVIRONMENT']=='github-hosted'
    with tarfile.open(fileobj=io.BytesIO(archive),mode='r:') as tar:
        table,=[x for x in tar if Path(x.name).as_posix()=='h2/keycloakdb.mv.db']
        assert table.isreg() and 0<table.size<=160*1024*1024
        with tar.extractfile(table) as source:
            db=source.read()
    assert len(db)==table.size
    # No live volume mounts, no user export, no container logs or host files.
    payload="""set -eu
umask 077
cd /opt/keycloak/data
mkdir h2 exported || exit 31
cat > h2/keycloakdb.mv.db || exit 32
/opt/keycloak/bin/kc.sh export --db=dev-file --realm saintvision --users skip --dir /opt/keycloak/data/exported >/dev/null 2>&1 || exit 33
cat exported/saintvision-realm.json || exit 34"""
    name='replay-verify-'+uuid4().hex
    try:
        raw=r7_trial.run('docker','run','--rm','-i','--network','none','--log-driver','none',
            '--name',name,'--tmpfs','/opt/keycloak/data:rw,noexec,nosuid,nodev,mode=1777,size=300m',
            '--entrypoint','/bin/bash',r7_trial.IMAGE,'-ec',payload,data=db,timeout=180)
        realm_copy=json.loads(raw)
        if isinstance(realm_copy,list):
            realm_copy,=realm_copy
        assert realm_copy['realm']=='saintvision'
        origin='https://127.0.0.1:18443'
        old='https://portal.sv.lan'
        for key,urls,origins,enabled in [
            ('sv-portal',[old+'/*',origin+'/callback'],[old,origin],True),
            ('sv-approval',[origin+'/approval-callback'],[origin],False)]:
            client,=[c for c in realm_copy['clients'] if c['clientId']==key]
            assert client['enabled'] is enabled and client['publicClient'] is True
            assert sorted(client['redirectUris'])==sorted(urls) and sorted(client['webOrigins'])==sorted(origins)
            assert client['attributes']['pkce.code.challenge.method']=='S256'
            assert client['attributes'].get('post.logout.redirect.uris','')==(origin if enabled else '')
    finally:
        if r7_trial.run('docker','ps','-aq','--filter','name=^/'+name+'$').strip():
            r7_trial.run('docker','rm','-f',name)
        assert not r7_trial.run('docker','ps','-aq','--filter','name=^/'+name+'$').strip()
    log('isolated-H2-registration-verified')

def run_block(name,text):
    start_time=now()
    log('begin-'+name)
    assert name in ('NB-156a','NB-156b','NB-156c') and os.geteuid()==0
    token='cold'+uuid4().hex
    directory=root/token
    directory.mkdir(mode=0o700)
    shell=directory/'input'
    rc=directory/'status'
    output=directory/'output'
    body='umask 077\nexport PYTHONDONTWRITEBYTECODE=1\nexport CURL_CA_BUNDLE='+shlex.quote(str(realm.ca))+'\n'+original('T0')+'\n'+text+'\n'
    put(shell,body.encode())
    args=['tmux','-L',token,'-f','/dev/null']
    run(*args,'new-session','-d','-s',token,'-x','225','-y','48','bash','-c',
        'umask 077; bash "$1" >"$2" 2>&1; echo "$?" >"$3"; sleep 15','shell',shell,output,rc)
    deadline=now()+380
    answered=False
    try:
        while now()<deadline:
            if rc.exists() and rc.stat().st_size:
                if rc.read_text().strip()!='0':
                    log('cold-refused',name,rc.read_text().strip(),re.findall(r'종료 코드 [0-9]+|STOP [A-Za-z]+|[A-Za-z]+Error|No such file|Permission denied',output.read_text(errors='replace'))[-6:])
                    raise RuntimeError(name)
                assert answered==(name=='NB-156b')
                log(name,'command-count',1,'elapsed',round(now()-start_time,3))
                return output.read_text()
            if not answered and name=='NB-156b':
                display=run(*args,'capture-pane','-p','-t',token)+(output.read_text(errors='replace') if output.exists() else '')
                question=re.search(r'번호 ([0-9]{4}):',display)
                if question:
                    run(*args,'send-keys','-t',token,'login-server '+question[1],'Enter')
                    answered=True
            time.sleep(0.25)
        raise TimeoutError(name)
    finally:
        if rc.exists():
            sp.run([*args,'kill-session','-t',token],capture_output=True)

def login_sequence():
    from r7_synthetic import r7_trial
    values=gateway_fixture()
    cid=run('docker','inspect','--format','{{.Id}}','sv-idp').strip()
    rid=json.loads(realm._kc('get','realms/saintvision','--fields','id'))['id']
    admin=realm.r7_user
    pwd=realm.r7_password
    users=json.loads(realm._kc('get','users','-r','saintvision','-q','briefRepresentation=false','--fields','id,requiredActions'))
    log('baseline-users',len(users),sum('requiredActions' in u for u in users),sum('CONFIGURE_TOTP' in u.get('requiredActions',[]) for u in users))
    clients=json.loads(realm._kc('get','clients','-r','saintvision','-q','clientId=sv-portal'))
    log('baseline-client',len(clients),clients[0]['webOrigins']==['https://portal.sv.lan'],clients[0]['redirectUris']==['https://portal.sv.lan/*'],clients[0]['attributes'].get('pkce.code.challenge.method')=='S256')
    selected=json.loads(realm._kc('get','clients','-r','saintvision','-q','clientId=sv-portal','--fields','id,clientId,protocol,publicClient,standardFlowEnabled,enabled,redirectUris,webOrigins,attributes'))
    for label,rows in [('full',clients),('selected',selected)]:
        rec,=rows
        attrs=rec.get('attributes') or {}
        log('client-check-'+label, bool(re.fullmatch('[a-fA-F0-9-]{36}',rec.get('id',''))),
            rec.get('clientId')=='sv-portal',rec.get('protocol')=='openid-connect',
            rec.get('publicClient') is True,rec.get('standardFlowEnabled') is True,rec.get('enabled') is True,
            rec.get('redirectUris')==['https://portal.sv.lan/*'],rec.get('webOrigins')==['https://portal.sv.lan'],
            'attributes' in rec, attrs.get('pkce.code.challenge.method')=='S256','post.logout.redirect.uris' not in attrs)
    login_stop(cid,admin)
    s=original('T0')+'\n'+original('200s',**values)
    de=dict(env,**{k:str(v) for k,v in values.items()})
    proof=run('bash','-c',s,env=de)
    assert 'PORTAL_PRESENT 0' in proof and 'DEFAULT_444_KEEP' in proof
    pin=re.search('REVIEW_REQUIRED ([a-f0-9]{64})',proof)[1]
    log('NB-200s')
    prefix='\n'.join('export '+k+'='+shlex.quote(str(v)) for k,v in values.items())+'\n'
    ctx=dict(values,BOOT=prefix+s,IDP_ID=cid,REALM='saintvision',REALM_ID=rid,OWNER_ID=realm.subject('requester'),
        PRIVATE=root/'login-actions',S2_RECORD=root/'registration',ORIGIN='https://127.0.0.1:18443',S0_REVIEWED_SHA256=pin,IMPACT_ACCEPTED='yes')
    pre_login(ctx,admin,pwd)
    records=[]
    def measured_backup(name,text):
        answer=run_block(name,text)
        if name=='NB-156c':
            proof,=re.findall(r'^([0-9a-f]{64})  cipher\.sha256$',answer,re.M)
            number,=re.findall(r'^LOGIN_BACKUP_OK ([0-9a-f]{64})$',answer,re.M)
            assert number==cid
            records.append((proof,number))
        return answer
    def cold(phase):
        original_run=r7_trial.run
        copy=[]
        def observe(*args,**kwargs):
            result=original_run(*args,**kwargs)
            if args[0]=='gpg' and args[-1]=='--decrypt':
                copy.append(result)
            return result
        try:
            if phase=='S2':
                r7_trial.run=observe
            r7_trial.backup(realm,phase,'saintvision-control-plane','/run/saintvision/jwks.json',
                'http://127.0.0.1:8080/readyz',realm.origin+'/status',measured_backup)
        finally:
            r7_trial.run=original_run
        if phase=='S2':
            assert len(copy)==1
            try:
                inspect_registration_copy(r7_trial,copy.pop())
            except Exception as exc:
                log('copy-inspection-failure',type(exc).__name__,re.findall(r'exit [0-9]+',str(exc))[:1])
                if not globals().get('ROLLBACK_ONLY'):
                    raise
                ctx['COPY_FAILED']='yes'
        assert run('docker','inspect','--format','{{.Id}} {{.State.Running}}','sv-idp').strip()==cid+' true'
        log(phase+'-same-container')
    cold('S1')
    r7_trial.recheck(realm,measured_backup)
    assert len(records)==2 and records[0]==records[1]
    ctx['IDP_ID']=records[-1][1]
    log('S1-rechecked')
    for key in ('PRIVATE','S2_RECORD'):ctx[key].mkdir(mode=0o700)
    admin_login(ctx,admin,pwd)
    registration(ctx)
    login_stop(cid,admin)
    cold('S2')
    assert len(records)==3 and records[2][0]!=records[0][0]
    log('separate-cipher-records-verified')
    return ctx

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
ROLLBACK_ONLY=True
login_context=login_sequence()
def rollback_trial(ctx):
    # Separate recovery exercise, outside the normal S2 path.
    assert realm.r7_id==run('docker','inspect','--format','{{.Id}}','sv-idp').strip()
    readapi()
    admin_login(ctx,realm.r7_user,realm.r7_password)
    de=dict(env,**{k:str(v) for k,v in ctx.items() if k!='BOOT'})
    terminal('NB-200b-readback',ctx['BOOT']+'\ns2_checked check',[],['OK check'],context=de)
    terminal('NB-200c',ctx['BOOT']+'\n'+original('200c'),
             [(r'번호 ([0-9]{4}): ',lambda m:'sv-portal '+m[1])],['OK rollback'],context=de)
    for step in ('remove-client','remove-flow','undo-owner','undo-global','verify'):
        answer=run('bash','deploy/intranet/idp-approval-client.sh',step,env=de)
        assert 'OK '+step in answer
        log('undo-'+step)
    login_stop(realm.r7_id,realm.r7_user)
    log('S2-rollback-verified')
rollback_trial(login_context)
assert 'COPY_FAILED' not in login_context
sys.exit(0)
