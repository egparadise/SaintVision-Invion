"""PC3 only. Preserve the original H2 volume. Every invocation checks the immutable source."""
import fcntl, hashlib, ipaddress, json, os, re, stat, subprocess, sys, time
from pathlib import Path
from urllib.parse import urlsplit
OLD='quay.io/keycloak/keycloak@sha256:4ee8200b0fd00de0e3743b48220f4feadbdb52deb29730ed804f9364bc2be23f'
NEW='quay.io/keycloak/keycloak@sha256:d6fa62cdbf02f731d58ecc23d26dc90d3696a7bd839d6452189ad19b454bb165'
BASE=Path('/opt/saintvision')
R7=BASE/'cold-backup-r7'
R8=BASE/'cold-backup-r8'
W=BASE/'h2-2684'
def need(test):
    if not test:raise ValueError(sys._getframe(1).f_lineno)
def run(*args,data=b'',limit=90):
    p=subprocess.run(args,input=data,capture_output=True,timeout=limit)
    if p.returncode:raise RuntimeError(sys._getframe(1).f_lineno)
    return p.stdout.strip()
def d(*args,**kw):return run('docker',*args,**kw).decode()
def sha(raw):return hashlib.sha256(raw).hexdigest()
def safe(p,folder=False,metadata=False):
    st=p.lstat()
    need(p.is_absolute() and p.resolve(strict=True)==p and st.st_uid==0 and not st.st_mode&0o022)
    need(stat.S_ISDIR(st.st_mode) if folder else stat.S_ISREG(st.st_mode) and st.st_nlink==1)
    if not folder and not metadata:return p.read_bytes()
def write(p,content):
    tmp=p.with_name('.partial-'+os.urandom(12).hex())
    with tmp.open('xb') as f:
        os.fchmod(f.fileno(),0o600)
        f.write(content);f.flush();os.fsync(f.fileno())
    publish(tmp,p)
def publish(tmp,p):
    import ctypes
    rename=ctypes.CDLL(None,use_errno=True).renameat2
    rename.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_int,ctypes.c_char_p,ctypes.c_uint]
    rename.restype=ctypes.c_int
    need(tmp.parent==p.parent)
    if rename(-100,os.fsencode(tmp),-100,os.fsencode(p),1)!=0:
        raise OSError(ctypes.get_errno(),'renameat2')
    flushdir(p.parent)
def flushdir(folder):
    fd=os.open(folder,os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)
def save(tag,data):
    write(W/tag,json.dumps(data,sort_keys=True).encode())
def read(tag):return json.loads(safe(W/tag))
def checkkit(folder,listing,pin):
    safe(folder,True)
    raw=safe(listing)
    need(sha(raw)==pin)
    items=dict()
    for line in raw.decode().splitlines():
        digest,name=line.split()
        need(Path(name).name==name and name not in items)
        items[name]=safe(folder/name)
        need(sha(items[name])==digest)
    need(len(items)==19 and set(items)=={f.name for f in folder.iterdir()})
    return items
def info(cid,field):
    return d('inspect','--type','container','-f','{{.'+field+'}}',cid)
def mounts(cid):return json.loads(info(cid,'Mounts | json'))
def refs(vol,all_=False):
    return set(d('ps',*(['-a'] if all_ else []),'-q','--no-trunc','--filter','volume='+vol).split())
def volume(name):
    meta=json.loads(d('volume','inspect',name))[0]
    need(meta['Driver']=='local' and not meta.get('Options') and meta['Name']==name)
    root=Path(meta['Mountpoint'])
    need(root==Path('/var/lib/docker/volumes')/name/'_data' and root.resolve()==root and root.is_dir())
    return root
def generation(cid):
    return info(cid,'State.StartedAt')
def stopped(cid):
    need(info(cid,'State.Status')=='exited' and info(cid,'State.OOMKilled')=='false' and info(cid,'State.ExitCode') in ('0','143'))
def original():
    need(info(src,'Id')==src and info(src,'Name')=='/'+site['container'])
    need(info(src,'Image')==d('image','inspect','-f','{{.Id}}',OLD))
    need(info(src,'HostConfig.RestartPolicy.Name')=='unless-stopped')
    prev=info(site['old'],'Id')
    need(info(prev,'State.Status')=='exited' and refs(site['volume'],True)=={prev,src})
    vm,=[m for m in mounts(src) if m['Destination']=='/opt/keycloak/data']
    need(vm['Type']=='volume' and vm['Name']==site['volume'] and vm['RW'] and Path(vm['Source'])==volume(site['volume']))
    bind,=[m for m in mounts(src) if m['Destination']==site['tls_mount']]
    need(bind['Type']=='bind' and not bind['RW'])
    need(len(mounts(src))==2 and info(src,'HostConfig.NetworkMode') in ('default','bridge'))
    need(json.loads(info(src,'Config.Entrypoint | json'))==['/opt/keycloak/bin/kc.sh'])
    cmd=json.loads(info(src,'Config.Cmd | json'))
    options=['--hostname=https://'+host,'--hostname-strict=true','--http-enabled=false','--https-port=8443',
             '--https-certificate-file='+site['tls_mount']+'/'+site['cert_file'],
             '--https-certificate-key-file='+site['tls_mount']+'/'+site['key_file']]
    need(cmd[0]=='start' and len(set(cmd))==len(cmd) and set(options[4:])<=set(cmd[1:])<=set(options+['--cache=local','--db=dev-file','--health-enabled=true']))
    defaults=json.loads(d('image','inspect','-f','{{json .Config.Env}}',OLD))
    env=json.loads(info(src,'Config.Env | json'))
    allowed={'KC_DB':'dev-file','KC_HEALTH_ENABLED':'true','KC_HTTP_ENABLED':'false','KC_HOSTNAME':'https://'+host,
             'KC_HOSTNAME_STRICT':'true','KC_CACHE':'local','KC_HTTPS_PORT':'8443'}
    for v in env:
        key,sep,val=v.partition('=')
        need(sep and (v in defaults or key in ('KC_BOOTSTRAP_ADMIN_USERNAME','KC_BOOTSTRAP_ADMIN_PASSWORD') or allowed.get(key)==val))
    need(options[0] in cmd or 'KC_HOSTNAME=https://'+host in env)
    diff=d('diff',src)
    need(not any(line.split(' ',1)[-1].startswith(('/opt/keycloak/providers','/opt/keycloak/themes','/opt/keycloak/conf')) for line in diff.splitlines()))
    return bind['Source']
def health(cid):
    need(info(cid,'State.Running')=='true')
    posted=json.loads(info(cid,'NetworkSettings.Ports | json'))
    need({(k,a['HostIp'],a['HostPort']) for k,v in posted.items() for a in (v or [])}=={('8443/tcp',ip,str(port)) for ip,port in site['endpoints']})
    result=[]
    for ip,port in site['endpoints']:
        def get(path):
            return json.loads(run('curl','-fsS','--noproxy','*','--max-time','4','--cacert',ca,'--connect-to',f'{host}:443:{ip}:{port}',site['issuer']+path))
        disc=get('/.well-known/openid-configuration')
        need(disc['issuer']==site['issuer'] and disc['jwks_uri']==site['issuer']+'/protocol/openid-connect/certs')
        keys=get('/protocol/openid-connect/certs')['keys']
        need(keys)
        pem=run('openssl','s_client','-connect',f'{ip}:{port}','-servername',host,'-showcerts',limit=6)
        leaf=sha(subprocess.run(['openssl','x509','-outform','DER'],input=pem+b'\n',capture_output=True,check=True,timeout=6).stdout)
        result.append([leaf,sha(json.dumps(sorted(json.dumps(k,sort_keys=True) for k in keys)).encode())])
    need(result[0]==result[1])
    return result[0]
def wait(cid):
    deadline=time.monotonic()+180
    while time.monotonic()<deadline:
        need(info(cid,'State.Running')=='true')
        try:found=health(cid)
        except (RuntimeError,subprocess.TimeoutExpired):time.sleep(2);continue
        need(found==plan['health'])
        return
    raise TimeoutError()
def verifybackup():
    safe(job/'data.tar.gpg',metadata=True)
    need(digest(job/'data.tar.gpg')==safe(job/'cipher.sha256').decode().split()[0]==os.environ['H2_CIPHER'])
    need(safe(job/'plain.sha256').decode().split()[0]==os.environ['H2_RESTORE_PLAIN'])
    need(os.environ['H2_RESTORED']=='ISOLATED_OK' and os.environ['H2_FROZEN']=='YES')
def prepare():
    need(not (W/'plan').exists() and not (W/'public.jks').exists())
    verifybackup()
    need(refs(site['volume'])=={src})
    tls=original()
    need(Path(tls).resolve()==Path(tls) and ',' not in tls)
    need(sha(safe(ca))==os.environ['S0_CA_SHA256'])
    d('exec',src,'bash','-ec','shopt -s nullglob dotglob; for i in /opt/keycloak/providers/*; do [[ "$i" == /opt/keycloak/providers/README.md ]] || exit 1; done')
    before=health(src)
    need(before[0]==os.environ['S0_LEAF_SHA256'])
    need(src==os.environ['IDP_ID'])
    need(len(site['endpoints'])==2 and ['127.0.0.1',8443] in site['endpoints'])
    lan,=[ip for ip,port in site['endpoints'] if port==443]
    need(not ipaddress.IPv4Address(lan).is_loopback)
    d('pull','-q',NEW,limit=360)
    need('Keycloak 26.8.4' in d('run','--rm','--network','none',NEW,'--version'))
    run('keytool','-importcert','-noprompt','-storetype','JKS','-alias','issuer','-file',ca,'-keystore',W/'public.jks','-storepass','public-only')
    (W/'public.jks').chmod(0o444)
    need(health(src)==before)
    save('plan',dict(old=src,started=generation(src),health=before,tls=tls,trust=sha(safe(W/'public.jks')),ca=sha(safe(ca)),job=str(job),cipher=os.environ['H2_CIPHER'],new=d('image','inspect','-f','{{.Id}}',NEW),nonce=os.urandom(12).hex()))
    print('H2_READY',sha(safe(W/'plan')))
def name(role):return 'sv-h2-'+plan['nonce']+'-'+role
def known(role):
    n=name(role)
    rows=d('ps','-a','--no-trunc','--filter','name=^/'+n+'$','-q').split()
    if not rows:return None
    cid,=rows
    need(info(cid,'Name')=='/'+n and info(cid,'Image')==plan['new'])
    need(info(cid,'Config.Labels | json') and json.loads(info(cid,'Config.Labels | json'))['sv.h2']==plan['nonce'])
    m,=[m for m in mounts(cid) if m['Destination']=='/opt/keycloak/data']
    need(m['Name']==n and refs(n,True)=={cid})
    return cid
def halt(role):
    cid=known(role)
    if cid:
        if info(cid,'HostConfig.RestartPolicy.Name')!='no':d('update','--restart=no',cid)
        if info(cid,'State.Running')=='true':d('stop','-t','60',cid)
        need(info(cid,'State.Status') in ('created','exited'))
def inventory(path):
    rows={'.':(path.stat().st_uid,path.stat().st_gid,path.stat().st_mode,None)}
    for base,dirs,files in os.walk(path,onerror=lambda e:need(False)):
        for child in dirs+files:
            item=Path(base)/child
            st=item.lstat()
            need(not child.endswith('.lock.db') and st.st_dev==path.stat().st_dev)
            need(stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode) and st.st_nlink==1)
            rows[str(item.relative_to(path))]=(st.st_uid,st.st_gid,st.st_mode,None if item.is_dir() else digest(item))
    return rows
def source_stamp():
    stopped(src)
    need(not refs(site['volume']) and generation(src)==plan['started'])
    stamp=sha(json.dumps(inventory(volume(site['volume'])),sort_keys=True).encode())
    stopped(src)
    need(not refs(site['volume']) and generation(src)==plan['started'])
    return dict(sha=stamp,finish=info(src,'State.FinishedAt'),plan=os.environ['H2_PLAN'])
def unchanged():
    need(read('frozen')==source_stamp())
def copy_data(root,dest):
    need(not any(dest.iterdir()) and (root/site['database_file']).stat().st_size>0)
    unchanged()
    before=inventory(root)
    run('cp','-a','--',str(root)+'/.',dest,limit=300)
    need(before==inventory(dest)==inventory(root))
    run('sync','-f',dest)
    unchanged()
def digest(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def launch(role):
    stopped(src)
    n=name(role)
    need(not refs(site['volume']) and not known(role) and n not in d('volume','ls','-q').split())
    need(d('volume','create','--label','sv.h2='+plan['nonce'],n)==n)
    need(not refs(n,True))
    copy_data(volume(site['volume']),volume(n))
    need(not refs(site['volume']) and not refs(n,True))
    tls=site['tls_mount']
    args=['create','--pull=never','--name',n,'--label','sv.h2='+plan['nonce'],'--restart=no','--add-host',host+':127.0.0.1',
          '--mount','type=volume,source='+n+',target=/opt/keycloak/data,volume-nocopy',
          '--mount','type=bind,source='+plan['tls']+',target='+tls+',readonly',
          '--mount','type=bind,source='+str(W/'public.jks')+',target=/run/public.jks,readonly',
          '-e','KC_DB=dev-file','-e','KC_HEALTH_ENABLED=true']
    for ip,port in site['endpoints']:args+=['-p',f'{ip}:{port}:8443']
    cid=d(*args,NEW,'start','--cache=local','--hostname=https://'+host,'--hostname-strict=true','--http-enabled=false','--https-port=8443',
        '--https-certificate-file='+tls+'/'+site['cert_file'],'--https-certificate-key-file='+tls+'/'+site['key_file'])
    need(known(role)==cid and not refs(site['volume']))
    d('start',cid)
    wait(cid)
    save(role,dict(id=cid,started=generation(cid)))
    print('H2_'+role.upper(),cid,'26.8.4')
def active(role):
    cid=known(role)
    need(cid and read(role)==dict(id=cid,started=generation(cid)) and health(cid)==plan['health'])
    d('exec',cid,'sh','-ec','test ! -e /opt/keycloak/.keycloak/kcadm.config && test ! -L /opt/keycloak/.keycloak/kcadm.config')
    return cid
def package():
    cid=active('live')
    unchanged()
    need(info(cid,'HostConfig.RestartPolicy.Name')=='unless-stopped')
    newsite=dict(site,container=name('live'),id=cid,volume=name('live'),old=site['container'])
    new=dict(files)
    new['site.json']=json.dumps(newsite,sort_keys=True).encode()+b'\n'
    pattern=b'require(set(refs)=={OLD,SITE["container"]})'
    need(new['backup.py'].count(pattern)==1)
    new['backup.py']=new['backup.py'].replace(pattern,('require(set(refs)=={SITE["container"]} and inspect(ID,"{{.Image}}")=="'+plan['new']+'" and inspect(OLD,"{{.Id}}")=="'+src+'")').encode())
    manifest=''.join(sha(v)+'  '+k+'\n' for k,v in sorted(new.items())).encode()
    if not R8.exists():
        import tempfile
        tmp=Path(tempfile.mkdtemp(prefix='.r8-',dir=BASE))
        for k,v in new.items():write(tmp/k,v)
        flushdir(tmp)
        need(not R8.exists())
        publish(tmp,R8)
    safe(R8,True)
    need({f.name for f in R8.iterdir()}==set(new) and all(safe(R8/k)==v for k,v in new.items()))
    if not (BASE/'r8.sha256').exists():write(BASE/'r8.sha256',manifest)
    need(checkkit(R8,BASE/'r8.sha256',sha(manifest))==new)
    print('H2_NEW_BACKUP_REVIEW',sha(manifest),cid)
def main(action):
    global lock,src,site,job,host,ca,plan,files
    need(os.getuid()==0 and os.environ.get('TMUX'))
    os.umask(0o077)
    safe(BASE,True)
    import ctypes
    need(hasattr(ctypes.CDLL(None),'renameat2'))
    files=checkkit(R7,BASE/'r7.sha256',os.environ['H2_R7_SHA'])
    site=json.loads(files['site.json'])
    src=site['id']
    job=Path(os.environ['H2_JOB'])
    safe(job,True)
    host=urlsplit(site['issuer']).hostname
    ca=Path(os.environ['S0_CA'])
    need(host==os.environ['S0_LOGIN_HOST'] and re.fullmatch('[a-z0-9.-]+',host) and site['issuer'].startswith('https://'+host+'/realms/'))
    if action=='prepare':W.mkdir(mode=0o700,exist_ok=True)
    safe(W,True)
    lock=os.open(W,os.O_DIRECTORY)
    backup_lock=os.open(site['lock'],os.O_RDWR|os.O_NOFOLLOW|os.O_CREAT,0o600)
    for fd in (lock,backup_lock):fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
    if action=='prepare':return prepare()
    need(sha(safe(W/'plan'))==os.environ['H2_PLAN'])
    plan=read('plan')
    need(plan['old']==src and original()==plan['tls'] and plan['ca']==sha(safe(ca)) and plan['job']==str(job))
    if action=='rollback':
        if info(src,'State.Running')=='true':
            print('H2_SOURCE_ALREADY_RUNNING_REVIEW')
            sys.exit(3)
        stopped(src)
        need(generation(src)==plan['started'])
        if not (W/'frozen').exists():
            need(not known('trial') and not known('live'))
            save('frozen',source_stamp())
        unchanged()
        for role in ('live','trial'):known(role)
        for role in ('live','trial'):halt(role)
        unchanged()
        d('start',src)
        wait(src)
        print('H2_ORIGINAL_RESTORED')
        return
    need(plan['trust']==sha(safe(W/'public.jks')) and plan['new']==d('image','inspect','-f','{{.Id}}',NEW))
    need(plan['started']==generation(src) and plan['cipher']==os.environ['H2_CIPHER'])
    verifybackup()
    if action=='trial':
        need(health(src)==plan['health'] and not known('trial') and not known('live'))
        d('stop','-t','60',src)
        save('frozen',source_stamp())
        launch('trial')
    elif action=='live':
        need(active('trial')==os.environ['H2_LOGIN_VERIFIED'])
        unchanged()
        halt('trial')
        launch('live')
    elif action=='confirm':
        cid=active('live')
        need(cid==os.environ['H2_LOGIN_VERIFIED'])
        d('update','--restart=unless-stopped',cid)
        need(active('live')==cid)
        print('LOGIN_CONTAINER',cid,'KEYCLOAK_26.8.4')
    elif action=='package':package()
    else:need(False)
if __name__=='__main__':
    try:main(sys.argv[1])
    except Exception as exc:
        import traceback
        print('H2_STOP',type(exc).__name__,[t.lineno for t in traceback.extract_tb(exc.__traceback__) if t.filename==__file__],exc.args[0] if type(exc) in (RuntimeError,ValueError) and exc.args and type(exc.args[0])==int else '-')
        sys.exit(2)
