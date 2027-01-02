"""Hosted lab only. The archive consent and PC4 transfer are simulated."""
import os,re,json,shlex,time,shutil,sys,subprocess as sp,hashlib
from pathlib import Path
from db_stages import safe,cmd,write,block,docker,pin,one

home=Path('/var/lib/saintvision-old-runs')
def listener():
    entries=cmd('ss','-H','-lntp').splitlines()
    outside=sorted((r.split()[3],sorted(set(re.findall(r'"([^"]+)"',r)))) for r in entries if not r.split()[3].startswith(('127.','[::1]:')))
    return hashlib.sha256(json.dumps(outside,sort_keys=True).encode()).hexdigest()

def initialize(c,log):
    safe(c)
    base=c['private']
    kit=c['kit']
    c['db_blocks']['158']=(kit/'NB-158.bash').read_text()
    with c['connect']['old']() as db:
        identity=dict(runs=db.execute("select tenant_id::text,project_id,run_id,state,version,attempt,(extract(epoch from created_at)*1000000)::bigint,(extract(epoch from updated_at)*1000000)::bigint from inv.runs order by tenant_id,run_id").fetchall(),approvals=db.execute("select tenant_id::text,run_id,approval_id,requester_id,action_digest,bound_run_version,status,(extract(epoch from created_at)*1000000)::bigint,(extract(epoch from expires_at)*1000000)::bigint from inv.approval_requests order by tenant_id,approval_id").fetchall())
    home.mkdir(mode=0o700)
    write(home/'decision-0001.json',json.dumps(dict(answer='CANCEL_OK',identity=hashlib.sha256(json.dumps(identity,sort_keys=True,separators=(',',':')).encode()).hexdigest())))
    def old(step,when,marker):
        return block(c,'158',dict(STEP=step,WHEN=when,PG='fixture-old-db',DB='sample'),marker)
    saved=old('save','none','OLD_RUNS_SAVED')
    c['old_runs_pin']=pin(home/'archive-0001.jsonl')
    assert c['old_runs_pin'] in saved
    c['check_old_runs']=lambda ctx:c['old_runs_pin'] in old('check','old','OLD_RUNS_SAME old')
    log('ARCHIVED_SYNTHETIC_CONSENT')
    slot=Path('/etc/saintvision/sv-approval/slot')
    slot.parent.mkdir(parents=True,exist_ok=True)
    write(slot,'node3\n')
    cmd('install','-m755',kit/'sv-screen','/usr/local/sbin/sv-screen')
    cmd('ssh-keygen','-q','-N','','-t','ed25519','-f',base/'fixture')
    c['screen_key_pin']=cmd('ssh-keygen','-lf',base/'fixture.pub').split()[1]
    cmd('/usr/local/sbin/sv-screen','add','192.0.2.5',base/'fixture.pub')
    assert cmd('/usr/local/sbin/sv-screen','check')=='SCREEN CLOSED'
    def inventory():
        return sorted((r.split()[3],sorted(set(re.findall(r'"([^"]+)"',r)))) for r in cmd('ss','-H','-lntp').splitlines() if not r.split()[3].startswith(('127.','[::1]:')))
    prior=inventory()
    cmd('systemctl','start','ssh.service')
    cmd('systemctl','is-active','--quiet','ssh.service')
    current=inventory()
    assert [r[0] for r in prior]==[r[0] for r in current]
    assert [r for r in prior if not r[0].endswith(':22')]==[r for r in current if not r[0].endswith(':22')]
    assert any(a.endswith(':22') and 'sshd' in names for a,names in current)
    log('CHECK_SSH_SERVICE_ACTIVE',prior!=current)
    c['listen_pin']=listener()
    assert c['listen_pin']==hashlib.sha256(json.dumps(current,sort_keys=True).encode()).hexdigest()
    log('SCREEN_CLOSED')

def reopen(c,log):
    safe(c)
    base=c['private'];kit=c['kit']
    docker('stop',c['api_container'])
    docker('restart','saintvision-minio')
    try:cmd(sys.executable,'tools/recover_pc3_data.py','--approve','up')
    except sp.CalledProcessError:log('OLD_RECEIPT_REFUSED')
    else:raise AssertionError('stale receipt')
    store=Path('/root/sv-backup-db');store.mkdir(mode=0o700)
    write(store/'service.conf',c['service_file'].read_text().replace('[move]','[sv_backup]'))
    write(store/'pass',c['pass_file'].read_text())
    for src,dst in [('site_receipt.py','release_receipt.py'),('NB-T0.bash','NB-T0.bash'),('NB-158.bash','NB-158.bash')]:
        cmd('install','-m600',kit/src,base/dst)
    cmd('age-keygen','-o',base/'identity')
    card=c['candidate_card']
    vals=dict(API_CARD=card,API_CARD_SHA=pin(card),API_ENV_SHA=pin(c['env_file']),API_CONTAINER=c['api_container'])
    def run(action,folder,expected,**extra):
        fields=dict(STAGE='S4-api',STEP=action,D=folder,SET='none',REMOTE='none',SERVICE='sv_backup',ENV_FILE=c['env_file'],NB193=base/'release_receipt.py',RECIPIENT=cmd('age-keygen','-y',base/'identity'))
        fields.update(extra)
        raw=(kit/'NB-193.bash').read_text()
        for key,val in dict(vals,RECEIPT_SHA=pin(folder/'receipt.json') if action=='verify' else '').items():
            raw=raw.replace(key+"=''",key+'='+shlex.quote(str(val)))
        c['db_blocks']['193']=raw
        return block(c,'193',fields,expected)
    out=run('copy','none','D /')
    folder=Path(re.search(r'(?m)^D (/.+)$',out)[1])
    run('finish',folder,'RELEASE_RECEIPT_OK',SET=pin(folder/'set.json'),REMOTE=pin(folder/'release.tar.age'))
    run('verify',folder,'S4_API_RECEIPT_ACCEPTED')
    args=[sys.executable,'-IB',kit/'resume_api.py',card,pin(card),pin(c['env_file']),pin(home/'api-start.json'),base/'release_receipt.py',folder,pin(folder/'receipt.json'),base/'second.card']
    assert 'S4_API_RESUMED' in cmd(*args)
    assert docker('inspect','-f','{{.Id}}','saintvision-control-plane')==c['api_container']
    log('REAL_API_RECOVERED')
