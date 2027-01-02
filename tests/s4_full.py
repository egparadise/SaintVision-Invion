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
    client_id="sv-portal"
    def _certificates(self, monkeypatch):
        # The same authority, server certificates and isolated browser store as the portal login harness.
        from test_portal_login_journey_harness import _generate_server_cert, _generate_test_ca
        from tools.observe_portal_login_journey import setup_isolated_nssdb

        self.step("certificates")
        ca_key, ca, pem, _ = _generate_test_ca("Journey Root")
        self.ca = self.folder / "ca.crt"
        self.ca.write_bytes(pem)
        self.tls = {}
        for host in ("portal.test", "idp.test", "portal.sv.lan"):
            _, certificate, key = _generate_server_cert(ca_key, ca, host)
            folder = self.folder / host
            folder.mkdir(mode=0o700)
            for name, content in (("server-chain.pem", certificate), ("server-key.pem", key)):
                (folder / name).touch(mode=0o600)
                (folder / name).write_bytes(content)
            self.tls[host] = folder
        monkeypatch.setenv("SSL_CERT_FILE", str(self.ca))
        ok, _ = setup_isolated_nssdb(self.home, self.ca)
        assert ok, "the browser's own certificate store could not be made"
    actors=("requester","peer")
    def _realm(self):
        import card25_real_login as fixture
        account=self.folder/'accounts'
        account.touch(mode=0o600)
        try:
            account.write_text("".join(f"SV_USER{i}=ci.{actor}\nSV_USER{i}_PASSWORD={self.passwords[actor]}\n" for i,actor in enumerate(self.actors,1)))
            for name,url in (("sv-portal","https://portal.sv.lan"),):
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

prior=FastAPI()
realm.add_return_address(prior)
with open('/etc/hosts','a') as hosts:
    hosts.write('\n127.0.0.1 portal.sv.lan\n')
old_origin=realm.origin
realm.origin='https://portal.sv.lan'
previous=served_prod_app(prior,443,realm.tls['portal.sv.lan'])
previous.__enter__()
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
readapi()
assert realm.facts['oneTimeCodeAccepted']
log('previous-otp-relogin')
previous.__exit__(None,None,None)
realm.origin=old_origin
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
            log('previously-enrolled-owner')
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
    global prior_build
    prior_build=verify_s1_archive()
    measure_capacity()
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
    if n in ('restore','199b'):s=re.sub(r"([A-Z_0-9]+)=''",lambda m:m[1]+'='+shlex.quote(str(values[m[1]])),s)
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
    built=prior_build
    tools=re.search(r'^TOOLS (sha256:[a-f0-9]{64})$',built,re.M)[1]
    pg=run('docker','image','inspect','-f','{{.Id}}','postgres:16-alpine').strip()
    # Preinstalled PC4 PG16, independently rechecked by NB-164b.
    assert run('docker','exec','pc4','docker','image','inspect','-f','{{.Id}}','postgres:16-alpine').strip()==pg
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

def verify_s1_archive():
    started=now()
    backup_dir=root/'s1-old'
    measured=block('54a',SERVICE='trial',SERVICE_FILE=a.service,PASS_FILE=a.password,OWNER='',BACKUP=backup_dir)
    pin=h.sha(backup_dir/'manifest.json')
    assert pin in measured
    export=root/'approved-restore'
    built=console('163a','root',[Path('/root/restore'),env['PRODUCT'],export])
    tools=re.search(r'^TOOLS (sha256:[a-f0-9]{64})$',built,re.M)[1]
    pg=run('docker','image','inspect','-f','{{.Id}}','postgres:16-alpine').strip()
    assert pg==env['INV_POSTGRES_IMAGE_ID']==run('docker','exec','pc4','docker','image','inspect','-f','{{.Id}}','postgres:16-alpine').strip()
    log('S1-SAME-POSTGRES-IMAGE')
    out=hand(backup_dir,['manifest.json','snapshot.dump'])
    for name in ('verify.tar','pc4_restore.py'):
        assert h.sha(export/name) in built
        run('install','-o','sender','-g','sender','-m','600',export/name,out/name)
        assert h.sha(out/name)==h.sha(export/name)
    command=original('T0')+'\n'+original('178',PROFILE='0074',OWNER='',TOOLS=tools,POSTGRES=pg,
        TAR_SHA=h.sha(export/'verify.tar'),LAUNCHER_SHA=h.sha(export/'pc4_restore.py'),PIN=pin)
    proc=pexpect.spawn('docker',['exec','-it','-u','restore','-w','/home/restore','pc4','bash','-c',command],
                        env=dict(os.environ,LANG='C.UTF-8'),echo=False,encoding='utf8',timeout=300)
    try:
        proc.expect(r'WORK (/home/restore/saintvision-share/pc4-check\.[A-Za-z0-9]{8})\r?\n')
        work=proc.match[1]
        proc.expect(r'번호 ([0-9]{4}): ')
        reply='COPIED '+proc.match[1]
        console('191send','sender',[out,'pc4',work,'178'])
        proc.sendline(reply)
        try:
            proc.expect_exact('PC4_RESTORE_OK')
        except (pexpect.EOF,pexpect.TIMEOUT):
            tags=['OCI','runc','cgroup','permission denied','No space left','temporary objects','restore failed','복원 결과 불일치','복원이 실패','manifest.json: OK','verify.tar: OK','owner','revision','timeout','Killed','invalid','not found','denied','refused','MemoryError','restore rejected','tool failed','S1 revision required','S1 restored revision differs','restore result','volume ownership uncertain','unconfirmed resource retained','CalledProcessError','ValueError','KeyError','OSError','verification timeout','databasePropertiesMatched','rowCountsMatched','pinConfirmed','Operation not permitted','device or resource busy']
            for reason in ('local image ID','network','target','target space','volume cleanup','cleanup','acl mismatch','base profile mismatch','unexpected renewal evidence','transition revision','manifest','first record scope','renewal expectation mismatch','archive size','archive pin','security inventory','database properties mismatch','revision mismatch','data mismatch','content mismatch','restored security mismatch','PG16 tools','Unlisted roles','archive roles','operator','source profile','command failed','database unavailable','owner','roles','restore','connection'):
                if 'Stopped: '+reason in proc.before or reason=='Unlisted roles' and 'Unlisted roles:' in proc.before:
                    log('S1-178-refusal',reason)
            log('S1-178-position',re.findall(r'Stopped: [A-Za-z]{1,45} [A-Za-z_]{1,45}:([0-9]{1,4}) ',proc.before)[-4:])
            log('S1-178-source',re.findall(r'(?:pc[34]_restore|restore_verify|pc3_backup)\.py", line ([0-9]{1,4})',proc.before)[-14:])
            log('S1-178-diagnostic',','.join(x for x in tags if x.lower() in proc.before.lower()),re.findall(r'종료 코드 ([0-9]{1,3})',proc.before))
            raise RuntimeError("S1 restore stopped") from None
        proc.expect_exact('PC3 화면에 나온 해시를 적으세요: ')
        returned=console('191return','sender',['pc4',work,'S1'])
        result=Path(returned.splitlines()[0])/'pc4-restore.json'
        digest=h.sha(result)
        assert digest in returned and json.loads(result.read_bytes())['manifestSha256']==pin
        proc.sendline(digest)
        proc.expect_exact('PC4_COPY_REMOVED')
        proc.expect(pexpect.EOF)
        proc.close()
        assert proc.exitstatus==0 and proc.signalstatus is None
        log('S1-178-returned-cleaned','elapsed',round(now()-started,3))
        return built
    except (pexpect.EOF,pexpect.TIMEOUT):
        raise RuntimeError("S1 terminal stopped") from None
    finally:
        if proc.isalive():proc.close(force=True)

def field_wal(step,**params):
    if not (os.getenv('RUNNER_ENVIRONMENT')=='github-hosted' and os.getenv('GITHUB_ACTIONS')=='true'
            and os.getenv('GITHUB_REF')=='refs/heads/ci/codex/field-linkage' and __debug__):
        raise RuntimeError('hosted test only')
    script=original('T0')+'\n'+original('T1',REPO='/srv/field',APPROVED_SHA=env['PRODUCT'],PRIVATE='/srv/field/private').replace('/opt/saintvision/venv/bin/python','/usr/bin/python3')+'\n'+original(step,**params)
    proc=pexpect.spawn('/usr/sbin/runuser',['-u','runner','--','bash','-c',script],echo=False,encoding='utf8',timeout=240)
    try:
        if step=='92':
            proc.expect(r'번호 ([0-9]{4}): ')
            proc.sendline(params['CONTAINER']+' '+proc.match[1])
        proc.expect(pexpect.EOF)
        proc.close()
        log('NB-'+step,'rc',proc.exitstatus)
        if proc.signalstatus is not None or proc.exitstatus not in ((0,3) if step in ('213','214') else (0,)):
            raise RuntimeError('WAL block failed')
        return proc.exitstatus,proc.before
    except (pexpect.EOF,pexpect.TIMEOUT):
        raise RuntimeError('WAL terminal stopped') from None
    finally:
        if proc.isalive():proc.close(force=True)


def inspect_wal(stage):
    import wal_limits
    if stage=='S0':
        code,text=field_wal('213',CONTAINER='saintvision-postgres')
        log('S0-213',wal_limits.classify(stage,code,text))
        return
    _,text=field_wal('91',EVERY=7)
    assert 'CHECK_OK' in text.splitlines()
    row,=[json.loads(line) for line in text.splitlines() if line.startswith('{') and '"unmeasured"' in line]
    log(stage,'NB91',json.dumps(row['enough']),','.join(row['unmeasured']))
    wal_limits.capacity(row)
    since='none' if stage in ('S1','confirm') else WAL_START
    code,text=field_wal('214',STAGE=stage,EVERY=7,SINCE=since)
    status,*facts=wal_limits.classify(stage,code,text)
    log('NB214',status,*facts,'SINCE',since)
    if status=='stats-short':
        assert row['enough'] is None and 'walPerDay' in row['unmeasured']
        log('NOT_VERIFIED',stage,'daily capacity required-space margin and subsequent checks')
    elif stage=='S1':
        return re.search(r'CAPACITY_PROVISIONAL_OK SINCE=(\S+)',text)[1]


def measure_capacity():
    global WAL_START
    import datetime as dt
    assert 'FAR_WAL_OK' in console('90a','restore',['/home/restore/archive'],True)
    config=dict(container='saintvision-postgres',archive='/srv/field/archive',backups='/srv/field/base',
                offsite='/srv/field/mount/wal',recipient=recipient,minFreeGiB=2,keepDays=14)
    path='/srv/field/private/input.json'
    run('runuser','-u','runner','--','bash','-ec','set -C; umask 077; cat > '+path,stdin=json.dumps(config))
    _,report=field_wal('90b',CONFIG=path,FAR_HOST='restore@walpc4',FAR_WAL='/home/restore/archive',SEEN='/srv/field/mount')
    assert 'OFFSITE_READY' in report
    WAL_START=inspect_wal('S1')
    if WAL_START is None:
        WAL_START=dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        log('SYNTHETIC_SINCE_ONLY',WAL_START)
    _,reply=field_wal('92',CONTAINER=config['container'],RESTART='no')
    assert 'ENABLE_DONE RESTART=no' in reply
    inspect_wal('S2')

inspect_wal('S0')
login_context=login_sequence()
inspect_wal('S3')
s3_result=verify_before_founding()
inspect_wal('S4')
log('pre-stop')
start=last=now()
def stop_once():
    return block('135',STEP='stop',MIGRATED='no',CONFIRMED='YES')
stopstamp=int(time.time())-1
try:
    halted=stop_once()
except RuntimeError as refusal:
    if refusal.args!=('pending-control-plane',):
        raise
    samples=[]
    for k in range(3):
        if k:time.sleep(10)
        detail=run('docker','inspect','--format','{{.State.Status}} exit={{.State.ExitCode}} finished={{.State.FinishedAt}} restart={{.HostConfig.RestartPolicy.Name}}','saintvision-control-plane').strip()
        log('inspect-135',detail)
        samples.append(detail)
    events=run('docker','events','--since',str(stopstamp),'--until',str(int(time.time())),'--filter','container=saintvision-control-plane','--filter','event=stop','--filter','event=die','--filter','event=start','--format','{{.TimeNano}} {{.Action}}')
    for event in events.splitlines():
        if re.fullmatch(r'[0-9]+ (stop|die|start)',event):
            log('event-135',event)
    assert len(set(samples))==1 and samples[0].startswith('exited ')
    halted=stop_once()
assert 'WRITERS_STOPPED_OK' in halted

backup=root/'backup'
block('54a',SERVICE='trial',SERVICE_FILE=a.service,PASS_FILE=a.password,OWNER='',BACKUP=backup)
pin=h.sha(backup/'manifest.json')
result=restore_pc4(backup,pin)
response=json.loads(result.read_bytes())
assert response['manifestSha256']==pin and response['archiveSha256']==h.sha(backup/'snapshot.dump')
assert response['network']=='none' and all(response[k] is True for k in 'pinConfirmed contentMatched ownerAclMatched databasePropertiesMatched sequencesMatched rowCountsMatched removed'.split())
fields['RECEIPT']=frozen()
card.write_bytes(render(fields))
log('backup-ok')
assert 'S4_CONFIG_READY' in block('184',STEP='make',**cfg)
phase('ready')
inspect_wal('01b')
assert 'BASE_PROFILE_OK' in phase('upgrade','APPROVE_0074_TO_0091')
a.install()
log('guards-login')
principal=str(uuid4())
provision=dict(env,INV_PROVISION_DSN=owner_dsn,INV_API_CONFIG=str(cfg['DIR']/'api.json'))
for item in ('can_approve','can_contain','can_resume'):
    cmd=[sys.executable,"tools/provision_operator_grants.py","--tenant",tenant_id,"--user-id",fu.USER,"--person-id",principal,"--grant",item]
    plan=json.loads(run(*cmd,"--check",env=provision))
    assert plan['confirm'] and set(plan['after'])-set(plan['before'])=={item}
    assert json.loads(run(*cmd,"--apply","--reason","fixture","--confirm",plan['confirm'],env=provision))['applied']
    assert json.loads(run(*cmd,"--check",env=provision))['confirm'] is None
log('grants')
assert 'WRITERS_STOPPED_OK' in block('135',STEP='check',MIGRATED='yes',CONFIRMED='YES')
def check_live():
    for path in ('/healthz','/readyz'):
        assert httpx.get('http://127.0.0.1:8080'+path).status_code==200
    assert realm.facts['oneTimeCodeAccepted']
    assert run('docker','inspect','-f','{{.State.Running}} {{.RestartCount}}','saintvision-worker').strip()=='true 0'
    run('docker','exec','saintvision-worker','python','-m','inv.worker','--once')
    log('previous-otp-and-upgraded-worker-once')
if env['CASE']!='rollback':
    assert 'CANDIDATE_UP_CONFIRMED' in phase('start','WRITERS_STOPPED_OK')
    for _ in range(90):
        if run('docker','inspect','--format','{{.State.Health.Status}}','saintvision-observer').strip()=='healthy':break
        time.sleep(1)
    assert 'CANDIDATE_VERIFIED' in phase('verify')
    check_live()
    assert mode=='keep'
    publish=root/'auth-checked'
    response=block('199b',ISSUER=issuer,LOGIN_CA=realm.ca,DIR=cfg['DIR'],API_SHA=h.sha(cfg['DIR']/'api.json'),OUT=publish)
    assert h.sha(publish/'public/auth-config.js') in response
    log('S4-public-config-verified')
    if mode=='later':
        status=httpx.get('http://127.0.0.1:8080/v1/projects/'+fu.PROJECT+'/execution-limits',headers=hd)
        log('limits',status.status_code)
        assert status.status_code==503
    log('S4-ready-no-browser-yet')
    sys.exit(0)
