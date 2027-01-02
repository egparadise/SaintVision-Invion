"""Hosted partial trial only. Never transport a key or a database outside this job."""
from pathlib import Path
import json,re,subprocess as sp,time,os,hashlib
from db_stages import cmd,docker,pin
from s5_s8 import BASE,PY,HEX,one,check_limits
from s9_s13 import H,SLOTS
import s1_s4,job_channels

HERE=Path(__file__).parent
OBS=Path('/root/node-observed')
STATE=Path('/etc/saintvision/founding-server')
IMAGES=json.loads((HERE/'images.json').read_bytes())

def load_images(c,pc):
    job_channels.hosted()
    assert IMAGES['sha']==BASE
    ids={}
    for label in ('node','workload'):
        info=IMAGES['reviewed-'+label+'-linux-amd64']
        archive=Path('/root/approved-images')/label/(label+'-image.tar')
        assert pin(archive)==info['archive'] and info['revision']==BASE and info['platform']=='linux/amd64'
        if pc=='pc3':
            docker('load','--quiet','-i',archive)
            ident=docker('image','inspect','-f','{{.Id}}',info['tag'])
        else:
            m=c['machines']
            with archive.open('rb') as f:
                sp.run(['docker','exec','-i',m.ids[pc],'docker','load','-q'],stdin=f,capture_output=True,timeout=200,check=True)
            ident=m.on(pc,'docker','image','inspect','-f','{{.Id}}',info['tag'])
        assert ident in (info['imageId'],info['manifest']) and re.fullmatch('sha256:'+HEX,ident)
        ids[label]=ident
    c.setdefault('actual_images',{})[pc]=ids
    c['db_log']('CHECK_OFFICIAL_ARCHIVES',pc)

def before_s3(c,project):
    load_images(c,'pc3')
    s1_s4.paste(c,'pc3','148a',dict(IMAGE=c['actual_images']['pc3']['node'],OUT=OBS),'NODE_ARGV_READY')
    assert pin(OBS/'inv-node')==IMAGES['reviewed-node-linux-amd64']['executable']
    assert json.loads((OBS/'argv.json').read_bytes())[0]=='--serve'
    image=docker('image','inspect','-f','{{.Id}}',project+'-control-plane')
    with (OBS/'control').open('xb') as f:
        sp.run(['docker','run','--rm','--pull=never','--read-only','--network','none','--entrypoint','/usr/local/bin/python3',image,'-IBc',
                'import sys,shutil;shutil.copyfileobj(open("/proc/self/exe","rb"),sys.stdout.buffer)'],stdout=f,stderr=sp.PIPE,check=True,timeout=60)
    assert pin(OBS/'control')==docker('run','--rm','--network','none','--entrypoint','/usr/local/bin/python3',image,'-IBc',
        "import hashlib;print(hashlib.file_digest(open('/proc/self/exe','rb'),'sha256').hexdigest())")
    # Synthetic S3 roles use reserved addresses until they move into their own network namespaces.
    for n in (1,2,4,5):cmd('ip','addr','add',f'198.51.100.{10+n}/32','dev','lo')
    c['db_log']('CHECK_OBSERVED_NODE')

def after_s3(c):
    for n in (1,2,4,5):cmd('ip','addr','del',f'198.51.100.{10+n}/32','dev','lo')
    docker('network','create','--subnet','198.51.100.0/24','trial-fleet')
    assert c['state']==STATE
    s1_s4.install_db(c,'state')
    s1_s4.paste(c,'pc3','180',dict(STEP='read',STATE=c['state'],TENANT=c['tenant'],EPOCH=c['epoch'],OWNER='none',
          BEFORE='none',SERVICE='none',SERVICE_FILE='none',PASS_FILE='none'),'ADMIN_DSN 계정=postgres DB=saintvision sha256='+c['admin_pin'],t1=True)
    c['db_log']('CHECK_256_STATE_AND_180')

def connect(c,pc):
    m=c['machines']
    n=int(pc[-1])
    assert n in (1,2,4,5)
    address=f'198.51.100.{10+n}'
    docker('network','connect','--ip',address,'trial-fleet',m.ids[pc])
    assert m.on(pc,'sha256sum','/root/local-node/public/node'+str(n)+'.json').split()[0]==pin(c['public']/('node'+str(n)+'.json'))
    load_images(c,pc)

def prepare(c,later):
    job_channels.hosted()
    assert c['install_step']=='close' and not Path('/run/sv-install-db').exists()
    nodes={}
    for i,slot in enumerate(SLOTS,1):
        pc='pc'+str(i)
        images=c['actual_images'][pc]
        own=c['private']/'s3'/slot if i==3 else Path('/root/local-node')
        args=dict(IMAGE=images['node'],WORK_IMAGE=images['workload'],WORK_EXECUTABLE='/usr/local/bin/python3',
                  PROFILE=c['config_inputs']['PROFILE'],TAR=H/'bundles'/(slot+'.tar'),LIMITS=H/'limits'/(slot+'.json'),
                  KEY=own/'node-key.pem')
        if i<5:args.update(ARGV=own/'public'/(slot+'.argv.json'),TOOLS=later.f['repos'][pc]/'tools',PY=PY)
        nodes[slot]=args
    def ready():
        assert later.stopped() and pin(later.path)==later.sha==c['founding_pin']
        assert pin(later.l['backup']/'manifest.json')==c['begin_backup_pin']
        assert pin(c['dsn_file'])==c['founding_dsn_pin']
        assert set(c['actual_images'])=={'pc'+str(i) for i in range(1,6)}
        check_limits(H/'limits',c['limits'])
        return True
    later.l.update(node=nodes,ready=ready)
    c['db_log']('CHECK_S12_INPUT')
