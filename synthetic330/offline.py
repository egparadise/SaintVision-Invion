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
        need(len(raw)==3 and raw[:2]==['PLAIN_OK','BOOTSTRAP_OK'])
        data=json.loads(raw[2])
        need(set(data)==set(expected)=={'master','site'})
        for label,row in data.items():
            need({k:row[k] for k in ('Users','Clients','Flows')}==expected[label] and 0<=row['Latest']<=cut)
        return data
    finally:
        ids=docker('ps','-aq','--no-trunc','--filter','label=sv.offline='+tag).splitlines()
        if ids:
            need(len(ids)==1 and (cid is None or ids==[cid]))
            docker('rm','-f','-v',ids[0])
        empty()
