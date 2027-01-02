"""Hosted disposable migration only. No site inputs, log payloads or exported artifacts."""
import os,sys,json,time,subprocess as sp,secrets,threading,hashlib,base64,ssl,traceback,contextlib
from pathlib import Path
from urllib.parse import urlencode,urlsplit,parse_qs
from urllib.request import urlopen,Request
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from playwright.sync_api import sync_playwright
import s0_fixture as s,h2_front as h,cold_login as cold,trial_tls,trial_realm,s2_loopback as loop
from job_channels import hosted
from preparation import render
D=Path(__file__).resolve().parent
ROOT=s.ROOT
HOME=Path('/srv/trial-idp')
ORIGIN=trial_realm.ORIGIN
repo=D.parent/'product'
ca=ROOT/'login-ca.pem'
clock=time.monotonic
start=clock()
def log(*args):print(round(clock()-start,2),*args,flush=True)
def run(*args,data=b'',limit=240):
    r=sp.run(args,capture_output=True,input=data,timeout=limit)
    if r.returncode:raise RuntimeError('command')
    return r.stdout
def docker(*a,**kw):return run('docker',*a,**kw).decode().strip()
def kc(op,path,*opts,body=None):
    raw=docker('exec','-i','sv-idp','/opt/keycloak/bin/kcadm.sh',op,path,'-r','saintvision',*opts,data=json.dumps(body).encode() if body else b'')
    return json.loads(raw) if raw else None
def read(*a):return kc('get',*a)
def update(path,body):kc('update',path,'-n','-f','-',body=body)
def admin():
    docker('exec','sv-idp','bash','-ec','. /run/secrets/keycloak.env; export KC_CLI_PASSWORD=$KC_BOOTSTRAP_ADMIN_PASSWORD; exec /opt/keycloak/bin/kcadm.sh config credentials --server http://localhost:8080 --realm master --user "$KC_BOOTSTRAP_ADMIN_USERNAME"')
def close():
    text=render((D/'166.1').read_text(),IDP_ID=docker('inspect','-f','{{.Id}}','sv-idp'),ADMIN='trial-admin')
    assert b'ADMIN_SESSION_CLEARED' in run('bash',data=((D/'T0.1').read_text()+'\n'+text).encode())
def fetch(url,form=None):
    with urlopen(Request(url,data=urlencode(form).encode() if form else None),context=ssl.create_default_context(cafile=ca),timeout=6) as reply:return json.load(reply)
def jwks():
    return sorted(json.dumps(k,sort_keys=True) for k in fetch(s.ISSUER+'/protocol/openid-connect/certs')['keys'])
def browser_flow(c):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True,args=[*trial_tls.ARGS,'--no-proxy-server'])
        try:
            for client,route in [('sv-portal','/callback'),('sv-approval','/approval-callback')]:
                log('LOGIN_BEGIN',client)
                page=browser.new_page()
                redirect=ORIGIN+route

                verifier=secrets.token_urlsafe(48)
                challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
                state=secrets.token_urlsafe(25)
                oidc=s.ISSUER+'/protocol/openid-connect/'
                page.goto(oidc+'auth?'+urlencode(dict(client_id=client,redirect_uri=redirect,response_type='code',response_mode='query',scope='openid inv.api',nonce=secrets.token_urlsafe(24),state=state,code_challenge=challenge,code_challenge_method='S256',prompt='login')))
                c['actor'].sign_in(page,'requester')
                try:page.wait_for_url(lambda u:u.split('?')[0]==redirect)
                except Exception:
                    log('FLOW_DIAG',urlsplit(page.url).hostname==s.HOST,[page.locator(x).count() for x in ('#otp','#password','#input-error','#kc-error-message','#kc-info-message')])
                    raise
                q=parse_qs(urlsplit(page.url).query)
                assert q['state']==[state] and len(q['code'])==1
                result=fetch(oidc+'token',dict(grant_type='authorization_code',client_id=client,redirect_uri=redirect,code=q['code'][0],code_verifier=verifier))
                assert result.get('access_token') and result.get('id_token')
                part=result['access_token'].split('.')[1]
                claims=json.loads(base64.urlsafe_b64decode(part+'='*(-len(part)%4)))
                assert claims['aud']=='sv-api' and claims['client_id']==client
                assert isinstance(claims['auth_time'],int) and set(claims['amr'])=={'pwd','otp'}
                assert 'inv.api' in claims['scope'].split()
                if client=='sv-portal':
                    resp=page.goto(oidc+'logout?'+urlencode(dict(client_id=client,id_token_hint=result['id_token'],post_logout_redirect_uri=ORIGIN)))
                    assert resp.status==200 and page.url==ORIGIN+'/'
                    bad=page.goto(oidc+'auth?'+urlencode(dict(client_id=client,redirect_uri='https://portal.sv.lan/not-registered',scope='openid',response_type='code',code_challenge=challenge,code_challenge_method='S256')))
                    assert bad.status==400 and urlsplit(page.url).hostname==s.HOST and 'redirect_uri' in page.locator('body').inner_text()
                    log('LOGOUT_INVALID_PATH_OK')
                page.close()
                log('LOGIN_OK',client)
        finally:browser.close()
def register(c,a):
    admin()
    folder=ROOT/'approval'
    folder.mkdir(mode=0o700)
    env=dict(os.environ,**a,ORIGIN=ORIGIN,PRIVATE=str(folder),IMPACT_ACCEPTED='yes')
    dest=ROOT/'before.json'
    loop.apply('preflight',read,update,dest)
    tls=ROOT/'tls'
    tls.mkdir(mode=0o700)
    trial_tls.prepare(tls,ca)
    users=dict(l.split('=',1) for l in (HOME/'env-users').read_text().splitlines())
    c['actor']=trial_realm.TrialLogin(s.ISSUER,users['SV_USER1_PASSWORD'],lambda *args:None)
    for name in ['inspect','open','assign','close','flow','password','otp','client','enable']:
        log('SETUP',name)
        if name=='enable':
            loop.apply('register',read,update,dest)
        s.cmd('bash','deploy/intranet/idp-approval-client.sh',name,cwd=repo,env=env)
        if name=='assign':
            with sync_playwright() as pw,trial_tls.receiver(tls):
                browser=pw.chromium.launch(headless=True,args=[*trial_tls.ARGS,'--no-proxy-server'])
                try:assert c['actor'].enroll(browser)
                finally:browser.close()
    loop.apply('check',read,update,dest)
    config=(tls/'enroll.conf').read_text().replace('127.0.0.1:443 ssl','127.0.0.1:18443 ssl').replace('server_name portal.sv.lan','server_name 127.0.0.1').replace('location / { return 404; }','location = /approval-callback { default_type text/html; return 200 "ok"; } location = / { default_type text/html; return 200 "ok"; } location / { return 404; }').replace('enroll.pid','receiver.pid')
    (tls/'receiver.conf').write_text(config)
    run('nginx','-c',tls/'receiver.conf')
    close()
def inventory():
    admin()
    try:
        realm=read('realms/saintvision')
        users=read('users','-q','max=100')
        assert len(users)==2
        facts={'users':sorted((u['id'],u['username'],u['enabled'],u['totp'],tuple(u['requiredActions'])) for u in users),
               'realm':{k:v for k,v in realm.items() if k.startswith('otpPolicy') or k in ('id','browserFlow','sslRequired','accessTokenLifespan')},'keys':jwks()}
        assert facts['keys'] and any(u['totp'] for u in users)
        for client in ['sv-portal','sv-approval','trial-observer']:
            obj,=read('clients','-q','clientId='+client)
            item=read('clients/'+obj['id'])
            facts[client]={k:item.get(k) for k in ('id','clientId','enabled','publicClient','redirectUris','webOrigins','standardFlowEnabled','directAccessGrantsEnabled','implicitFlowEnabled','serviceAccountsEnabled','authenticationFlowBindingOverrides')}
            facts[client]['attributes']={k:item.get('attributes',{}).get(k) for k in ('pkce.code.challenge.method','post.logout.redirect.uris','access.token.lifespan','use.refresh.tokens','access.token.header.type.rfc9068')}
            for key in ['redirectUris','webOrigins','defaultClientScopes','optionalClientScopes']:facts[client][key]=sorted(item.get(key,[]))
            facts[client]['mappers']=sorted((o['name'],o['protocolMapper'],json.dumps(o['config'],sort_keys=True)) for o in item.get('protocolMappers',[]))
        flows=read('authentication/flows')
        binding=facts['sv-approval']['authenticationFlowBindingOverrides']['browser']
        flow,=[f for f in flows if f['id']==binding]
        from urllib.parse import quote
        steps=read('authentication/flows/'+quote(flow['alias'],safe='')+'/executions')
        facts['steps']=[(v.get('providerId'),v['requirement']) for v in steps]
        assert len(steps)==2 and all(v['requirement']=='REQUIRED' for v in steps)
        return facts
    finally:close()

NEW='quay.io/keycloak/keycloak@sha256:d6fa62cdbf02f731d58ecc23d26dc90d3696a7bd839d6452189ad19b454bb165'
import re
def backup(c):
    # Time loss of service with fresh TLS requests to both published ports.
    stop_event=threading.Event()
    gaps=[]
    def sample():
        first=None
        while not stop_event.is_set():
            then=clock()
            try:
                for ip,port in c['h2']['endpoints']:
                    data=run('curl','--noproxy','*','--max-time','2','-fsS','--cacert',ca,'--connect-to',f'{s.HOST}:443:{ip}:{port}',s.ISSUER+'/.well-known/openid-configuration')
                    assert json.loads(data)['issuer']==s.ISSUER
            except Exception:
                if first is None:first=then
            else:
                if first is not None:gaps.append(clock()-first)
                first=None
            stop_event.wait(.4)
    thread=threading.Thread(target=sample,daemon=True)
    thread.start()
    try:cold.cold(c,'S1')
    finally:
        stop_event.set()
        thread.join(6)
    assert len(gaps)==1
    log('BACKUP_PROBE_GAP_SECONDS',round(gaps[0],2))

class Api(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if self.path=='/readyz' else 404);self.end_headers()
    def log_message(self,*a):pass
def check(c,phase):
    log('INVENTORY',phase)
    now=inventory()
    diff=[k for k in now if c['before'][k]!=now[k]]
    for name in diff:
        old=c['before'][name];new=now[name]
        log('MISMATCH',phase,name)
        if isinstance(old,dict):
            for field in sorted(old):
                if old[field]==new[field]:continue
                log('FIELD_DIFF',phase,name,field)
                if field in ('defaultClientScopes','optionalClientScopes'):
                    log('SCOPE_DIFF',len(set(old[field])-set(new[field])),len(set(new[field])-set(old[field])),set(new[field])-set(old[field])=={'kc-admin-api'})
                if field=='attributes':log('ATTR_DIFF',*[k for k in old[field] if old[field][k]!=new[field][k]])
                if field=='mappers':log('MAPPER_DIFF',len(old[field]),len(new[field]),[a[:2] for a in old[field]]==[a[:2] for a in new[field]])
    if diff:
        raise ValueError('inventory')
        c['changed']=True
    browser_flow(c)
    log('CHECK_DIFF' if diff else 'CHECK_OK',phase)
def restore(c,vol):
    assert vol.startswith('test-') and vol not in docker('volume','ls','-q').splitlines()
    docker('volume','create',vol)
    path=Path(docker('volume','inspect','-f','{{.Mountpoint}}',vol))
    assert path==Path('/var/lib/docker/volumes')/vol/'_data' and not any(path.iterdir())
    run('tar','-xpf','-','--numeric-owner','-C',path,data=c['archive'])
    assert (path/'h2/keycloakdb.mv.db').stat().st_size>0
def main():
    hosted()
    os.umask(0o077)
    assert not os.environ.get('PYTHONOPTIMIZE') and __debug__
    ROOT.mkdir(mode=0o700)
    docker('network','create','trial-private')
    addr=docker('network','inspect','-f','{{(index .IPAM.Config 0).Gateway}}','trial-private')
    c=dict(address=addr,private=ROOT,phase=log,issuer=s.ISSUER,login_ca=ca,old_ready='http://127.0.0.1:8080/readyz')
    os.environ['SV_IDP_OBSERVER_CLIENT']='trial-observer'
    log('SOURCE_PAIR')
    values,a,_,_=s.login(repo,addr,start_idp=lambda *args:h.start(c,*args))
    assert '26.4.7' in docker('exec','sv-idp','/opt/keycloak/bin/kc.sh','--version')
    fresh=os.environ.get('TRIAL_CASE')=='fresh'
    if not fresh:
        register(c,a)
        c['before']=inventory()
        browser_flow(c)
    else:admin();close()
    # Replace only the disposable bootstrap wrapper. Keep its H2 and predecessor.
    hosted()
    assert docker('inspect','-f','{{.Id}}','sv-idp')==a['IDP_ID']
    docker('stop','-t','60',a['IDP_ID'])
    docker('rm',a['IDP_ID'])
    a['IDP_ID']=values['IDP_ID']=values['S0_LOGIN_ID']=docker('run','-d','--restart','unless-stopped','--name','sv-idp',
       '-p',addr+':443:8443','-p','127.0.0.1:8443:8443','-v',h.VOL+':/opt/keycloak/data',
       '-v',str(HOME/'cert')+':/run/certs:ro','-e','KC_DB=dev-file','-e','KC_HEALTH_ENABLED=true',h.IMAGE,
       'start','--hostname=https://'+s.HOST,'--hostname-strict=true','--http-enabled=false','--cache=local',
       '--https-certificate-file=/run/certs/server-chain.pem','--https-certificate-key-file=/run/certs/server-key.pem')
    for _ in range(100):
        try:
            if jwks():break
        except Exception:time.sleep(1)
    else:raise TimeoutError()
    log('OLD_TLS_ONLY')
    base=Path('/opt/saintvision')
    base.mkdir(mode=0o700,exist_ok=True)
    assert base.resolve()==base and base.stat().st_uid==0
    base.chmod(0o700)
    api=ThreadingHTTPServer(('127.0.0.1',8080),Api)
    threading.Thread(target=api.serve_forever,daemon=True).start()
    baseline=jwks()
    keys=ROOT/'jwks.json'
    keys.write_text(json.dumps(fetch(s.ISSUER+'/protocol/openid-connect/certs')))
    keys.chmod(0o644)
    docker('run','-d','--name','api-stub','--network','none','-v',str(keys)+':/run/saintvision/jwks.json:ro','--entrypoint','/bin/bash',h.IMAGE,'-c','sleep 7200')
    c.update(login_id=a['IDP_ID'],old_args={'LOGIN':a['IDP_ID'],'API':'api-stub'},s0_inputs={'admin':a},login_blocks={k:(D/(k+'.1')).read_text() for k in ['T0','156a','156b','156c']})
    log('R7_SYNTHETIC_API_PORTAL')
    backup(c)
    log('R7_DECRYPT_HASH_OK')
    restore(c,'test-restore')
    docker('run','--rm','--network','none','-v','test-restore:/opt/keycloak/data','-e','KC_DB=dev-file',h.IMAGE,'export','--realm','saintvision','--dir','/tmp/verify','--users','realm_file')
    log('RESTORE_OFFLINE_EXPORT_OK')
    import cold_field as cf,shlex,re,shutil,field
    base=field.BASE
    shutil.copyfile(D/'field.py',base/'h2-transition.py')
    (base/'h2-transition.py').chmod(0o600)
    job=c['cold_records']['S1']['job']
    params={k:str(v) for k,v in values.items() if k.startswith('S0_') or k=='IDP_ID'}
    params.update(H2_R7_SHA=cf.sha((base/'r7.sha256').read_bytes()),H2_JOB=str(job),H2_CIPHER=(job/'cipher.sha256').read_text().split()[0],
                  H2_RESTORE_PLAIN=(job/'plain.sha256').read_text().split()[0],H2_RESTORED='ISOLATED_OK',H2_FROZEN='YES')
    def block(mode,pattern):
        log('BLOCK',mode)
        env=''.join('export '+k+'='+shlex.quote(v)+'\n' for k,v in params.items())
        raw=cf.terminal(c,'251'+mode,env+(D/(mode+'.1')).read_text())
        match=re.search('(?m)^'+pattern,raw)
        assert match
        return match[1] if match.groups() else None
    params['H2_PLAN']=block('prepare','H2_READY ([a-f0-9]{64})')
    def cut(mode):
        env=''.join('export '+k+'='+shlex.quote(v)+'\n' for k,v in params.items())
        raw=cf.terminal(c,'interrupt',env+'python3 -B '+str(D/'cut.py')+' '+mode)
        assert 'CUT_OK' in raw.splitlines()
        log('CUT_OK',mode)
    if False:
        cut('trial')
        block('rollback','H2_ORIGINAL_RESTORED')
        assert jwks()==baseline
        field.W.rename(base/'retained-cut-proof')
        params['H2_PLAN']=block('prepare','H2_READY ([a-f0-9]{64})')
        log('INTERRUPTED_FREEZE_ROLLBACK_OK')
    old_admin,old_close,old_kc=admin,close,kc
    def https_admin():
        secret=(HOME/'env').read_text().split('SV_IDP_ADMIN_PASSWORD=')[1].splitlines()[0]
        docker('exec',cid,'/opt/keycloak/bin/kcadm.sh','config','truststore','--trustpass','public-only','/run/public.jks')
        docker('exec','-i',cid,'bash','-ec','read -r KC_CLI_PASSWORD; export KC_CLI_PASSWORD; exec /opt/keycloak/bin/kcadm.sh config credentials --server https://'+s.HOST+':8443 --realm master --user trial-admin',data=(secret+'\n').encode())
    def https_close():
        b=render((D/'166tls.1').read_text(),IDP_ID=cid,ADMIN='trial-admin')
        raw=cf.terminal(c,'166tls','export S0_LOGIN_HOST='+s.HOST+' S0_LOGIN_PORT=8443 S0_LOGIN_ID='+cid+'\n'+b)
        assert 'ADMIN_LOGOUT_ACCEPTED\nADMIN_FILE_ABSENT\nADMIN_SESSION_CLEARED' in raw
        log('ADMIN_LOGOUT_PROVEN')
    def https_kc(op,path,*opts,body=None):
        raw=docker('exec','-i',cid,'/opt/keycloak/bin/kcadm.sh',op,path,'-r','saintvision',*opts,data=json.dumps(body).encode() if body else b'')
        return json.loads(raw) if raw else None
    globals().update(admin=https_admin,close=https_close,kc=https_kc)
    def portal():
        import pexpect
        subrepo=D.parent/'newproduct'
        folder=ROOT/'s2client'
        record=ROOT/'s2record'
        for f in folder,record:f.mkdir(mode=0o700)
        for fn in ('s0_login.py','s2_loopback.py'):
            (values['S2_KIT']/fn).write_bytes((D/'modern'/fn).read_bytes())
        env={k:str(v) for k,v in values.items()}
        env.update(a)
        env.update(IDP_ID=cid,S0_LOGIN_ID=cid,PRIVATE=str(folder),S2_RECORD=str(record),REPO=str(subrepo),PYTHON_BIN=sys.executable,ORIGIN=ORIGIN,IMPACT_ACCEPTED='yes')
        def cmd(tag):
            raw=(D/'modern'/(tag+'.1')).read_text()
            for k,v in env.items():raw=re.sub("(?m)^export "+k+"='<[^']+>'","export "+k+"="+shlex.quote(v),raw)
            if tag in ('264','265a'):
                raw=render(raw,STEP=env['STEP'])
            return raw
        def execute(tag):
            log('FIELD_ADMIN',tag)
            shell=pexpect.spawn('/bin/bash',['--norc','--noprofile','-i'],env=dict(os.environ,**env,HISTFILE='/dev/null',PS1='RUN> '),encoding='utf8',timeout=130,echo=False,dimensions=(65,260))
            shell.delaybeforesend=.1
            try:
                shell.expect_exact('RUN> ')
                shell.sendline("bind 'set enable-bracketed-paste on'")
                shell.expect_exact('RUN> ')
                script=(D/'T0.1').read_text()+'\n'+cmd('200s')+'\n'+(cmd(tag) if tag!='200s' else '')+'\nprintf "CHECK_RC_%s\\n" "$?"'
                shell.send('\x1b[200~'+script+'\x1b[201~')
                shell.sendline()
                shell.expect(r'REVIEW_REQUIRED ([0-9a-f]{64})')
                pin=shell.match[1]
                assert pin==env.setdefault('S0_REVIEWED_SHA256',pin)
                if tag=='200t':
                    for k in ['IDP_ID','REALM','REALM_ID','OWNER_ID','ADMIN']:
                        shell.expect_exact(': ')
                        shell.sendline(env[k])
                    shell.expect(r'(?i)password:\s*')
                    shell.sendline((HOME/'env').read_text().split('SV_IDP_ADMIN_PASSWORD=')[1].splitlines()[0])
                    shell.expect_exact('OK S0_LOGIN')
                if tag=='264' and env['STEP']=='place':
                    for key in ('IDP_ID','REALM'):
                        shell.expect_exact(': ')
                        shell.sendline(env[key])
                if tag in ('200b','200c','265b','265c'):
                    shell.expect(r'번호 ([0-9]{4}):')
                    shell.sendline('sv-portal '+shell.match[1])
                shell.expect(r'CHECK_RC_([0-9]+)')
                if shell.match[1]!='0':
                    log('TRIAL_STOP',tag,re.findall(r'STOP NB265 [a-zA-Z]+|STOP ADMIN CLI [A-Z ]+|ACTIVE [0-9]+ OFFLINE [0-9]+',shell.before))
                    raise ValueError('stop')
                if tag=='265a':
                    if env['STEP'] in ('read','read-restore'):
                        a,b=re.search(r'NB265_(?:RESTORE_)?REVIEW ([a-f0-9]{64}) ([a-f0-9]{64})',shell.before).groups()
                        env.update(NARROW_BEFORE=a,NARROW_EVENTS=b)
                    else:assert 'S17_EXACT_OK' in shell.before
                if tag=='200a':
                    assert 'OK preflight LEGACY_PATH_WILDCARD '+str(int('NARROW_BEFORE' not in env)) in shell.before
                if tag=='265b':assert 'OK narrow LEGACY_PATH_WILDCARD 0' in shell.before
                if tag=='265c':assert 'OK restore LEGACY_PATH_WILDCARD 1' in shell.before
            finally:shell.close(force=True)
        b=render((D/'166tls.1').read_text(),IDP_ID=cid,ADMIN='trial-admin')
        def refuse(port):
            p=sp.run(['bash'],env=dict(os.environ,S0_LOGIN_ID=cid,S0_LOGIN_HOST=s.HOST,S0_LOGIN_PORT=port),input=((D/'T0.1').read_text()+'\n'+b).encode(),capture_output=True,timeout=90)
            assert p.returncode==(3 if port=='8443' else 2) and b'ADMIN_SESSION_CLEARED' not in p.stdout
        refuse('443')
        refuse('8443')
        docker('exec',cid,'/opt/keycloak/bin/kcadm.sh','config','truststore','--trustpass','public-only','/run/public.jks')
        refuse('8443')
        # Fixture built only the public trust setting, with no credentials or pending login.
        docker('exec',cid,'sh','-ec','f=/opt/keycloak/.keycloak/kcadm.config; test -f "$f" && test ! -L "$f"; rm -- "$f"; test ! -e "$f" && test ! -L "$f"')
        log('FIELD_ADMIN_NEGATIVE_OK')
        execute('200s')
        execute('200t')
        https_close()
        execute('200t')
        execute('200a')
        # Only synthetic records, no assertion of actual site history.
        dst=base/'s2_narrow.py'
        shutil.copyfile(D/'modern/s2_narrow.py',dst)
        dst.chmod(0o600)
        env.update(STEP='read',NARROW_FROZEN='YES',NARROW_BACKUP='VERIFIED',NARROW_EVIDENCE=cf.sha(b'disposable realm in this job'),NARROW_DECISION='NO_DEPENDENCY_30D')
        def callback(file,action,ok=True):
            result=sp.run([sys.executable,'-IB',D/'modern'/file,action,'--realm',env['REALM'],'--kcadm','/root/sv-login-admin/kcadm'],capture_output=True,timeout=120)
            assert result.returncode==(0 if ok else 1)
            if ok:assert b'verified' in result.stdout
            else:assert b'Client check incomplete' in result.stderr
            log('CALLBACK_RESULT',file,action,ok)
        def relay(mode):
            env['STEP']=mode
            execute('264')
        execute('265a')
        relay('place')
        callback('old_callback.py','check-off',False)
        relay('remove')
        execute('265b')
        relay('place')
        callback('old_callback.py','check-off')
        relay('remove')
        env['STEP']='read-restore'
        execute('265a')
        env['NARROW_DECISION']='RESTORE_APPROVED'
        execute('265c')
        env.update(STEP='read',NARROW_DECISION='NO_DEPENDENCY_30D')
        execute('265a')
        execute('265b')
        execute('200a')
        log('NARROW_RESTORE_REPEAT_OK')
        tls=ROOT/'tls'
        tls.mkdir(mode=0o700)
        trial_tls.prepare(tls,ca)
        users=dict(l.split('=',1) for l in (HOME/'env-users').read_text().splitlines())
        c['actor']=trial_realm.TrialLogin(s.ISSUER,users['SV_USER1_PASSWORD'],lambda *args:None)
        for step in ['inspect','open','assign','close','flow','password','otp','client','enable']:
            log('PRODUCT',step)
            if step=='enable':execute('200b')
            s.cmd('bash','deploy/intranet/idp-approval-client.sh',step,cwd=subrepo,env=dict(os.environ,**env))
            if step=='assign':
                with sync_playwright() as pw,trial_tls.receiver(tls):
                    browser=pw.chromium.launch(headless=True,args=[*trial_tls.ARGS,'--no-proxy-server'])
                    try:assert c['actor'].enroll(browser)
                    finally:browser.close()
        config=(tls/'enroll.conf').read_text().replace('127.0.0.1:443 ssl','127.0.0.1:18443 ssl').replace('server_name portal.sv.lan','server_name 127.0.0.1').replace('location / { return 404; }','location = /approval-callback { default_type text/html; return 200 "ok"; } location = / { default_type text/html; return 200 "ok"; } location / { return 404; }').replace('enroll.pid','receiver.pid')
        (tls/'receiver.conf').write_text(config)
        run('nginx','-c',tls/'receiver.conf')
        browser_flow(c)
        env['STEP']='s17'
        execute('265a')
        relay('place')
        try:
            callback('old_callback.py','check-off',False)
            for action in ('check-off','add','check-on','remove','check-off'):
                callback('callback.py',action)
        finally:relay('remove')
        env['STEP']='s17'
        execute('265a')
        log('S17_CALLBACKS_OK')
        execute('200c')
        https_close()
        log('FIELD_ADMIN_OK')
    tick=clock()
    for role in ('trial','live'):
        cid=block(role,'H2_'+role.upper()+' ([a-f0-9]{64}) 26.8.4')
        log('TLS_RESTORED',role,round(clock()-tick,2))
        if not fresh:check(c,role)
        else:https_admin();https_close()
        params['H2_LOGIN_VERIFIED']=cid
        tick=clock()
    assert block('confirm','LOGIN_CONTAINER ([a-f0-9]{64}) KEYCLOAK_26.8.4')==cid

    os.environ['H2_R8_SHA']=block('package','H2_NEW_BACKUP_REVIEW ([a-f0-9]{64})')
    c['login_id']=c['old_args']['LOGIN']=cid
    for tag in 'abc':c['login_blocks']['156'+tag]=(D/('r8'+tag+'.1')).read_text()
    os.environ['IDP_ID']=cid
    cf.cold(c,'S2')
    restore(c,'test-new-restore')
    docker('run','--rm','--network','none','-v','test-new-restore:/opt/keycloak/data','-e','KC_DB=dev-file',field.NEW,'export','--realm','saintvision','--dir','/tmp/verify','--users','realm_file')
    log('NEW_RESTORE_OK')
    if fresh:portal()
    else:check(c,'after-backup')
    block('rollback','H2_ORIGINAL_RESTORED')
    globals().update(admin=old_admin,close=old_close,kc=old_kc)
    assert jwks()==baseline
    if not fresh:browser_flow(c)
    log('FIELD_END_OK')
if __name__=='__main__':
    try:main()
    except BaseException as ex:
        print('STOP',type(ex).__name__,[(Path(t.filename).name,t.lineno) for t in traceback.extract_tb(ex.__traceback__)],flush=True)
        sys.exit(1)
