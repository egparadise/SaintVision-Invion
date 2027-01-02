import subprocess as s, os, time, secrets, json,sys,hashlib,urllib.request,urllib.parse
from pathlib import Path
sys.path.insert(0,str(Path(__file__).parent))
import offline as m
m.DOCKER=['docker']
d=m.docker
version=sys.argv[1]
ref=m.image(version)
print('PULL',version,flush=True)
d('pull',ref,limit=300)
iid=d('image','inspect','-f','{{.Id}}',ref)
folder=Path.cwd()
tool=folder/'clone'
os.umask(0o077)
fixture=folder/'sample.json'
fixture.write_text(json.dumps(dict(realm='sample',enabled=True)))
fixture.chmod(0o644)
os.environ['KC_BOOTSTRAP_ADMIN_PASSWORD']=secrets.token_hex(24)
pw=os.environ['KC_BOOTSTRAP_ADMIN_PASSWORD']
quiet_gen=lambda *args:s.run(args,stdout=s.DEVNULL,stderr=s.DEVNULL,check=True)
quiet_gen('openssl','req','-newkey','rsa:2048','-x509','-subj','/CN=idp.example.test','-addext','subjectAltName=DNS:idp.example.test','-nodes','-days','2','-keyout','tls.key','-out','tls.pem')
quiet_gen('keytool','-importcert','-noprompt','-alias','local','-file','tls.pem','-keystore','public.jks','-storetype','JKS','-storepass','public-only')
# Private synthetic key remains in a directory only the runner traverses.
folder.chmod(0o700)
for name in ['tls.key','tls.pem','public.jks']: (folder/name).chmod(0o644)
cid=d('run','--add-host','idp.example.test:127.0.0.1',*[v for name in ('tls.key','tls.pem','public.jks') for v in ['-v',str(folder/name)+':/run/'+name+':ro']],'-d','--log-driver=none','--name','test-idp','-p','127.0.0.1:18080:8080','-v',str(fixture)+':/opt/keycloak/data/import/sample-realm.json:ro','-e','KC_BOOTSTRAP_ADMIN_USERNAME=synthetic','-e','KC_BOOTSTRAP_ADMIN_PASSWORD',ref,'start-dev','--import-realm','--https-certificate-file=/run/tls.pem','--https-certificate-key-file=/run/tls.key')
base='http://127.0.0.1:18080'
try:
    for i in range(150):
        try:
            with urllib.request.urlopen(base+'/realms/sample/.well-known/openid-configuration',timeout=2): break
        except Exception:time.sleep(1)
    else: raise RuntimeError('setup')
    with urllib.request.urlopen(base+'/realms/master/protocol/openid-connect/token',data=urllib.parse.urlencode(dict(client_id='admin-cli',grant_type='password',username='synthetic',password=pw)).encode()) as r: tok=json.load(r)['access_token']
    def get(name,path):
        with urllib.request.urlopen(urllib.request.Request(base+'/admin/realms/'+name+path,headers={'Authorization':'Bearer '+tok})) as r: return json.load(r)
    expected={label:dict(Users=get(name,'/users/count'),Clients=len(get(name,'/clients')),Flows=len(get(name,'/authentication/flows'))) for label,name in [('master','master'),('site','sample')]}
    if version=='26.8.4':
        import counts,contextlib,io
        with urllib.request.urlopen(urllib.request.Request(base+'/admin/realms/sample',headers={'Authorization':'Bearer '+tok})) as r: rid=json.load(r)['id']
        quiet_gen('docker','exec',cid,'/opt/keycloak/bin/kcadm.sh','config','truststore','--trustpass','public-only','/run/public.jks')
        os.environ.update(IDP_ID=cid,S0_LOGIN_ID=cid,S0_LOGIN_PORT='8443',S0_LOGIN_HOST='idp.example.test')
        login=s.run(['docker','exec',cid,'/bin/bash','-c','exec /opt/keycloak/bin/kcadm.sh config credentials --server https://idp.example.test:8443 --realm master --user synthetic --password "$KC_BOOTSTRAP_ADMIN_PASSWORD"'],capture_output=True)
        if login.returncode:
            print('LOGIN_FAILED', [k for k in (b'PKIX',b'SSL',b'invalid_grant',b'refused',b'not found') if k in login.stderr])
            raise SystemExit(2)
        totals=[','.join(map(str,expected[label].values())) for label in ('master','site')]
        with contextlib.redirect_stdout(io.StringIO()):
            counts.main('sample',rid,*totals)
            try:counts.main('sample',rid,'0,0,0',totals[1])
            except ValueError:pass
            else:raise RuntimeError('wrong counts')
        print('COUNTS_OK',flush=True)
    d('stop','-t','45',cid)
    d('cp',cid+':/opt/keycloak/data/h2',str(folder/'h2'))
finally:d('rm','-fv',cid)
s.run(['tar','-cf','archive.tar','h2'],check=True)
pin=m.sha(folder/'archive.tar')
os.environ['GNUPGHOME']=str(folder/'gpg')
Path('gpg').mkdir(mode=0o700)
g=['gpg','--batch','--quiet']
def quiet(*cmd):
    s.run(cmd,check=True,stdout=s.DEVNULL,stderr=s.DEVNULL)
quiet(*g,'--pinentry-mode','loopback','--passphrase','','--quick-generate-key','Synthetic','rsa2048','encrypt','1d')
quiet(*g,'-r','Synthetic','-o','cipher','-e','archive.tar')
finger=s.check_output([*g,'--with-colons','--list-keys'],stderr=s.DEVNULL).decode().split('fpr:::::::::')[1].split(':')[0]
cmd=[*g,'--status-fd','2','--decrypt','cipher']
fprs=[finger,finger]
assert m.pipe(cmd,['sha256sum'],fprs).split()[0].decode()==pin
try:m.pipe(cmd,['sha256sum'],['0'*40,finger])
except ValueError:pass
else:raise RuntimeError('wrong recipient')
print('GPG_OK',flush=True)
cut=int(time.time()*1000)-1
print('FIXTURE_OK',flush=True)
for bad,stream in [('0'*64,cmd),(pin,['bash','-c','cat archive.tar; exit 1'])]:
    try: m.clone(version,iid,tool,stream,bad,'sample',cut,expected,fprs)
    except (ValueError,s.CalledProcessError):m.empty()
    else:raise RuntimeError('bad stream')
print('STREAM_REFUSED',flush=True)
try: data,restored=m.clone(version,iid,tool,cmd,pin,'sample',cut,expected,fprs)
except s.CalledProcessError as e:
    import re
    print(re.findall(rb'STEP [a-z0-9 ]+',e.stderr or b''))
    print('phase',e.stdout in (b'',None),b'PLAIN_OK' in (e.stdout or b''),b'BOOTSTRAP_OK' in (e.stdout or b''),e.returncode)
    raise SystemExit(2)
assert restored==m.sha(folder/'h2/keycloakdb.mv.db')
print('EXPORT_AND_DB_HASH_OK')
print('OFFLINE_RESTORE_OK')
