"""PC5 offline clone. The Windows entry point handles physical media and approval."""
import os,subprocess as sp,sys,hashlib,json,re,time,uuid,datetime as dt
from pathlib import Path
IMAGES={'26.4.7':'4ee8200b0fd00de0e3743b48220f4feadbdb52deb29730ed804f9364bc2be23f','26.8.4':'d6fa62cdbf02f731d58ecc23d26dc90d3696a7bd839d6452189ad19b454bb165'}
NAME='sv-isolated-r7-check'
def need(ok):
    if not ok: raise ValueError
def sha(p):
    with p.open('rb') as f: return hashlib.file_digest(f,'sha256').hexdigest()
def call(*args,limit=60):
    return sp.run(args,stdin=sp.DEVNULL,capture_output=True,timeout=limit,check=True).stdout.decode().strip()
def docker(*a,limit=60):
    return call(*DOCKER,*a,limit=limit)
def empty():
    need(not docker('ps','-aq','--filter','name=^/'+NAME+'$'))
def image(version):
    return 'quay.io/keycloak/keycloak@sha256:'+IMAGES[version]
def clone(version,approved,tool,cmd,pin,realm,cut,expected):
    ref=image(version)
    empty()
    need(docker('image','inspect','-f','{{.Id}}',ref)==approved)
    tag=uuid.uuid4().hex
    opts=['--name',NAME,'--label','sv.offline='+tag,'--pull=never','--read-only','--network=none','--cap-drop=ALL','--security-opt=no-new-privileges','--log-driver=none','--ulimit','core=0:0','--memory=5g','--memory-swap=5g','--user=1000:0','--tmpfs','/work:rw,nosuid,nodev,exec,size=3g,uid=1000,mode=700','--tmpfs','/tmp:rw,nosuid,nodev,size=256m,mode=1777','--mount','type=bind,source='+str(tool)+',target=/verify,readonly','--entrypoint','/verify']
    cid=None
    try:
        cid=docker('create',*opts,ref,'hold')
        need(re.fullmatch('[a-f0-9]{64}',cid))
        info=json.loads(docker('inspect','--type','container',cid))[0]
        hc=info['HostConfig']
        need(info['Image']==approved and info['Config']['Labels']['sv.offline']==tag and not hc['Privileged'] and hc['NetworkMode']=='none' and not hc['PortBindings'] and not hc['PublishAllPorts'] and hc['ReadonlyRootfs'] and hc['CapDrop']==['ALL'] and not hc['CapAdd'] and hc['LogConfig']['Type']=='none' and 'no-new-privileges' in hc['SecurityOpt'] and hc['Memory']==hc['MemorySwap']==5*1024**3 and set(hc['Tmpfs'])=={'/tmp','/work'})
        need([(m['Type'],m['Destination'],m['RW']) for m in info['Mounts'] if m['Type']!='tmpfs']==[('bind','/verify',False)])
        docker('start',cid)
        need(docker('exec',cid,'/verify','digest')==sha(tool))
        with sp.Popen(cmd,stdin=sp.DEVNULL,stdout=sp.PIPE,stderr=sp.DEVNULL) as g:
            try:
                with sp.Popen([*DOCKER,'exec','-i',cid,'/verify','load',pin],stdin=g.stdout,stdout=sp.DEVNULL,stderr=sp.DEVNULL) as p:
                    g.stdout.close()
                    try: need(p.wait(timeout=240)==0)
                    finally:
                        if p.poll() is None:p.kill()
                need(g.wait(timeout=20)==0)
            finally:
                if g.poll() is None:g.kill()
        raw=docker('exec',cid,'/verify','verify',pin,realm,str(cut),limit=420).splitlines()
        need(len(raw)==4 and raw[0]=='PLAIN_OK' and re.fullmatch('EXPORT_OK [a-f0-9]{64}',raw[1]) and raw[2]=='BOOTSTRAP_OK')
        data=json.loads(raw[3])
        if expected is None: expected={k:{key:row[key] for key in ('Users','Clients','Flows')} for k,row in data.items()}
        need(set(data)==set(expected)=={'master','site'})
        for label,row in data.items():
            need({k:row[k] for k in ('Users','Clients','Flows')}==expected[label] and 0<=row['Latest']<=cut)
        return data,raw[1].split()[1]
    finally:
        ids=docker('ps','-aq','--no-trunc','--filter','label=sv.offline='+tag).splitlines()
        if ids:
            need(len(ids)==1 and (cid is None or ids==[cid]))
            docker('rm','-f','-v',ids[0])
        empty()

def windows(mode,folder,keys,approval):
    global DOCKER
    need(os.name=='nt' and mode in ('backup','restore'))
    root=Path(folder)
    f=root/'approval.json'
    need(sha(f)==approval)
    a=json.loads(f.read_text('utf-8-sig'))
    version=a['version']
    need(version in IMAGES and a['job']==root.name and a['key_medium']=='C' and a['cipher_medium']=='D' and a['operator'].strip())
    def window():
        need(dt.datetime.fromisoformat(a['restore_from'])<=dt.datetime.now(dt.timezone.utc)<dt.datetime.fromisoformat(a['restore_until']))
    window()
    path=root/'data.tar.gpg'
    pin=a['plain']
    need(sha(path)==a['cipher'] and re.fullmatch('[a-f0-9]{64}',pin))
    need((root/'cipher.sha256').read_bytes()==(a['cipher']+'  data.tar.gpg\n').encode())
    need((root/'plain.sha256').read_bytes()==(pin+'  -\n').encode())
    stopped=(root/'stopped.utc').read_text().strip()
    need(stopped==a['stopped'] and stopped.endswith('Z'))
    cut=int(dt.datetime.fromisoformat(stopped.replace('Z','+00:00')).timestamp()*1000)
    need(0<cut<time.time()*1000)
    ghome=Path(keys)/'gpg-r7'
    need(ghome.is_dir())
    bin=Path(r'C:\Program Files\Git\usr\bin')
    gpg=[str(bin/'gpg.exe'),'--homedir',str(ghome),'--no-options','--no-tty','--pinentry-mode','ask']
    conf=[str(bin/'gpgconf.exe'),'--homedir',str(ghome)]
    config=(ghome/'gpg-agent.conf').read_text().splitlines()
    need(config==['pinentry-program /usr/bin/pinentry-w32.exe','enforce-passphrase-constraints','min-passphrase-len 16','no-allow-loopback-pinentry','no-allow-external-cache'])
    fpr=a['recipient_subkey_fpr']
    need(re.fullmatch('[0-9A-F]{40}',fpr))
    tool=Path(__file__).with_name('clone')
    if mode=='restore':
        need(sha(tool)==a['clone_sha256'] and re.fullmatch('[a-zA-Z0-9_.-]+',a['realm']))
        need(re.fullmatch('sha256:[a-f0-9]{64}',a['image_id']))
        DOCKER=[r'C:\Program Files\Docker\Docker\resources\bin\docker.exe','--host','npipe:////./pipe/dockerDesktopLinuxEngine']
        need(docker('info','--format','{{.OSType}}|{{.OperatingSystem}}').startswith('linux|Docker Desktop'))
        empty()
    call(*conf,'--kill','gpg-agent')
    try:
        listing=call(*gpg,'--with-colons','--with-subkey-fingerprint','--list-secret-keys',fpr).splitlines()
        need([r.split(':')[9] for r in listing if r.startswith('fpr:')]==[a['primary_fpr'],fpr])
        parts=list((ghome/'private-keys-v1.d').glob('*.key'))
        need(len(parts)==2 and all(any(line.startswith(b'Key: (protected-private-key') for line in q.read_bytes().splitlines()) for q in parts))
        cmd=[*gpg,'--output','-','--decrypt',str(path)]
        # Use an OS pipe and a native digest process. Never route binary plaintext through PowerShell.
        with sp.Popen([*gpg,'--status-fd','2','--output','-','--decrypt',str(path)],stdin=sp.DEVNULL,stdout=sp.PIPE,stderr=sp.PIPE) as g:
            try:
                with sp.Popen([str(bin/'sha256sum.exe')],stdin=g.stdout,stdout=sp.PIPE,stderr=sp.DEVNULL) as h:
                    g.stdout.close()
                    try:
                        need(g.wait(timeout=240)==0 and h.wait(timeout=10)==0)
                        need(h.stdout.read().split()[0].decode()==pin)
                        status=g.stderr.read().splitlines()
                        need(b'[GNUPG:] DECRYPTION_OKAY' in status and b'[GNUPG:] GOODMDC' in status)
                        need(any(r.startswith(('[GNUPG:] DECRYPTION_KEY '+fpr+' '+a['primary_fpr']+' ').encode()) for r in status))
                    finally:
                        if h.poll() is None:h.kill()
            finally:
                if g.poll() is None:g.kill()
        window()
        need(sha(path)==a['cipher'])
        if mode=='restore':
            data,dbpin=clone(version,a['image_id'],tool,cmd,pin,a['realm'],cut,None)
    finally:
        call(*conf,'--kill','gpg-agent')
        sockets=call(*conf,'--list-dirs','agent-socket')
        need(bool(sockets) and not Path(sockets).exists())
    window()
    if mode=='restore':
        print('RESTORED_DB_SHA256',dbpin)
        print(json.dumps(data,sort_keys=True))
        print('ISOLATED_OK',pin)
    else:print('BACKUP_HASH_OK',pin)
if __name__=='__main__':
    try: windows(*sys.argv[1:])
    except BaseException:sys.exit('STOP OFFLINE')
