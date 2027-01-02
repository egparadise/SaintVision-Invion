"""Only synthetic people on an isolated hosted runner. No stored browser state or traces."""
import os, json, time, base64, hmac, secrets, shutil, socket, subprocess as sp, contextlib, re
from pathlib import Path
from uuid import uuid4
from hashlib import sha256
from urllib.parse import urlencode
import pexpect
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from playwright.sync_api import sync_playwright
import s0_fixture as s0
import s2_loopback as loop
from s5_s8 import Middle, ORIGIN, db, pin, OLD, one, HEX
from db_stages import cmd,docker
from inv.identity import public_subject
import provision_operator_grants as grants
import psycopg

from trial_realm import TrialLogin
import h2_front

class Realm(TrialLogin):
    tick=None
    def __init__(self,repo,log):
        self.log=log
        s0.ROOT.mkdir(mode=0o700)
        docker('network','create','trial-private')
        address=docker('network','inspect','-f','{{(index .IPAM.Config 0).Gateway}}','trial-private')
        self.state={}
        self.values,self.admin,_,_=s0.login(repo,address,start_idp=lambda *a:h2_front.start(self.state,*a))
        self.issuer=s0.ISSUER
        self.check_pair()
        self.subject=public_subject(s0.ISSUER,self.admin['OWNER_ID'])
        self.home=s0.ROOT/'approval'
        self.home.mkdir()
        self.fields={k:v for k,v in self.admin.items() if k!='ADMIN'}
        self.fields.update(PRIVATE=str(self.home),ORIGIN=ORIGIN)
        self.password=dict(l.split('=',1) for l in Path('/srv/trial-idp/env-users').read_text().splitlines())['SV_USER1_PASSWORD']
        self.log('REALM_READY')
    def admin_login(self):
        docker('exec','sv-idp','sh','-ec','. /run/secrets/keycloak.env; export KC_CLI_PASSWORD=$KC_BOOTSTRAP_ADMIN_PASSWORD; exec /opt/keycloak/bin/kcadm.sh config credentials --server http://localhost:8080 --realm master --user "$KC_BOOTSTRAP_ADMIN_USERNAME"')
    def check_pair(self):
        def names(*flags):
            return set(docker('ps',*flags,'--filter','volume='+h2_front.VOL,'--format','{{.Names}}').splitlines())
        assert names('-a')=={h2_front.OLD,'sv-idp'} and names()=={'sv-idp'}
        assert docker('inspect','-f','{{.State.Status}}',h2_front.OLD)=='exited'
        assert docker('inspect','-f','{{.Id}}','sv-idp')==self.admin['IDP_ID']
        self.log('CHECK_H2_RUNNING_ONE_EXITED_ONE')
    def register(self,browser):
        self.admin_login()
        def kc(op,path,*args,body=None):
            return sp.run(['docker','exec','-i','sv-idp','/opt/keycloak/bin/kcadm.sh',op,path,'-r','saintvision',*args],
                capture_output=True,check=True,input=json.dumps(body).encode() if body else None).stdout
        def read(path,*args):return json.loads(kc('get',path,*args))
        def update(path,record):kc('update',path,'-n','-f','-',body=record)
        backup=s0.ROOT/'backup'
        backup.mkdir()
        def action(op):loop.apply(op,read,update,backup/'old.json')
        action('preflight')
        for step in ('inspect','open','assign','close','flow','password','otp','client'):
            self.log('S2',step)
            cmd('bash','deploy/intranet/idp-approval-client.sh',step,env=dict(os.environ,**self.fields,IMPACT_ACCEPTED='yes'))
            if step=='assign':
                assert self.enroll(browser)
        action('register')
        action('check')
        self.log('S2_REAL_OTP_ENROLLED')
def trust(ca,name):
    folder=Path('/root/.pki/nssdb')
    folder.mkdir(parents=True,exist_ok=True)
    store='sql:'+str(folder)
    if not (folder/'cert9.db').exists():cmd('certutil','-N','--empty-password','-d',store)
    cmd('certutil','-A','-d',store,'-t','C,,','-n',name,'-i',ca)

def tls(p):
    def ssl(*args):cmd('openssl',*args,cwd=p)
    ssl('req','-x509','-newkey','rsa:3072','-nodes','-days','2','-subj','/CN=Trial portal CA','-addext','basicConstraints=critical,CA:TRUE','-keyout','ca.key','-out','ca.crt')
    ssl('req','-new','-newkey','rsa:2048','-nodes','-subj','/CN=127.0.0.1','-keyout','server.key','-out','req')
    (p/'ext').write_text('subjectAltName=IP:127.0.0.1,DNS:portal.sv.lan\nbasicConstraints=critical,CA:FALSE\nextendedKeyUsage=serverAuth\n')
    ssl('x509','-req','-in','req','-CA','ca.crt','-CAkey','ca.key','-CAcreateserial','-days','1','-extfile','ext','-out','server.crt')
    (p/'ca.key').unlink()
    trust(p/'ca.crt','trial-portal')
    (p/'enroll.conf').write_text(f"""user root;
pid {p}/enroll.pid;
error_log /dev/null crit;
events {{}}
http {{
    access_log off;
    server {{
        listen 127.0.0.1:443 ssl;
        server_name portal.sv.lan;
        ssl_certificate {p}/server.crt;
        ssl_certificate_key {p}/server.key;
        location = /callback {{ default_type text/html; add_header Cache-Control no-store; return 200 '<body>Trial enrollment received</body>'; }}
        location / {{ return 404; }}
    }}
}}""")
    (p/'known').write_text('127.0.0.1 '+Path('/etc/ssh/ssh_host_ed25519_key.pub').read_text())
    (p/'trial.conf').write_text(f"""user root;
pid {p}/nginx.pid;
error_log /dev/null crit;
events {{}}
http {{
    access_log off;
    include /etc/nginx/mime.types;
    server {{
        listen 127.0.0.1:18443 ssl;
        ssl_certificate {p}/server.crt;
        ssl_certificate_key {p}/server.key;
        root {p}/web;
        location /v1/ {{ proxy_pass http://127.0.0.1:18081; proxy_set_header Host $http_host; proxy_buffering off; }}
        location / {{ try_files $uri /index.html; }}
    }}
}}""")

class Screen(Middle):
    def block(self,n,pc,marker=None,**kw):
        self.c['db_log']('BLOCK',n)
        return super().block(n,pc,marker,**kw)
    def screen_prepare(self):
        f=self.f
        out=f['auth_out']
        text=self.block('199b','pc3',ISSUER=s0.ISSUER,LOGIN_CA=f['login_ca'],DIR=self.c['config_dir'],API_SHA=pin(self.c['config_dir']/'api.json'),OUT=out)
        auth=out/'public/auth-config.js'
        assert pin(auth)+'  '+str(auth) in text
        web=self.c['private']/'web'
        shutil.copytree('/root/trial-web',web)
        shutil.copyfile(auth,web/'auth-config.js')
        assert pin(web/'auth-config.js')==pin(auth)
    @contextlib.contextmanager
    def screen(self):
        p=self.c['private']
        self.block('199d','pc3')
        try:
            with contextlib.ExitStack() as stack:
                for port,args in [(18081,['ssh','-NT','-b','192.0.2.5','-i',p/'fixture','-o','IdentitiesOnly=yes','-o','ExitOnForwardFailure=yes','-o','StrictHostKeyChecking=yes','-o','UserKnownHostsFile='+str(p/'known'),'-L','127.0.0.1:18081:127.0.0.1:8080','sv-screen@127.0.0.1']),
                                  (18443,['nginx','-c',p/'trial.conf','-g','daemon off;'])]:
                    proc=stack.enter_context(sp.Popen(args,stdout=sp.DEVNULL,stderr=sp.DEVNULL))
                    stack.callback(proc.terminate)
                    for _ in range(100):
                        assert proc.poll() is None
                        try:
                            with socket.create_connection(('127.0.0.1',port),timeout=.3):break
                        except OSError:time.sleep(.1)
                    else:raise TimeoutError
                yield
        finally:self.block('199e','pc3')
    def start_after_kill(self,identity,before,end):
        self.c['db_log']('S7_UI_202_APPLIED')
        try:
            return super().start_after_kill(identity,before,end)
        except Exception:
            # Preserve the original result. Replay only the read-only guard, never the command.
            try:
                import traceback,sys,replace_guard
                from unittest.mock import patch
                c=self.c
                if not docker('ps','-aq','--filter','name=^/saintvision-worker$'):
                    try:
                        fields={k:str(v) for k,v in c['fields'].items()}
                        fields['S4_PHASE']='worker'
                        with patch.dict(os.environ,fields), patch.object(sys,'argv',['replace_guard.py','guard']):
                            replace_guard.main()
                    except Exception as exc:
                        lines=[x.lineno for x in traceback.extract_tb(exc.__traceback__) if Path(x.filename).name=='replace_guard.py']
                        c['db_log']('DIAG_GUARD',type(exc).__name__,lines)
                    else:c['db_log']('DIAG_GUARD_RECHECK_PASSED')
            except Exception:
                pass
            raise
    def cancelled(self,before):
        super().cancelled(before)
        self.c['db_log']('S7_AFTER_FOUR_EVIDENCE_EIGHT_EVENTS')
    def old_nodes(self):
        c=self.c
        assert self.stopped()
        assert db(c,'SELECT node_id,status FROM inv.nodes WHERE tenant_id=%s ORDER BY node_id',c['tenant'])==c['old_nodes']
        assert db(c,"SELECT NOT EXISTS(SELECT FROM inv.execution_sessions WHERE tenant_id=%s AND node_state<>'stopped') AND NOT EXISTS(SELECT FROM inv.resource_leases WHERE tenant_id=%s AND released_at IS NULL)",c['tenant'],c['tenant'])==[(True,)]
        self.block('169a','pc3','OLD_NODES_OFF ')
        self.call('pc5',OLD,'OLD_NODES_OFF ')

def inputs(c,realm,shell):
    p=c['private']
    web=p/'pc5'
    web.mkdir()
    def run(script,stdin):
        proc=sp.run(['bash','-c',script],input=stdin,text=True,capture_output=True,timeout=240)
        if proc.returncode:
            logkind='COMMAND'
            for code in ('INSTALLATION_OPERATOR_REQUIRED','RECEIPT_KEY_DIFFERS','INVALID_INPUT','CHECK_CONNECTION_AND_INPUT','LOGIN_MEASUREMENT_REQUIRED','INVALID_DOCUMENT'):
                if code in proc.stdout:logkind=code
            c['db_log']('DIAG',logkind,proc.returncode)
        return proc.returncode,proc.stdout
    @contextlib.contextmanager
    def spawn(pc,script):
        assert pc=='pc5'
        with pexpect.spawn('bash',['-c',script],encoding='utf8',echo=False,timeout=60) as t:yield t
    def copy(a,x,b,y,d):
        assert (a,x,b,y) in [('pc3',p/'enable.json','pc5',web/'enable.json'),('pc5',web/'enable.sig','pc3',p/'enable.sig')]
        assert pin(x)==d
        with y.open('xb') as dst:dst.write(x.read_bytes())
        assert pin(y)==d
    a=realm.admin
    f=dict(repos=dict(pc3=c['repo'],pc5=c['repo']),dirs=dict(pc3=p,pc5=web),login_ca=realm.values['S0_CA'],auth_out=p/'auth',
           idp_fields=realm.fields,idp_id=a['IDP_ID'],admin=a['ADMIN'],user_id='usr_'+'0'*26,kill_reason='maintenance',
           owner_key=web/'owner.key',decision=p/'decision',reason='Synthetic owner decision for disposable rehearsal')
    c.update(middle=f,middle_blocks={(n,'bash'):raw for n,raw in json.loads((c['kit']/'middle.json').read_bytes()).items()},
        paste=lambda pc,script,steps:shell(script),spawn=spawn,copy=copy,admin_login=realm.admin_login,login=realm.login,realm=realm,
        cancel_confirmed=True,approve_limits=lambda text,h:'TABLE_SHA256 '+h in text,
        later=dict(capacity={'NODE'+str(i):'4:10737418240'+(':17179869184' if i==5 else '') for i in range(1,6)}))
    m=Screen(c)
    keyargs=dict(TOOL=c['kit']/'login_keys.py',ISSUER=s0.ISSUER,CA=f['login_ca'])
    h=one('^KEYS_SHA256 ('+HEX+')$',m.block('198a','pc3',KEYS_SHA='none',**keyargs))
    m.block('198a','pc3','LOGIN_KEYS_PINNED',KEYS_SHA=h,**keyargs)
    m.block('198b','pc3','LOGIN_KEYS_READY',STEP='fetch',HOURS=166,OUT=p/'jwks.json')
    return m,run

def exercise(c,realm,m,run,key):
    log=c['db_log']
    p=c['private']
    f=m.f
    c['run']=run
    c['channels']={'pc3':run,'pc5':run}
    assert re.fullmatch(HEX,c['db_container']) and docker('inspect','-f','{{.Id}}','saintvision-postgres')==c['db_container']
    c['old_nodes']=db(c,'SELECT node_id,status FROM inv.nodes WHERE tenant_id=%s ORDER BY node_id',c['tenant'])
    assert len(c['old_nodes'])==4 and all(state=='offline' for _,state in c['old_nodes'])
    assert db(c,'SELECT count(*) FROM public.workspaces')==[(3,)]
    assert db(c,'SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s',c['tenant'])==[(False,)]
    m.pending()
    log('PARTIAL_FOUR_PENDING_FOUR_OFFLINE_THREE_WORKSPACES_KILL_OFF')
    owner=Ed25519PrivateKey.generate()
    pwd=secrets.token_hex(26)
    c['answer']=lambda name:pwd if name=='owner' else None
    f['owner_key'].write_bytes(owner.private_bytes(ser.Encoding.PEM,ser.PrivateFormat.PKCS8,ser.BestAvailableEncryption(pwd.encode())))
    f['decision'].write_text(f['reason'])
    for folder,name,k in [('approval-mode','owner',owner),('issuance','product',key)]:
        root=c['trust']/folder
        root.mkdir(exist_ok=True)
        pub=k.public_key()
        digest=sha256(pub.public_bytes(ser.Encoding.DER,ser.PublicFormat.SubjectPublicKeyInfo)).hexdigest()
        with (root/(name+'.pub')).open('xb') as file:file.write(pub.public_bytes(ser.Encoding.PEM,ser.PublicFormat.SubjectPublicKeyInfo))
        with (root/(name+'.spki-sha256')).open('x') as file:file.write(digest)
    f['receipt_spki']=digest
    with psycopg.connect(c['installer'](),autocommit=True) as con:
        person=str(uuid4())
        for role in ('can_contain','can_resume','can_approve'):
            args=dict(grant=role,person_id=person)
            plan=grants.provision(con,c['tenant'],f['user_id'],**args)
            assert grants.provision(con,c['tenant'],f['user_id'],apply=True,confirm=plan['confirm'],reason=f['reason'],**args)['applied']
    realm.check_pair()
    m.api_only()
    closed=m.mode('close-bootstrap')
    assert closed['ledgerSha256']==pin(c['trust']/'issuance/bootstrap'/c['tenant']/'closure.json')
    log('CLOSED_REAL_BOOTSTRAP')
    tls(p)
    trust(f['login_ca'],'trial-login')
    with sync_playwright() as pw:
        browser=c['browser']=pw.chromium.launch(args=['--host-resolver-rules=MAP portal.sv.lan 127.0.0.1'])
        try:
            cmd('nginx','-c',p/'enroll.conf')
            try:realm.register(browser)
            finally:cmd('nginx','-c',p/'enroll.conf','-s','quit')
            m.block('166','pc3','ADMIN_SESSION_CLEARED',IDP_ID=f['idp_id'],ADMIN=f['admin'])
            os.environ['IMPACT_ACCEPTED']='yes'
            m.login()
            log('S6_BROWSER_MEASURED_SIGNED_ENABLED')
            c['run']=c['shell']
            m.stop()
            log('S7_UI_202_FOUR_CANCELLED_FIVE_VERIFIED')
        finally:browser.close()
    Path('/etc/saintvision/handover').mkdir(mode=0o700,exist_ok=True)
    m.limits()
    log('S7_LIMITS_FIVE')
    m.old_nodes()
    log('S8_PARTIAL_OLD_NODES_OFF')
