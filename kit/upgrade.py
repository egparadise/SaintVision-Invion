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
                page.route(redirect+'*',lambda route:route.fulfill(status=200,body='received'))
                verifier=secrets.token_urlsafe(48)
                challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
                state=secrets.token_urlsafe(25)
                oidc=s.ISSUER+'/protocol/openid-connect/'
                page.goto(oidc+'auth?'+urlencode(dict(client_id=client,redirect_uri=redirect,response_type='code',scope='openid inv.api',nonce=secrets.token_urlsafe(24),state=state,code_challenge=challenge,code_challenge_method='S256',prompt='login')))
                c['actor'].sign_in(page,'requester')
                page.wait_for_url(lambda u:u.split('?')[0]==redirect)
                q=parse_qs(urlsplit(page.url).query)
                assert q['state']==[state] and len(q['code'])==1
                result=fetch(oidc+'token',dict(grant_type='authorization_code',client_id=client,redirect_uri=redirect,code=q['code'][0],code_verifier=verifier))
                assert result.get('access_token') and result.get('id_token')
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
        for client in ['sv-portal','sv-approval']:
            obj,=read('clients','-q','clientId='+client)
            item=read('clients/'+obj['id'])
            facts[client]={k:item.get(k) for k in ('id','clientId','enabled','publicClient','redirectUris','webOrigins','standardFlowEnabled','directAccessGrantsEnabled','implicitFlowEnabled','serviceAccountsEnabled','authenticationFlowBindingOverrides')}
            facts[client]['attributes']={k:item['attributes'].get(k) for k in ('pkce.code.challenge.method','post.logout.redirect.uris','access.token.lifespan','use.refresh.tokens','access.token.header.type.rfc9068')}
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

def upgrade(c):log("BASELINE_ONLY")

class Api(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if self.path=='/readyz' else 404);self.end_headers()
    def log_message(self,*a):pass
def check(c,phase):
    log('INVENTORY',phase)
    now=inventory()
    diff=[k for k in now if c['before'][k]!=now[k]]
    if diff:log('MISMATCH',*diff)
    assert not diff
    browser_flow(c)
    log('CHECK_OK',phase)
def restore(c,vol):
    assert vol.startswith('test-') and vol not in docker('volume','ls','-q').splitlines()
    docker('volume','create',vol)
    path=Path(docker('volume','inspect','-f','{{.Mountpoint}}',vol))
    assert path==Path('/var/lib/docker/volumes')/vol/'_data' and not any(path.iterdir())
    run('tar','-xpf','-','--numeric-owner','-C',path,data=c['archive'])
    assert (path/'h2/keycloakdb.mv.db').stat().st_size>0
def ready(c,name='sv-idp'):
    for _ in range(150):
        if docker('inspect','-f','{{.State.Running}}',name)!='true':raise RuntimeError('not running')
        try:
            for ip,port in c['h2']['endpoints']:
                data=run('curl','--noproxy','*','--max-time','3','-fsS','--cacert',ca,'--connect-to',f'{s.HOST}:443:{ip}:{port}',s.ISSUER+'/.well-known/openid-configuration')
                assert json.loads(data)['issuer']==s.ISSUER
            return
        except Exception:time.sleep(1)
    raise TimeoutError()
def launch(c,image,vol,pg=None):
    args=['run','-d','--name','sv-idp','--log-driver','none','--network','trial-private',
          '-p',c['address']+':443:8443','-p','127.0.0.1:8443:8443','-v',str(HOME/'cert')+':/run/certs:ro',
          '-v',str(HOME/'keycloak.env')+':/run/secrets/keycloak.env:ro']
    if pg:args+=pg
    else:args+=['-v',vol+':/opt/keycloak/data','-e','KC_DB=dev-file']
    docker(*args,image,'start','--hostname=https://'+s.HOST,'--hostname-strict=true','--http-enabled=true','--https-certificate-file=/run/certs/server-chain.pem','--https-certificate-key-file=/run/certs/server-key.pem')
def stop():
    docker('stop','-t','60','sv-idp')
    assert docker('inspect','-f','{{.State.Status}}','sv-idp')=='exited'
def retire(tag):
    stop();docker('rename','sv-idp','trial-'+tag)
def main():
    hosted()
    os.umask(0o077)
    assert not os.environ.get('PYTHONOPTIMIZE') and __debug__
    ROOT.mkdir(mode=0o700)
    docker('network','create','trial-private')
    addr=docker('network','inspect','-f','{{(index .IPAM.Config 0).Gateway}}','trial-private')
    c=dict(address=addr,private=ROOT,phase=log,issuer=s.ISSUER,login_ca=ca,old_ready='http://127.0.0.1:8080/readyz')
    log('SOURCE_PAIR')
    values,a,_,_=s.login(repo,addr,start_idp=lambda *args:h.start(c,*args))
    assert '26.4.7' in docker('exec','sv-idp','/opt/keycloak/bin/kc.sh','--version')
    register(c,a)
    c['before']=inventory()
    browser_flow(c)
    api=ThreadingHTTPServer(('127.0.0.1',8080),Api)
    threading.Thread(target=api.serve_forever,daemon=True).start()
    keys=ROOT/'jwks.json'
    keys.write_text(json.dumps(fetch(s.ISSUER+'/protocol/openid-connect/certs')))
    keys.chmod(0o644)
    docker('run','-d','--name','api-stub','--network','none','-v',str(keys)+':/run/saintvision/jwks.json:ro','--entrypoint','/bin/bash',h.IMAGE,'-c','sleep 7200')
    c.update(login_id=a['IDP_ID'],old_args={'LOGIN':a['IDP_ID'],'API':'api-stub'},s0_inputs={'admin':a},login_blocks={k:(D/(k+'.1')).read_text() for k in ['T0','156a','156b','156c']})
    log('R7_SYNTHETIC_API_PORTAL')
    cold.cold(c,'S1')
    log('R7_DECRYPT_HASH_OK')
    restore(c,'test-restore')
    docker('run','--rm','--network','none','-v','test-restore:/opt/keycloak/data','-e','KC_DB=dev-file',h.IMAGE,'export','--realm','saintvision','--dir','/tmp/verify','--users','realm_file')
    log('RESTORE_OFFLINE_EXPORT_OK')
    retire('original')
    launch(c,h.IMAGE,'test-restore')
    ready(c)
    check(c,'old-restored')
    upgrade(c)
    log('END_OK')
if __name__=='__main__':
    try:main()
    except BaseException as err:
        log('FAIL',type(err).__name__,[(Path(t.filename).name,t.lineno) for t in traceback.extract_tb(err.__traceback__) if Path(t.filename).parent==D])
        sys.exit(1)
