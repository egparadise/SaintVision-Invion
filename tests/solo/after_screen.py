"""Single-use synthetic prelude. Keep all outputs except constant markers private."""
import os,sys,json,re,shlex,subprocess as sp,shutil,time,hashlib,secrets,runpy,tarfile
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
import job_channels,snapshot_gate,relay_prepare as relay,s1_s4,prepare_fixture as fx
import s5_s8 as mid,s9_s13 as late,continuous_job as job
from db_stages import cmd,docker,pin,write
from term_db import Terminal

HERE=Path(__file__).parent
ROOT=Path('/opt/saintvision')
REPO=ROOT/'repo'
def setup(c):
    job_channels.hosted()
    c['job_deadline']=time.monotonic()+4500
    c['phase']=lambda label:c['db_log']('CHECK_PHASE',label)
    parts={(name,int(i)):body for name,i,body in json.loads((HERE/'originals.json').read_bytes())}
    c.update(surrogates=[],parts=parts,later_blocks=parts,state=c['private']/'state',restore_repo=Path('/root/restore-source'))
    c['dsn_file']=c['state']/'admin.dsn'
    def prompt(pc,script,steps):
        assert pc=='pc3'
        if not steps:return c['shell'](script)
        (pattern,answer),=steps
        def typed(code):
            match=pattern.search("번호 "+code+": ")
            assert match
            return answer(match)
        with Terminal(cwd=str(c['repo'])) as term:
            rc,out,n=term.paste(script,answer=typed,limit=330)
        assert n==1
        return rc,out
    c.update(paste=prompt,prompt=prompt)
    blocks={n:parts[n,1] for n in ('240a','191b','T0')}
    snapshot_gate.attach(c,blocks,{n:hashlib.sha256(t.encode()).hexdigest() for n,t in blocks.items()})
    c['db_blocks'].update({n:parts[n,1] for n in ('T0','T1','180','138')})
    c['state'].mkdir(mode=0o700)
    c['proof_words']={n:secrets.token_hex(28) for n in ('issuer','transfer','operator')}
    src=c['repo']
    cmd('git','clone','--no-hardlinks','--no-local','--quiet',src,c['restore_repo'])
    assert cmd('git','-C',c['restore_repo'],'rev-parse','HEAD')==mid.BASE
    dest=c['private']/'approved-restore'
    output=s1_s4.paste(c,'pc3','163a',dict(SOURCE=c['restore_repo'],APPROVED_SHA=mid.BASE,EXPORT=dest),'TOOLS sha256:')
    image=mid.one('^TOOLS (sha256:'+mid.HEX+')$',output)
    files={n:pin(dest/n) for n in ('verify.tar','pc4_restore.py','pc4_founding_restore.py')}
    assert all(output.splitlines().count(v+'  '+k)==1 for k,v in files.items())
    c['early_kit']=(dest,files,image)
    c['db_log']('CHECK_163A_FIRST_KIT')

def bootstrap(c):
    write(c['dsn_file'],c['installer']()+'\n')
    c['admin_pin']=pin(c['dsn_file'])
    c['temporary_requester']=str(uuid4())
    c.update(public=c['private']/'s3/public',evidence=c['private']/'s3/original/evidence')
    s1_s4.paste(c,'pc3','180',dict(STEP='read',STATE=c['state'],TENANT=c['tenant'],EPOCH=c['epoch'],OWNER='none',
          BEFORE='none',SERVICE='none',SERVICE_FILE='none',PASS_FILE='none'),'ADMIN_DSN 계정=postgres DB=saintvision sha256='+c['admin_pin'],t1=True)
    return json.dumps([c['temporary_requester'],c['proof_words']['issuer'],c['proof_words']['transfer']])

def transition(c,realm):
    c['legacy_subject']=realm.subject
    c['middle']={}
    s1_s4.transition(c)
    assert c['middle']['user_id']=='usr_'+'0'*26
    c['db_log']('CHECK_138_180_READY')

def login_admin(realm):
    cid=realm.admin['IDP_ID']
    assert cid==realm.values['S0_LOGIN_ID'] and realm.values['S0_LOGIN_PORT']=='8443'
    assert realm.values['S0_LOGIN_HOST']=='login.test'
    docker('exec',cid,'/opt/keycloak/bin/kcadm.sh','config','truststore','--trustpass','public-only','/run/public.jks')
    docker('exec',cid,'sh','-ec','. /run/secrets/keycloak.env; export KC_CLI_PASSWORD=$KC_BOOTSTRAP_ADMIN_PASSWORD; exec /opt/keycloak/bin/kcadm.sh config credentials --server https://login.test:8443 --realm master --user "$KC_BOOTSTRAP_ADMIN_USERNAME"')
    realm.log('CHECK_ADMIN_HTTPS_8443')

def logout(c,m,realm):
    c['login_inputs']=dict(direct=realm.values)
    body=m.blocks['166','bash']
    try:
        m.blocks['166','bash']=c['parts']['166',2]
        m.block('166','pc3','ADMIN_SESSION_CLEARED',IDP_ID=m.f['idp_id'],ADMIN=m.f['admin'])
    finally:m.blocks['166','bash']=body
    os.environ['S0_LOGIN_HOST']=realm.values['S0_LOGIN_HOST']

def stages(c,m):
    c['db_log']('CHECK_S8_BEGIN')
    roles(c)
    c['db_log']('CHECK_PC4_INDEPENDENT_VFS')
    m.backup()
    c['db_log']('CHECK_51A_REUSE_178_191_RETURN_AND_CLEANUP')
    m.old_nodes()
    c['db_log']('CHECK_OLD_NODES')
    custody(c)
    c['db_log']('CHECK_S9_INPUT')
    mid.room(c)
    c['read_registered']=lambda reg:mid.registered(c,reg)
    c['approval_screen']=m.screen
    out,reg=job.start_plan(c)
    c['db_log']('CHECK_180_241_BOTH_220A_220B_REGISTERED')
    later=Trial(c)
    later.issue(out,reg)
    root=c['trust']/'issuance/spent'
    slots=('CP',*late.SLOTS)
    expected={reg['sha256']+'-'+slot:slot for slot in slots}
    assert set(c['machines'].on('pc2','ls','-1A',root).splitlines())==set(expected)
    for name,slot in expected.items():
        assert json.loads(c['machines'].on('pc2','cat',root/name))==dict(planSha256=reg['sha256'],slot=slot)
    c['db_log']('CHECK_S10_TWO_APPROVALS_SIX_RESERVATIONS')
    later.stop_and_backup()
    assert re.fullmatch(mid.HEX,c['begin_backup_pin'])
    c['db_log']('CHECK_S11_STOP_BACKUP_RESTORE_SIGNED')
    c['db_log']('PARTIAL_END_S11_NO_S12')
    assert re.fullmatch(mid.HEX,later.stopped_ids)
    recover(c,m,later)

def recover(c,m,later):
    # Separate give-up exploration. Do not reuse the previous stop evidence.
    assert m.stopped()
    start=time.monotonic()
    result=later.nb('263b',TENANT=c['tenant'],IDS=later.stopped_ids,
        steps=[(re.compile(r'번호 ([0-9]{4}): '),lambda match:'GIVE-UP '+match[1])])
    elapsed=round(time.monotonic()-start,3)
    assert len(re.findall(r'(?m)^SERVER_BACK_ON ',result))==1
    c['db_log']('CHECK_263B_SERVER_BACK_ON_SECONDS',elapsed)
    def state(name):
        return docker('inspect','--type','container','-f','{{.State.Status}} {{.State.StartedAt}} {{.RestartCount}}','saintvision-'+name)
    worker=state('worker')
    assert worker.startswith('running ') and m.stopped()
    for name in ('control-plane','observer'):
        assert docker('inspect','--type','container','-f','{{.State.Status}} {{.State.Health.Status}}','saintvision-'+name)=='running healthy'
    with m.screen():
        page=m.page()
        page.close()
    assert m.stopped() and state('worker')==worker
    c['db_log']('CHECK_263B_HEALTHY_WORKER_STABLE_KILL_LOGIN')

def roles(c):
    # The H2 realm already owns trial-private. No VM host socket is mounted.
    job_channels.hosted()
    mach=fx.Machines()
    roles=('pc1','pc2','pc4','pc5')
    def build(pc):
        body=fx.dockerfile(pc).replace('"iptables":false,','"iptables":false,"ip6tables":false,')
        if pc in ('pc1','pc2','pc4'):
            body+='\nRUN apt-get update && apt-get install -y --no-install-recommends python3-venv libpam-systemd\n'
        if pc=='pc2':body+='\nRUN useradd -m -s /bin/bash trialuser\n'
        if pc=='pc5':body+='\nRUN apt-get update && apt-get install -y docker.io && (command -v docker || apt-get install -y docker-cli)\n'
        body+='\nRUN python3 -m venv /opt/saintvision/venv && /opt/saintvision/venv/bin/python -m pip install --no-cache-dir cryptography==50.0.1 psycopg[binary]==3.3.5 pydantic==2.13.5\n'
        fx.docker('build','-q','-t','staged-'+pc,'-',data=body)
    with ThreadPoolExecutor(3) as pool:list(pool.map(build,roles))
    ids=mach.ids={}
    for pc in roles:
        spec=['--privileged','--cgroupns=private','--network','trial-private','-v','/var/lib/docker']
        if pc=='pc5':
            spec+=['-v','staged-home:/etc/saintvision','-v','staged-home:/root/SaintVisionIssuance']
            init=['dockerd','--storage-driver=vfs','--iptables=false','--ip6tables=false','--bridge=none','--ip-forward=false','--ip-masq=false']
        else:
            spec+=['--tmpfs','/run','--tmpfs','/tmp']
            init=['/sbin/init']
        ids[pc]=docker('run','-d','--name',pc,*spec,'staged-'+pc,*init)
    engines={docker('info','-f','{{.ID}}')}
    for pc in roles:
        for _ in range(90):
            try:ident=mach.on(pc,'docker','info','-f','{{.ID}}')
            except RuntimeError:time.sleep(1);continue
            if ident:break
            time.sleep(1)
        else:raise TimeoutError(pc)
        assert ident not in engines
        engines.add(ident)
    c['machines']=mach
    c['users']=fx.USERS
    cmd('useradd','-m','-s','/bin/bash',fx.USERS['pc3'])
    c['prepare_inputs']=dict(transfer=fx.transfer(mach))
    job_channels.attach(c,ids)
    ref=cmd(c['python'],'tools/ci_images.py','--ref','postgres:16-alpine',cwd=c['repo'])
    assert re.fullmatch(r'[\w./:-]+@sha256:[a-f0-9]{64}',ref)
    assert any(x.endswith('@'+ref.split('@')[1]) for x in json.loads(docker('image','inspect','-f','{{json .RepoDigests}}',c['data_inputs']['PG_IMAGE_ID'])))
    mach.on('pc4','docker','pull','--platform','linux/amd64',ref)
    c['pg_ids']=dict(pc4=mach.on('pc4','docker','image','inspect','-f','{{.Id}}',ref))
    c['pg_digest']=ref.split('@')[1]
    c['middle']['repos']['pc3']=c['repo']
    c['middle']['dirs']['pc3']=c['private']
    c['restore_tools']=s1_s4.restore_identity(c,*c['early_kit'])
    snapshot_gate.bind_backup(c)
    c['middle_blocks'].update({(n,'bash'):c['parts'][n,1] for n in ('51a','178')})

def stage_source(c,pc):
    m=c['machines']
    m.sh(pc,'set -C; umask 077; mkdir /opt/saintvision/repo; install -d -m700 /etc/saintvision/sv-approval /root/continuous/s3')
    with sp.Popen(['git','archive',mid.BASE,'tools','deploy/lan','contracts/proposed/fleet5-node-ca-founding','contracts/proposed/fleet5-node-ca-r3'],
                  cwd=c['repo'],stdout=sp.PIPE,stderr=sp.DEVNULL) as proc:
        sp.run(['docker','exec','-i',m.ids[pc],'tar','-xf','-','-C',REPO],stdin=proc.stdout,check=True,timeout=180)
        assert proc.wait(timeout=30)==0
    m.sh(pc,'cd /opt/saintvision; cp -a repo/tools .; mkdir deploy; cp -a repo/deploy/lan deploy/')
    if pc!='pc5':
        m.sh(pc,'set -C; umask 077; printf %s node'+pc[-1]+' >/etc/saintvision/sv-approval/slot')
        m.give(pc,HERE/'sv-access/sv-round','/usr/local/sbin/sv-round','0755')
    c['middle']['repos'][pc]=REPO
    c['middle']['dirs'][pc]=c['private']

def custody(c):
    # One-time synthetic S3 key material is encrypted at creation. Never send it to a log or artifact.
    mac=c['machines']
    for pc in mac.ids:stage_source(c,pc)
    field_tools(c)
    assert pin(REPO/'tools/node_bootstrap_issuance.py')==pin(c['repo']/'tools/node_bootstrap_issuance.py')
    assert pin(HERE/'sv-access/sv-round')==relay.ROUND and pin(HERE/'relay/sv_round.py')==relay.FIVE
    s3=c['private']/'s3'
    trust=c['trust']
    values=c['realm'].values
    ca=Path(values['S0_CA'])
    assert ca==Path(c['middle']['login_ca']) and pin(ca)==values['S0_CA_SHA256']
    late.install(trust/'login-ca.pem',ca.read_bytes())
    (trust/'executables').mkdir(mode=0o700)
    for slot in ('CP',*late.SLOTS):
        observed=json.loads((c['public']/(slot+'.json')).read_bytes())
        assert observed['executable']==pin(s3/'layout')
        dest=trust/'executables'/slot.lower()
        late.install(dest,(s3/'layout').read_bytes())
        assert pin(dest)==observed['executable']
    c['db_log']('CHECK_SYNTHETIC_S3_OBSERVED_FILES_REAL_LOGIN_CA')
    c['prepared']={pc:dict(repo=REPO) for pc in mac.ids}
    assert c['closure_pin']==pin(c['trust']/'issuance/bootstrap'/c['tenant']/'closure.json')
    def give(pc,path,dest):
        mac.sh(pc,'umask 077; mkdir -p '+shlex.quote(str(dest.parent))+'; test ! -e '+shlex.quote(str(dest)))
        docker('cp',path,mac.ids[pc]+':'+str(dest))
        assert mac.on(pc,'sha256sum',dest).split()[0]==pin(path)
    for file in (c['trust']/'issuance').rglob('*'):
        if file.is_file():
            assert not file.is_symlink() and b'PRIVATE KEY' not in file.read_bytes()
            give('pc2',file,file)
            if file.parent==c['trust']/'issuance':
                give('pc5',file,file)
    spent=c['trust']/'issuance/spent'
    mac.sh('pc2','umask 077; mkdir -m700 -- '+shlex.quote(str(spent)))
    assert mac.on('pc2','stat','-c','%u:%a:%F',spent)=='0:700:directory'
    c['db_log']('CHECK_PC2_FRESH_SPENT')
    for name,pc in [('issuer','pc2'),('transfer','pc5')]:
        key=s3/(name+'.pk8')
        assert key.read_bytes().startswith(b'-----BEGIN ENCRYPTED '+b'PRIVATE KEY-----')
        give(pc,key,key)
        key.unlink()
    for name in ('chain.pem','CP.csr',*(k+'.csr' for k in late.SLOTS)):
        give('pc2',c['public']/name,s3/name)
    # The previous S3 baseline is replaced by a fresh inventory of the isolated PC2 fixture.
    c['phase']('PC2-inventory')
    inventory_files(c)
    c['middle'].update(issuer_key=s3/'issuer.pk8',access=Path('/root/key-code'),code_check=c['pc2_review'])
    c['answer']=c['proof_words'].__getitem__
    c['later'].update(home5=relay.ROOT,plan47=Path('/root/s9/plan47.py'),transfer_key=s3/'transfer.pk8',
        csr={k:s3/(k+'.csr') for k in ('CP',*late.SLOTS)},chain=s3/'chain.pem',final=c['private']/'founding-final',
        backup=c['private']/'s11-backup',stopped=c['private']/'s11-stopped',
        rollback=dict(OWNER=c['founding_owner'],ROLLBACK=Path('/root/s9/begin_rollback.py'),TOOL_PYTHON=mid.PY))
    Path('/root/s9').mkdir(mode=0o700)
    for name in ('plan47.py','begin_rollback.py'):
        target=Path('/root/s9')/name
        late.install(target,(HERE/name).read_bytes());target.chmod(0o600)
        st=target.stat()
        assert st.st_uid==0 and st.st_nlink==1 and st.st_mode&0o7777==0o600
    c['middle']['repos']['pc3']=REPO
    original=c['paste']
    def diagnostic(pc,body,steps):
        try:rc,output=original(pc,body,steps)
        except Exception as exc:
            inner=exc.__context__
            c['db_log']('DIAG_TERMINAL',pc,type(inner).__name__)
            raise
        if rc:
            reasons=('fieldtrial','PLAN47_STOP','CalledProcessError','ValueError','PermissionError','FileNotFoundError','ModuleNotFoundError','Traceback','중단:','not found','Permission denied','RuntimeError','AssertionError','InvalidSignature','IntegrityError')
            c['db_log']('DIAG_PLAN',rc,[i for i,v in enumerate(reasons) if v in output])
        return rc,output
    c['paste']=diagnostic
    mac.sh('pc5','chmod 700 /root/SaintVisionIssuance; mkdir -m700 /root/SaintVisionIssuance/writer-operator')
    obj=Trial(c)
    obj.talk('pc5',obj.pc5('node_writer_evidence','keygen'),[obj.operator(),obj.operator()])
    for name in ('operator.pub','operator.spki-sha256'):
        src=relay.ROOT/'writer-operator'/name
        value=sp.check_output(['docker','exec',mac.ids['pc5'],'cat',src],timeout=20)
        late.install(c['trust']/name,value)


def inventory_files(c):
    s1_s4.remote(c,'pc2','mkdir -m700 /root/key-code')
    for name,digest in [('pc2_code_check.py','79898cdda623f91247807f6fd18c9aeb5b9417c4f72688ee312cdf57b7aa0ab4'),
                        ('sv-access/sv-keytime.sh','2021408a9b48fe555882fc6e07aaf98d10d970f6359ee1094385a30047af6544')]:
        s1_s4.send_text(c,'pc2',(HERE/name).read_bytes(),Path('/root/key-code')/Path(name).name,digest)
    path='/root/key-code/pc2_code_check.py'
    value=s1_s4.remote(c,'pc2','/usr/bin/python3 -ISB '+path+' inventory trialuser')
    match=re.fullmatch('INVENTORY_ONLY ([0-9a-f]{64})',value)
    assert match
    c['pc2_review']=dict(T=path,CHECK=match[1],OPERATOR='trialuser')

class Trial(late.Later):
    def call(self,pc,script,marker=None):
        rc,text=self.c['channels'][pc](script,'')
        if rc:
            reasons=('Preparation stopped:', 'FileNotFoundError','PermissionError','FileExistsError','ValueError','RuntimeError','AssertionError','KeyError','ModuleNotFoundError','InvalidSignature','IntegrityError','Traceback')
            self.c['db_log']('DIAG_CALL',pc,rc,[i for i,v in enumerate(reasons) if v in text])
            if 'founding_prepare.py' in script and 'assemble' in script:
                root=self.c['trust']/'founding'/self.op
                names=('plan.json','plan-signatures.json','search.md','material/control-cert.pem','material/node5/peer-policy.json')
                self.c['db_log']('DIAG_ASSEMBLE_FILES',[int((root/name).is_file()) for name in names])
        mid.need(rc==0 and (not marker or marker in text),pc+' command')
        return text
    def invoke(self,pc,n,fields,part=1,steps=()):
        self.c['db_log']('CHECK_NB',n,pc)
        rc,text=super().invoke(pc,n,fields,part,steps)
        if rc==3 and n=='263b':
            reasons=('멈춘 컨테이너가 아닙니다','창설 표가 없습니다','창설 명령이','켜도 되는 상태가','세 서버의 것이 아닌 DB 접속','DB 잠금을')
            self.c['db_log']('DIAG_263B_REFUSED',[i for i,v in enumerate(reasons) if v in text])
            try:
                from datetime import datetime
                observed=time.time()
                checks=json.loads(docker('inspect','--type','container','-f','{{json .State.Health.Log}}','saintvision-postgres'))
                last=checks[-1]
                times=[round(observed-datetime.fromisoformat(last[k].replace('Z','+00:00')).timestamp(),3) for k in ('Start','End')]
                self.c['db_log']('DIAG_263B_LAST_HEALTH_AGE',times,last['ExitCode'])
                # Only inspect counts after the original session exited. Never add a competing client during the check.
                counts=docker('exec','saintvision-postgres','psql','-XAtq','-U','postgres','-d','saintvision','-c',
                    "select count(*), count(*) filter(where application_name='pg_isready'), count(*) filter(where client_addr is null) from pg_stat_activity where backend_type='client backend' and pid<>pg_backend_pid()")
                if re.fullmatch('[0-9]+[|][0-9]+[|][0-9]+',counts):self.c['db_log']('DIAG_263B_POST_COUNTS',counts)
            except Exception:self.c['db_log']('DIAG_263B_OBSERVATION_UNAVAILABLE')
        if not rc and n=='136a':
            self.stopped_ids=mid.one('^STOPPED_IDS ('+mid.HEX+')$',text)
        if rc:self.c['db_log']('DIAG_NB',n,rc,[i for i,s in enumerate(('Traceback','ModuleNotFoundError','PermissionError','ValueError','STOP ','중단:','not found','FATAL','ERROR:')) if s in text])
        return rc,text
    def talk(self,pc,script,steps=(),marker=None):
        result=super().talk(pc,script,steps,marker)
        if pc=='pc2' and marker=='Founding leaf issued.':self.c['db_log']('CHECK_LEAF_ISSUED')
        return result
    def approve(self,path,reg,issuance):
        self.c['db_log']('CHECK_APPROVAL_WAIT',int(issuance))
        super().approve(path,reg,issuance)
        self.c['db_log']('CHECK_APPROVAL_DONE',int(issuance))
    def carry(self):
        # A0/A1 are outside this slice. Only the transport and site lookup are local.
        # The approved coordinator computes the flow, compares every digest and invokes
        # the approved four role endpoints. The fifth inbox mirrors only public files.
        c=self.c
        home=c['private']/'pc5-public'
        home.mkdir(exist_ok=True,mode=0o700)
        remote=self.five/'handover/plan-full'
        tool=HERE/'relay/sv_round.py'
        assert pin(tool)==relay.FIVE
        api=runpy.run_path(str(tool))
        def channel(cfg,slot,*words,data=None,timeout=150):
            assert slot in api['LINUX'] and words[0] in ('handover-list','handover-send','handover-store')
            if words[0]!='handover-list':
                assert len(words)==3 and words[2] in api['FLOW'][words[1]]
            pc='pc'+slot[-1]
            script=mid.cmd(mid.PY,'-IB',HERE/'sv-access/sv-round' if pc=='pc3' else '/usr/local/sbin/sv-round',*words)
            raw='' if data is None else api['canonical'](data).decode()
            assert len(raw.encode())<=api['LIMIT']
            rc,text=c['channels'][pc](script,raw)
            assert rc==0
            result=api['loads'](text.encode())
            if words[0]=='handover-list':assert result['slot']==slot
            return result
        # Read the public response only after the PC5 signer has produced it.
        folder=home/'handover/plan-full'
        if folder.exists():
            signature=remote/'plan-signatures.json'
            rc,text=c['channels']['pc5'](mid.cmd('base64','-w0',signature),'')
            if rc==0:
                import base64
                late.install(folder/signature.name,api['public'](base64.b64decode(text,validate=True)))
            else:assert self.call('pc5',mid.cmd('test','!','-e',signature))==''
        carry=api['carry']
        carry.__globals__.update(TRUST=home,call=channel,config=lambda nodes:None)
        carry()
        for sub in ('limits','plan-full'):
            for path in (home/'handover'/sub).glob('*'):
                if path.name=='plan-signatures.json':continue
                target=self.five/'handover'/sub/path.name
                if c['channels']['pc5'](mid.cmd('test','!','-e',target),'')[0]==0:
                    self.write5(target,api['public'](path.read_bytes()))
                assert self.call('pc5','sha256sum <'+str(target)).split()==[pin(path),'-']
        c['db_log']('CHECK_CARRY_FOUR_LOCAL_TRANSPORT')

def field_tools(c):
    import preparation
    assert not REPO.exists()
    # Match preparation on the disposable PC3, including inherited ACLs.
    for folder in (Path('/opt'),ROOT):
        assert folder.resolve(strict=True)==folder and folder.stat().st_uid==0
        c['db_log']('CHECK_PC3_PARENT',int(bool(folder.stat().st_mode&0o022)))
        cmd('setfacl','-b','-k',folder)
        folder.chmod(0o755)
    assert cmd('git','-C',c['repo'],'rev-parse','HEAD')==mid.BASE
    cmd('git','clone','--no-local','--quiet',c['repo'],REPO)
    assert cmd('git','-C',REPO,'rev-parse','HEAD')==mid.BASE
    target=REPO/'fieldtrial'
    target.mkdir(mode=0o755)
    blocks=c['parts']
    for name in ('s12.py','s14.py','renewal_step.py','cut_stop.py','node_record_trial.py','departure_note.py'):
        src=HERE/'fieldtrial'/name
        assert all(pin(src)+'  '+name in blocks[tag,1] for tag in ('252a','252b'))
        late.install(target/name,src.read_bytes())
    def report(pc,script,steps):
        rc,out=c['prompt'](pc,script,steps)
        if rc or '종료 코드 0' not in out.splitlines():
            reasons=('도구 폴더나 저장소','root만 바꿀','도구 폴더에 빠진','root 말고도','승인된 도구와','저장소를 읽지','승인한 커밋의','제외 목록이 글','제외 목록에 다른','도구 폴더 밖에','event not found','No such file','Permission denied','command not found','fatal:')
            c['db_log']('DIAG_FIELD',rc,[i for i,v in enumerate(reasons) if v in out])
        return rc,out
    paste=preparation.terminal(dict(c,prompt=report),blocks)
    def body(tag):return preparation.render(blocks[tag,1],PC='PC3',SHA=mid.BASE)
    paste('pc3',body('252a'),['FIELD_TOOLS_HIDDEN PC3','종료 코드 0'])
    def verify(pc):
        assert pc=='pc3'
        text=paste(pc,body('252b'),['commit '+mid.BASE,'종료 코드 0'])
        assert len(re.findall(r'(?m)^FIELD_TOOLS_OK PC3 [0-9]{8}T[0-9]{6}Z$',text))==1
        record,=re.findall(r'(?m)^FIELD_TOOLS_RECORD (/etc/saintvision/field-tools/[a-zA-Z0-9-]+) ([a-f0-9]{64})$',text)
        path=Path(record[0])
        assert path.resolve(strict=True)==path and path.is_file() and path.stat().st_nlink==1 and pin(path)==record[1]
        records=c.setdefault('field_tool_records',[])
        assert all(row[1]!=str(path) for row in records)
        records.append((pc,*record))
        c['db_log']('CHECK_FIELD_TOOLS_PC3',len(records))
        return True
    c['verify_field_tools']=verify
