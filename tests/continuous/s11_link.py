"""Disposable GitHub S11 continuation. Never generate a replacement ledger or approval."""
from pathlib import Path
import hashlib,json,re,shlex,subprocess as sp,time
from datetime import datetime,timezone,timedelta
from continuity import require
from db_stages import pin,docker
from s5_s8 import one,cmd,HEX,PY,check_limits
from s9_s13 import H,SLOTS,install
from job_channels import hosted

HERE=Path(__file__).parent
ROOT=Path('/root/approved-images')
PROBE='1781b51dbe73c7b412c4586a3bc8997a62498366ad6bf6fce6fe1e11fe389f01'
PC=tuple('pc'+slot[-1] for slot in SLOTS)
HOME=Path('/etc/saintvision/founding-node')

def load(m,pc,path,info):
    require(pin(path)==info['archive'] and info['revision']==BASE,'archive pin')
    if pc=='pc3':
        docker('load','--quiet','-i',path)
        image=docker('image','inspect','-f','{{.Id}}',info['tag'])
    else:
        with path.open('rb') as stream:
            sp.run(['docker','exec','-i',m.ids[pc],'docker','load','-q'],stdin=stream,capture_output=True,check=True,timeout=300)
        image=m.on(pc,'docker','image','inspect','-f','{{.Id}}',info['tag'])
    require(image in (info['imageId'],info['manifest']) and re.fullmatch('sha256:'+HEX,image),'wrong local image')
    return image

def prepare5(c,m):
    hosted()
    require('s11_seed' not in c and set(c['received_nodes'])==set(PC),'NB-255 first')
    c['phase']('S0-node5-record')
    manager=load(m,'pc5',ROOT/'pc5-manager.tar',MANAGER)
    src=HERE/'node_record_trial.py'
    probe=Path('/root/field/node_record_trial.py')
    require(pin(src)==PROBE,'probe')
    m.sh('pc5','test ! -e '+str(probe))
    m.give('pc5',src,probe)
    require(m.on('pc5','sha256sum',probe).split()[0]==PROBE,'pc5 probe')
    image=c['received_nodes']['pc5']
    out=m.on('pc5',str(PY),'-IB',str(probe),'--slot','node5','--node',image,'--manager',manager,'--check','prepare')
    record=one('^RECORD_PREPARED node5 ('+HEX+')$',out)
    c['s11_seed']=(manager,probe,image,record)
    c['machines']=m
    c['surrogates'].append('NB-215b Linux PC5 and approved manager image, no Windows volume evidence')

def copy_checked(c,src,expected):
    hosted()
    f=c['middle']
    require(src==c['later']['auth_out']/'public/auth-config.js' and pin(src)==expected,'S13 auth source')
    screen=c['approval_screen'].__self__
    require(screen.c is c and pin(f['auth_out']/'public/auth-config.js')==expected,'S6/S13 auth differs')
    screen.call('pc5','cd /root/continuous-screen && sha256sum -c --status trial.sums')
    require(screen.call('pc5','sha256sum </root/continuous-screen/trial.sums').split()==[screen.sums,'-'],'S6 sums changed')
    require(screen.call('pc5','sha256sum </root/continuous-screen/auth-config.js').split()==[expected,'-'],'screen changed')
    return True

def bound(c,x,out,reg):
    require(x.c is c and x.l is c['later'] and x.f is c['middle'],'context replaced')
    require(out==H/'plan-full' and pin(out/'plan.json')==reg['sha256']==x.doc['planDigest'],'plan replaced')
    require((c['tenant'],c['epoch'],c['founding_operation'])==(x.doc['tenant'],x.doc['epoch'],x.op),'lineage')
    require(pin(x.path)==x.sha==c['founding_pin'] and x.path==c['founding_file'],'S11 approval')
    require(pin(x.l['backup']/'manifest.json')==c['begin_backup_pin'] and re.fullmatch(HEX,c['stopped_ids']),'S11 backup')
    require(c['install_step']=='close' and not Path('/run/sv-install-db').exists() and pin(c['dsn_file'])==c['founding_dsn_pin'],'DB identity')
    require(c['relay_tables_ready'] is True and c['workspace_gate'] is c['s11_gate'],'gate replaced')
    check_limits(H/'limits',c['limits'])
    return True

def prepare8(c,x):
    hosted()
    from s9_s13 import Later
    require(isinstance(x,Later) and x.c is c and c['relay_tables_ready'] is True,'S8 context')
    c['s11_gate']=c['workspace_gate']
    c['phase']('S8-layout-input')
    m=c['machines']
    im=json.loads((HERE/'server-images.json').read_bytes())
    require(pin(HERE/'server-images.json')==INDEX and im['sha']==BASE==c['product'],'index')
    images={}
    for pc in PC:
        node=c['received_nodes'][pc]
        row=im['reviewed-node-linux-amd64']
        require(node in (row['imageId'],row['manifest']),'node image')
        workload=load(m,pc,ROOT/'workload/workload-image.tar',im['reviewed-workload-linux-amd64'])
        images[pc]=dict(node=node,workload=workload)
    c['actual_images']=images
    manager,probe,image,record=c['s11_seed']
    require(image==images['pc5']['node'] and set(c['s0_result']['records'])==set(SLOTS[:-1]),'S0 records')
    checks={**c['s0_result']['records'],'node5':record}
    probes={'pc5':probe}
    for pc in PC[:-1]:
        item=c['s0_inputs']['record'][pc]
        require(item['image']==images[pc]['node'],'S0 local image')
        probes[pc]=Path(item['probe'])
        x.checkfile(pc,probes[pc],PROBE)
    operator=x.five/'writer-operator/operator.pub'
    pem,spki=c['operator_pins']
    x.checkfile('pc5',operator,pem)
    require(pin(c['trust']/'operator.pub')==pem and x.f['sites']==x.five/'hosts.json','S3 tables')
    entry=Path('/opt/saintvision/repo/fieldtrial/s12.py')
    src=HERE/'fieldtrial/s12.py'
    require(pin(src)=='f9605991db1ce5bd6f73d5794fe2d11612fdef64467911cc1ec61a1a632c627b','s12 tool')
    m.sh('pc5','test ! -e '+str(entry))
    m.give('pc5',src,entry)
    x.checkfile('pc5',entry,pin(src))
    backup=c['s0_result']['backup_folder']
    require(backup['folder']==c['s0_inputs']['backup_folder'],'S0 backup')
    identity=Path('/root/s12-custody/identity')
    recipient=x.call('pc4','set -euC\numask 077\nmkdir -m700 /root/s12-custody\nage-keygen -o /root/s12-custody/identity 2>/dev/null\nage-keygen -y /root/s12-custody/identity').strip()
    require(re.fullmatch('age1[a-z0-9]{58}',recipient),'S12 PC4 recipient')
    work=x.five/'backup-work'
    x.call('pc5',cmd('mkdir','-m700',work))
    receipt=c['private']/'receipt-tools/release_receipt.py'
    require(pin(receipt)==c['manifest']['fieldTools']['release_receipt.py'],'NB-193')
    x.l.update(record=checks,probe=probes,manager=manager,operator_public=operator,operator_pin=spki,
        hosts=x.f['sites'],s12=entry,store=Path(backup['folder']),record_folder=backup['check'],identity=identity,
        recipient=recipient,work5=work,nb193=receipt)
    c['surrogates'].append('Disposable PC4 root custody identity, separate from the WAL reader')

def run(c,x,out,registered):
    hosted()
    import boot_trial,server_trial
    from cryptography import x509
    c['phase']('S12-input')
    l=x.l
    def ready():
        require(x.stopped() and time.time()<min(x.until,x.stop_limit),'stop window')
        return bound(c,x,out,registered)
    ready()
    require(c['machines'] is not None and 'boot_seconds' not in c,'S12 fresh')
    args={}
    for slot,pc in zip(SLOTS,PC):
        im=c['actual_images'][pc]
        item=dict(IMAGE=im['node'],WORK_IMAGE=im['workload'],WORK_EXECUTABLE='/usr/local/bin/python3',
                  PROFILE=c['config_inputs']['PROFILE'],KEY=HOME/'node-key.pem',TAR=H/'bundles'/(slot+'.tar'),
                  LIMITS=H/'limits'/(slot+'.json'))
        if pc!='pc5':
            item.update(ARGV=HOME/'public'/(slot+'.argv.json'),TOOLS=x.f['repos'][pc]/'tools',PY=PY)
        args[slot]=item
    now=datetime.now(timezone.utc).replace(microsecond=0)
    chain=c['public']/'chain.pem'
    require(pin(chain)==c['chain_sha']==x.doc['caDigest'],'S3 CA')
    issuer,root=x509.load_pem_x509_certificates(chain.read_bytes())
    issuer.verify_directly_issued_by(root)
    fmt='%Y-%m-%dT%H:%M:%SZ'
    dates=[t.strftime(fmt) for t in (now+timedelta(days=365),issuer.not_valid_after_utc,now+timedelta(days=30))]
    l.update(node=args,ready=ready,grant_dates=dates)
    c['surrogates'].append('Synthetic owner 30-day replacement date, Linux PC5 bridge and PowerShell Core')
    c['phase']('S12-nodes')
    x.nodes()
    c['phase']('S12-custody')
    require(x.call('pc4',cmd('/usr/bin/age-keygen','-y',l['identity'])).strip()==l['recipient'],'custodian changed')
    renewal=x.doc['renewal']
    end=min(datetime.fromisoformat(v.replace('Z','+00:00')) for v in [renewal['controlExpiry'],*renewal['nodeExpiries'].values()])
    require(end>datetime.now(timezone.utc) and end.tzinfo==timezone.utc,'expiry')
    l['end']=end.strftime(fmt)
    x.custody()
    require(re.fullmatch(HEX,c['founding_backup_pin']) and pin(c['receipt'])==c['receipt_pin'],'missing receipt')
    for pc in PC[:-1]:
        x.checkfile(pc,'/etc/saintvision/sv-approval/ca.pem',c['chain_sha'])
        x.checkfile(pc,'/etc/sudoers.d/sv-relay','4785087fcb5822f14c819b936764a57774a03ca9057d9c8c72b8e6ce43617059')
    c['phase']('S13-servers')
    x.f.update(issuer=c['issuer'],login_ca=c['login_ca'])
    require('s13_boot_register' not in c,'unexpected screen boot')
    c.update(s13_screen_copy=copy_checked)
    server_trial.start(c,x)
    c['phase']('S13-boot')
    require(callable(c.get('k1_check')),'K1 provider missing')
    boot_trial.prepare(c,x)
    require(set(c['boot_seconds'])==set(SLOTS[:-1]) and all(0<=v<300 for v in c['boot_seconds'].values()),'boot times')
    bound(c,x,out,registered)
    c['workspace_gate'].after_kill()
    return c

BASE='825de23c349467ee959921bf426ded0194bdb7a8'
INDEX='9cf1c70a8f40c09b34b94ea35d2f24588b74e5ca9fbfaccc1c72420c3cc82d70'
MANAGER={'tag': 'sv-pc5-manager:825de23c', 'archive': '113948879394997f061da56be45e63748c0d4ddc52eb63213bc834f5f87b8dd6', 'imageId': 'sha256:ddc634dda84b19d7f945b16643894a08925f548b627a71bda9c5e45d083fca54', 'manifest': 'sha256:31d0bd7b872b72db26a8da14a1e02dffd0f1ac8dff2faf6fbbafa50941c925a3', 'revision': '825de23c349467ee959921bf426ded0194bdb7a8'}
