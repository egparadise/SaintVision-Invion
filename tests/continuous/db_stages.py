"""Hosted disposable DB stages. No shell transcripts, exported state or product edits."""
import hashlib,json,os,re,secrets,shlex,shutil,subprocess as sp,sys,time
from pathlib import Path
from uuid import uuid4
import psycopg
import continuity as link
import continuous_job as job
from continuity import require
REV='825de23c349467ee959921bf426ded0194bdb7a8'
REF='35160443cf81072b9483ce6b2ea507a95165ba7d8f9ee68c1dbb7bd88a173b88'
def pin(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def write(p,s):
    with Path(p).open('x',encoding='utf8') as f:
        os.fchmod(f.fileno(),0o600);f.write(s)
def log(c,*args):c.get('db_log',lambda *a:None)(*args)
def cmd(*args,**opts):
    return sp.run(args,capture_output=True,check=True,text=True,timeout=200,**opts).stdout.strip()
def docker(*a,**kw):return cmd('docker',*a,**kw)
def safe(c):
    require(os.environ.get('RUNNER_ENVIRONMENT')=='github-hosted' and os.environ.get('GITHUB_ACTIONS')=='true' and os.geteuid()==0,'hosted root')
    require(c['product']==REV==cmd('git','-C',c['repo'],'rev-parse','HEAD') and c['private']==Path('/root/continuous'),'trial only')
def fill(text,values):
    def change(m):
        v=str(values[m[1]])
        require(v and not re.search(r"[\r\n\x00'!]",v),'unsafe placeholder')
        return m[1]+"='"+v+"'"
    result=re.sub(r"(\w+)='<[^'\n]+>'",change,text)
    require("'<" not in result,'missing value')
    return result
def one(out,key):
    m,=re.findall('(?m)^'+key+' ([a-f0-9]{64})$',out.replace('\r',''))
    return m
def block(c,n,values,marker,ask=False):
    b=c['db_blocks']
    script=b['T0']+'\n'+fill(b['T1'],dict(REPO=c['repo'],APPROVED_SHA=c['product'],PRIVATE=c['private']))+'\n'+fill(b[n],values)
    if ask and 'sure_run' in c:
        rc,text=c['sure_run'](script)
    elif ask:
        import pexpect
        with c['spawn']('pc3',script) as child:
            child.expect(r'번호 ([0-9]{4}): ')
            number=child.match.group(1)
            require(re.fullmatch('[1-9][0-9]{3}',number),'challenge')
            first=child.before
            name,=re.findall(r'(?m)^\s*대상: ([a-zA-Z0-9_.-]+)\r?$',first)
            require(name==cmd('hostname'),'PC3 host')
            child.sendline(name+' '+number);child.expect(pexpect.EOF)
            # With terminal echo disabled, the first result immediately follows the prompt.
            text=child.before;child.close();rc=child.exitstatus
    elif 'prompt' in c:rc,text=c['prompt']('pc3',script,())
    else:rc,text=c['run'](script,'')
    text=text.replace('\r','')
    lines=text.splitlines()
    matches=[x for x in lines if x==marker or x.startswith(marker+' ')]
    if n=="231" and "phase" in c:
        step=values["STEP"]
        require(step in ("check","up"),"data operation")
        c["phase"]("NB-231-"+step+"-rc"+str(rc)+"-rows"+str(len(matches))+"-end"+str(lines.count("종료 코드 0")))
        flags=("이미 있는 볼륨","이미 있는 컨테이너","포트 ","postgres:16-alpine","저장소나 nginx","아직 켜져","기동하지 못","비어 있지","다릅니다","Docker에 묻지","event not found","permission denied","not found","Error response","invalid reference","already in use","Traceback","healthcheck","no space left","\x1b[")
        for index,phrase in enumerate(flags):
            if phrase in text:c["phase"]("NB-231-"+step+"-class-"+str(index))
        if marker in text and not matches:c["phase"]("NB-231-"+step+"-joined")
    require(rc==0 and len(matches)==1 and [x for x in lines if x.startswith('종료 코드 ')]==['종료 코드 0']
            and lines.index(matches[0])<lines.index('종료 코드 0') and 'event not found' not in text,'NB-'+n+' '+marker)
    log(c,n,marker)
    return text
def target(c,role,port,db,password):
    p=c['private']/'move'/role;p.mkdir(mode=0o700,parents=True)
    f,g=(c['service_file'],c['pass_file']) if role=='new' else (p/'service',p/'pass')
    write(f,f'[move]\nhost=127.0.0.1\nport={port}\ndbname={db}\nuser=postgres\n')
    write(g,f'127.0.0.1:{port}:{db}:postgres:{password}\n')
    info=dict(kit=c['kit'],repo=c['repo'],py=c['python'],sha=REV,service=f,bundle=p/'bundle',ref=c['ref'],refpin=REF,
              space_record=c['private']/'space.json',space_pin=c.get('space_pin',''))
    info['pass']=g
    c['targets'][role]=info
    c['connect'][role]=lambda:psycopg.connect(host='127.0.0.1',port=port,user='postgres',password=password,dbname=db,connect_timeout=5)
    for _ in range(60):
        try:
            with c['connect'][role]() as conn:require(conn.execute('select current_database()').fetchone()==(db,),'database')
            return
        except psycopg.OperationalError:time.sleep(1)
    raise RuntimeError('database timeout')
def prepare68(c):
    safe(c)
    from seed import seed
    import replace_guard as guard
    require('targets' not in c and pin(c['ref'])==REF,'prepare once')
    require(cmd('git','-C',c['legacy_repo'],'rev-parse','HEAD')=='96afd799d49717fd40e4ddabd538d82accbe1958','history')
    c.update(targets={},connect={},service_file=Path('/root/.pg_service.conf'),pass_file=Path('/root/.pgpass'),database='saintvision')
    p=c['private'];pw=secrets.token_hex(32)
    env=dict(os.environ,POSTGRES_PASSWORD=pw)
    image=c['source_image']
    require(re.fullmatch('postgres@sha256:[a-f0-9]{64}',image),'pinned source')
    import old_db_shape
    require(image==old_db_shape.IMAGE,'source digest')
    box=old_db_shape.start('fixture-old-db','sample',pw,port=25434,image=image,direct=True,more=('-v','fixture-old-db-empty:/var/lib/postgresql/data'))
    require(docker('exec','-u','postgres',box,'sh','-ec','[ -d /var/lib/postgresql/data ] && contents=$(ls -A /var/lib/postgresql/data) && test -z "$contents" && sed -n "2,5p" /proc/1/cwd/postmaster.pid').splitlines()[::2]==['/keep/cluster','25434'],'source PGDATA and port')
    require(docker('exec','-u','postgres',box,'sed','-n','5p','/proc/1/cwd/postmaster.pid')=='/var/tmp','source socket')
    c['connect']['old']=lambda:psycopg.connect(host='127.0.0.1',port=25434,user='postgres',password=pw,dbname='sample',connect_timeout=5)
    for _ in range(90):
        try:
            with c['connect']['old']() as check:
                require(check.execute("select current_database()").fetchone()==('sample',),'source sample')
            break
        except psycopg.OperationalError:time.sleep(1)
    else:raise RuntimeError('source did not start')
    env=dict(os.environ,PGPASSWORD=pw,PYTHONPATH=str(c['legacy_repo']/'tools'),INV_MIGRATION_DSN='postgresql+psycopg://postgres@127.0.0.1:25434/sample')
    cmd(c['python'],'-B','-m','alembic','upgrade','0068',cwd=c['legacy_repo'],env=env)
    tid,epoch=c['tenant'],c['epoch']
    node='nod_'+'1'*26
    with c['connect']['old']() as db:
        from inv.identity import public_subject
        if 'start_legacy_api' in c:
            require(c['login_owner'] and c['issuer'],'missing S0 owner')
            c['legacy_subject']=public_subject(c['issuer'],c['login_owner'])
        seed(db,tid,epoch,node,owner=c.get('legacy_subject'))
        project,w,user=db.execute('select project_id,workspace_id,created_by_user_id from public.workspaces').fetchone()
        for i in (2,3):
            db.execute("insert into public.workspaces(tenant_id,project_id,workspace_id,name,status,created_by_user_id) values(%s,%s,%s,%s,'ready',%s)",(tid,project,'wsp_'+str(i)*26,'sample'+str(i),user))
        from inv.workspace_files import canonical
        from inv.workspace_resume import bounded_snapshot
        rid,wl,subject=db.execute('select r.run_id,w.spec,u.external_subject from public.runs r join public.workloads w using(tenant_id,workload_id) join public.users u on u.tenant_id=r.tenant_id and u.user_id=r.requested_by_user_id').fetchone()
        sid=str(uuid4())
        payload=canonical(dict(format='workspace-snapshot:1',workspaceId=w,directories=[],files=[]))
        bounded_snapshot(payload,w)
        wl['workspaceStart']=dict(startId=sid,stepId='python',nodeId=node,inputSha256=guard.sha(payload),inputSizeBytes=len(payload),profileVersion='old-1',policyVersion='old-1',cpuResourceId='cpu-1',memoryResourceId='memory-1')
        db.execute("insert into inv.workspace_starts(tenant_id,project_id,run_id,start_id,workspace_id,step_id,requester_id,recovery_epoch,workload,snapshot) values(%s,%s,%s,%s,%s,'python',%s,%s,%s::jsonb,%s)",(tid,project,rid,sid,w,subject,epoch,json.dumps(wl),payload))
        c['workspace_ids']=[x[0] for x in db.execute('select workspace_id from public.workspaces order by 1')]
        c['old_node_ids']=[node]
        for i in (2,3,4):
            other='nod_'+str(i)*26
            db.execute("insert into inv.nodes(tenant_id,node_id,status,recovery_epoch,clock_skew_seconds) values(%s,%s,'offline',%s,0)",(tid,other,epoch))
            c['old_node_ids'].append(other)
        for i in range(1,4):
            db.execute("insert into inv.runs(tenant_id,project_id,run_id) select tenant_id,project_id,%s from inv.workspace_starts",('run_'+str(i)*26,))
        for state in ('validated','planned','awaiting_approval'):
            db.execute("update inv.runs set state=%s,version=version+1 where run_id in (select run_id from inv.workspace_starts)",(state,))
        ago='-1 hour' if c.get('approval_case','expired')=='expired' else '2 hours'
        aid='apr_'+'3'*26
        db.execute("insert into inv.approval_requests(tenant_id,project_id,run_id,approval_id,requester_id,action_digest,policy_decision_id,policy_version,recovery_epoch,bound_run_version,required_approvals,expires_at,created_at) select tenant_id,project_id,run_id,%s,requester_id,%s,'synthetic','trial',recovery_epoch,4,2,clock_timestamp()+%s::interval,clock_timestamp()-interval '3 hours' from inv.workspace_starts",(aid,'f'*64,ago))
        db.execute("insert into inv.approval_audit(tenant_id,approval_id,event_id,actor_id,phase,record) select tenant_id,approval_id,gen_random_uuid(),requester_id,'requested','{}' from inv.approval_requests")
        assert db.execute("select status,recovery_epoch::text from inv.nodes").fetchall()==[("offline",c["epoch"])]*4
        assert db.execute("select p.state,r.state from public.runs p join inv.runs r using(tenant_id,run_id)").fetchall()==[('draft','awaiting_approval')]
        log(c,'FALSE_FOUR_LINKED')
        assert dict(db.execute('select state,count(*) from inv.runs group by state').fetchall())=={'draft':3,'awaiting_approval':1}
    root=p/'former';root.mkdir(mode=0o700)
    folders=[root/n for n in ('working','objects','restore')]
    for f in folders:f.mkdir(mode=0o700)
    c['old_api']=root/'api.json'
    write(c['old_api'],json.dumps(dict(allowedOrigins=[c['origin']],business=True,identity=dict(audience='sv-api',client_ids=['sv-portal'],issuer=c['issuer'],jwks_file='/old/jwks.json',tenant_id=tid),workspace=dict(nodeId=node,signingKeyFile='/old/key'))))
    c['old_api_pin']=pin(c['old_api'])
    import old_programs
    def dummy(name,*mount):
        return docker('run','-d','--name','fixture-old-'+name,'--network','none','--restart','unless-stopped','--stop-signal','SIGKILL',*mount,'--pull=never','--entrypoint','sleep','ubuntu:26.04','infinity')
    c.update(legacy_root=root,legacy_folders=folders,legacy_db=box)
    api=c['start_legacy_api'](c) if 'start_legacy_api' in c else dummy('api','-v',str(root)+':/old:ro')
    require(re.fullmatch('[0-9a-f]{64}',api) and docker('inspect','-f','{{.State.Running}}',api)=='true','old API')
    c['old_args']=dict(API=api,OBSERVER=dummy('observer'),SCREENS=' '.join(old_programs.screen('fixture-old-screen'+str(i),'ubuntu:26.04','no' if i==3 else 'unless-stopped') for i in range(4)),DB=box,LOGIN=c['login_id'],DB_NAME='sample',DB_USER='postgres',FOLDERS=' '.join(map(str,folders)))
    log(c,'SOURCE_68_PREPARED')
def approve(c,role):
    old=role=='old';p=c['private']
    fields=dict(PG='fixture-old-db' if old else 'saintvision-postgres',DB='sample' if old else 'saintvision',USE=role)
    first=p/(role+'-base.json')
    if old and 's0_result' in c:
        prior=c['s0_result']['old_db']
        require(pin(prior['file'])==prior['sha256'],'S0 approval replaced')
        text=block(c,'222',dict(fields,OUT=first,EXPECTED=prior['file'],EXPECTED_SHA=prior['sha256']),'DB_BASE_APPROVED old')
        require(pin(first)==prior['sha256'],'old DB no longer matches S0')
    else:
        text=block(c,'222',dict(fields,OUT=first,EXPECTED='none',EXPECTED_SHA='none'),'DB_BASE_READ '+role)
    value=one(text,'FILE_SHA256')
    require(value==pin(first),'222 read')
    doc=json.loads(first.read_bytes())
    require(doc['revision']==('0068_first_workspace_intent' if old else '0074_device_withdrawal'),'222 version')
    require(doc['imageId']==(docker('image','inspect','-f','{{.Id}}',c['source_image']) if old else c['data_inputs']['PG_IMAGE_ID']),'222 image')
    if not (old and 's0_result' in c):
        block(c,'222',dict(fields,OUT=p/(role+'-checked.json'),EXPECTED=first,EXPECTED_SHA=value),'DB_BASE_APPROVED '+role)
    return doc

def move(c):
    safe(c)
    import move68
    if 's0_inputs' in c or 'phase' in c:
        import move68
        source=Path(c['ref'])
        data=source.read_bytes()
        require(hashlib.sha256(data).hexdigest()==REF and source.is_file() and not source.is_symlink(),'reference source')
        ref=c['private']/'approved-ref.json'
        with ref.open('xb') as dst:
            os.fchmod(dst.fileno(),0o600)
            dst.write(data)
        move68.private(ref)
        require(pin(ref)==REF,'reference copy')
        c['ref']=ref
    a=c['old_args'];p=c['private'];targets=c['targets']
    bundle=p/'move'/'old'
    bundle.mkdir(mode=0o700,parents=True)
    targets['old']=dict(kit=c['kit'],repo=c['repo'],py=c['python'],sha=REV,bundle=bundle/'bundle',ref=c['ref'],refpin=REF,space_record=p/'space.json',space_pin='')
    import follow_inputs
    follow_inputs.move(c,'old')
    approved_old=approve(c,'old')
    record=p/'space.json'
    from s1_s4 import paste
    import replace_guard as guard
    old=targets["old"]
    text=paste(c,"pc3","366",{},"REPLACE_REVIEW ",t1=True)
    c["space_pin"]=one(text,"REPLACE_REVIEW")
    require(pin(record)==c["space_pin"],"workspace record hash")
    old['space_pin']=c['space_pin']
    counts=json.loads(record.read_bytes())
    require([counts[x][0] for x in guard.TABLES[:2]]==[3,1],'synthetic workspace counts')
    c.update(workspaces_pin=counts['public.workspaces'][1],workspace_start_pin=counts['inv.workspace_starts'][1])

    require(sorted(r for r in text.splitlines() if r.startswith("REPLACE_COUNT "))==sorted("REPLACE_COUNT "+name+" "+str(value[0]) for name,value in counts.items()),"record count output")

    from contextlib import nullcontext
    around=c.get('around_old_stack',lambda ctx,step:nullcontext())
    with around(c,'look'):
        look=block(c,'230',dict(a,STEP='look',PIN='none'),'OLD_STACK_PIN')
    old_pin=one(look,'OLD_STACK_PIN')
    for role in ('pc4','new'):
        targets[role]={k:role+k for k in ('service','pass','bundle')}
    def observe(role,online=False):
        if role=='pc4' and 'pc4_observe' in c:
            return c['pc4_observe']()
        return link.observe_db(c['connect'][role],move68,online=online)
    def perform(role,script):
        pc='pc4' if role=='pc4' else 'pc3'
        if 'prompt' in c:rc,out=c['prompt'](pc,script,())
        else:rc,out=c['channels'][pc](script,'')
        log(c,'MOVE',role,script.strip().splitlines()[-1].split()[1],rc)
        cleaned=out.replace('\r','')
        if 'phase' in c:
            action=script.strip().splitlines()[-1].split()[1]
            require(action in ('precheck','backup','empty','restore','check','apply','base'),'move action')
            labels=[]
            for word,flag in [('move.sh: OK','kit'),('REPLACE_ROWS_OK','rows'),('SOURCE_68_OK','source'),('STOP replace','replace-refused'),('MOVE_STOP','move-refused'),('event not found','shell-refused')]:
                if word in cleaned:labels.append(flag)
            c['phase']('move-'+role+'-'+action+'-rc'+str(rc))
            for flag in labels:c['phase']('move-'+flag)
            for reason in ('other sessions','target pin','source structure','effective privileges','changed rows','confirmation','row or sequence mismatch','base structure','destination structure'):
                if 'MOVE_STOP ValueError '+reason in cleaned:c['phase']('move-'+reason.replace(' ','-'))
        return rc,cleaned
    def transition(step,*args):
        if step=='stop-writers':
            c['db_started']=time.monotonic()
            with around(c,'stop'):
                require(c['check_old_runs'](c) is True,'158 old mismatch')
                s=block(c,'230',dict(a,STEP='stop',PIN=old_pin),'OLD_STACK_STOPPED',True)
            c['old_folders']=one(s,'OLD_FOLDERS_SHA')
        elif step=='copy-to-pc4':
            follow_inputs.move(c,'close-old')
            c['backup68']=args[0]
            src=targets['old']['bundle']
            require(pin(src/'manifest.json')==args[0],'backup digest')
            if 'pc4_setup' in c:c['pc4_setup'](c)
            else:
                pw=secrets.token_hex(32)
                docker('run','-d','--name','trial-independent','-p','127.0.0.1:25435:5432','-e','POSTGRES_PASSWORD','-e','POSTGRES_DB=saintvision',c['data_inputs']['PG_IMAGE_ID'],env=dict(os.environ,POSTGRES_PASSWORD=pw))
                target(c,'pc4',25435,'saintvision',pw)
                targets['pc4']['bundle'].mkdir(mode=0o700)
            targets['pc4']['space_record']=p/'move/pc4/space.json'
            c['copy']('pc3',p/'space.json','pc4',targets['pc4']['space_record'],c['space_pin'])
            for name in ('manifest.json','snapshot.dump'):
                c['copy']('pc3',src/name,'pc4',targets['pc4']['bundle']/name,pin(src/name))
        elif step=='stop-old-db':
            follow_inputs.restore(c,'stop')
            block(c,'230',dict(a,STEP='db',PIN='none'),'OLD_DB_STOPPED')
        elif step=='start-data-only':
            out=p/'data'
            for op,marker in [('check','NEW_DATA_CAN_START'),('up','NEW_DATA_READY')]:
                output=block(c,'231',dict(c['data_inputs'],STEP=op,OUT=out),marker)
            c['data_services_pin']=pin(out/'data-services.json')
            require(output.splitlines().count(c['data_services_pin']+'  '+str(out/'data-services.json'))==1,'data-services pin')
            facts=json.loads((out/'data-services.json').read_bytes())
            c.update(env_file=out/'server.env',db_container=facts['postgres']['container'],db_volume=facts['postgres']['volume'],data_facts=facts)
            pw,=re.findall('(?m)^POSTGRES_PASSWORD=([0-9a-f]{64})$',c['env_file'].read_text())
            target(c,'new',5432,'saintvision',pw)
            follow_inputs.move(c,'new')
            if 'wal_sample' in c:c['wal_sample']('before-move')
            c['installer']=lambda:'postgresql://postgres:'+pw+'@127.0.0.1:5432/saintvision'
            dst=targets['new']['bundle']
            shutil.copytree(targets['old']['bundle'],dst)
            require(pin(dst/'manifest.json')==c['backup68'],'PC3 manifest')
            require(c['prepare188a'](c) is True,'188a')
        else:raise ValueError('transition')
        return True
    c['move_target']=link.move74(c['move_blocks'][:12],targets,perform,observe,transition)
    import bridge
    follow_inputs.move(c,'close-new')
    bridge.moved(c)
    if 'wal_sample' in c:c['wal_sample']('after-move')
    with c['connect']['new']() as db:
        require(db.execute('select rolname from pg_roles where rolcanlogin').fetchall()==[('postgres',)],'imported login')
    block(c,'233',dict(ENV=c['env_file']),'NEW_LOGINS_READY sv_runtime sv_business')
    require(c['snapshot_after_233'](c) is True,'snapshot')
    c['new_folders']=one(block(c,'234',{},'WORKSPACE_FOLDERS_READY'),'NEW_FOLDERS_SHA')
    new=approve(c,'new')
    live=job.check_live(c,'0074_device_withdrawal')
    require(live[0]==new['system']!=approved_old['system'] and live[2]==str(new['databases']['saintvision'][0]),'approved DB')
    c['move_live']=live
    return c
def upgrade(c):
    safe(c)
    s=json.loads((c['private']/'s3/approved').read_bytes())
    live=c['move_live']
    manifest=c['frozen_manifest']
    require(c['targets']['new']['space_pin']==c['space_pin']==pin(c['targets']['new']['space_record']),'new approval')
    fields=dict(c['candidate_fields'],OLD_RUNS_PIN=c['old_runs_pin'],SCREEN_KEY_PIN=c['screen_key_pin'],LISTEN_PIN=c['listen_pin'])
    require(set(s)==set("MOVE_TENANT TEMP_OPERATION INSTALL_PIN TEMP_PIN HISTORY_FILE HISTORY_PIN CP_FILE CP_PIN CP_SECONDS INSTALL_SECONDS CP_COUNT".split()),'S3 approval fields')
    fields.update(s)
    fields.update(NEW_ENV=c['env_file'],DIR=c['config_dir'],RECEIPT=c['receipt'],REPO=c['repo'],PYTHON_BIN=c['python'],APPROVED_SHA=c['product'],SPACE='replace',FROZEN_DIR=manifest.parent,FROZEN_PIN=c['frozen_pin'],OLD_API=c['old_api'],OLD_API_PIN=c['old_api_pin'],OLD_FOLDERS_SHA=c['old_folders'],NEW_FOLDERS_SHA=c['new_folders'],SPACE_RECORD=c['targets']['new']['space_record'],SPACE_PIN=c['space_pin'],MOVE_SYSTEM=live[0],MOVE_OID=live[2])
    saved=dict(system=live[0],database=live[1],oid=live[2],statsReset=live[3].isoformat(),volume=live[5],epoch=c['epoch'],tenant=c['tenant'],installation=s['INSTALL_PIN'],temporary=s['TEMP_PIN'],history=s['HISTORY_PIN'],cp=s['CP_PIN'],frozen=c['frozen_pin'])
    card=c['private']/'candidate.card'
    from s1_s4 import paste
    values={k:fields[k] for k in re.findall(r"^([A-Z_0-9]+)='<",c["parts"]["296",1],re.M) if k!="ENV_PIN"}
    values["ENV_PIN"]=pin(c["env_file"])
    fields=dict(sorted(fields.items()))
    for _ in range(2):
        out=paste(c,"pc3","296",values,"CARD_READY ",t1=True,steps=[("MAKE 입력: ","MAKE")])
        require("CARD_READY "+str(card)+" "+pin(card) in out,"card digest")
    c.update(fields=fields,installation_pin=s['INSTALL_PIN'],cp_cert=Path(s['CP_FILE']),candidate_card=card)
    prefix,approved=job.upgrade_bound(c,saved,c['move_blocks'][8:12],c['kit'],card,manifest,c['pc4_result'],fields)
    c.update(prefix=prefix,approved=approved)
    log(c,'BOUND_91_OK')
    return prefix,approved
def rollback(c):
    safe(c)
    require(not c.get('start_attempted') and job.check_live(c)==c['move_live'],'rollback boundary')
    for name in ('postgres','minio'):
        cid=c['data_facts'][name]['container']
        docker('update','--restart=no',cid);docker('stop',cid)
        require(docker('inspect','-f','{{.State.Running}}',cid)=='false','stop data')
    block(c,'230',dict(c['old_args'],STEP='back',PIN='none'),'OLD_STACK_RESTORED',True)
    import move68 as m
    from unittest.mock import patch
    old=c['targets']['old']
    with patch.dict(os.environ,PGSERVICE='move',PGSERVICEFILE=str(old['service']),PGPASSFILE=str(old['pass'])), c['connect']['old']() as db:
        db.execute('set transaction isolation level repeatable read read only')
        m.settings(db)
        m.match(m.baseline(db,json.loads(Path(c['ref']).read_bytes()),True),json.loads((old['bundle']/'manifest.json').read_bytes())['data'],'original')
    log(c,'ORIGINAL_68_RESTARTED',round(time.monotonic()-c['db_started'],2))
def preopen(c,b):
    from s1_s4 import paste
    args={k:b[k] for k in ('ENV','CP_PIN')}
    require(args==dict(ENV=c['env_file'],CP_PIN=c['fields']['CP_PIN']),'changed 232 inputs')
    text=paste(c,'pc3','269',args,'SERVER_CERT_48H_OK',t1=True)
    lines=text.splitlines()
    ends=re.findall(r'(?m)^서버 인증서 끝 (20[0-9T:Z-]+) 남은 시간 ([0-9]+[.][0-9])$',text)
    require(len(ends)==2 and ends[0][0]==ends[1][0] and all(float(h)>=48 for _,h in ends)
        and [x for x in lines if x.startswith(('SERVER_CERT_','종료 코드'))]==['SERVER_CERT_48H_OK','종료 코드 0'],'certificate result')
    require(c['wal_compare'](opening=True) is True,'open capacity')

def start(c):
    safe(c)
    require(job.check_live(c)==c['move_live'],'first start identity')
    job.verify_files(*c['approved'][1:])
    b=dict(c['config_inputs'],OLD_API=c['old_api'],ENV=c['env_file'],ORIGIN=c['origin'],CERT=c['cp_cert'],CP_PIN=c['fields']['CP_PIN'],DIR=c['config_dir'])
    text=block(c,'232',b,'S4_CONFIG_READY')
    require('NEW_CONFIG_FILES' in text and c['receipt193'](c) is True,'config or receipt')
    if 'negative' in c:c['negative'](c)
    preopen(c,b)
    c['start_attempted']=True
    phase(c,10,'API_ONLY_CONFIRMED')
    healthy('control-plane')
    absent('worker','observer')
    c['api_start']=stamp('control-plane')
    c['api_container']=c['api_start'].split()[0]
    require(job.check_live(c)==c['move_live'],'api identity')
    job.verify_files(*c['approved'][1:])
    c.update(start_worker=start_worker,start_observer=start_observer)
    log(c,'API_ONLY_91',round(time.monotonic()-c['db_started'],2))
    return c['approved']

def stamp(role):
    return docker('inspect','-f','{{.Id}} {{.State.StartedAt}}','saintvision-'+role)
def absent(*roles):
    for role in roles:
        require(not docker('ps','-aq','--filter','name=^/saintvision-'+role+'$'),'unexpected '+role)
def healthy(role):
    for _ in range(90):
        if docker('inspect','-f','{{.State.Running}} {{.RestartCount}}','saintvision-'+role)=='true 0' and (role=='worker' or docker('inspect','-f','{{.State.Health.Status}}','saintvision-'+role)=='healthy'):return
        time.sleep(1)
    raise ValueError('health '+role)
def phase(c,i,key):
    safe(c)
    require(job.check_live(c)==c['move_live'],'service DB')
    job.verify_files(*c['approved'][1:])
    from installation_access import session
    with session(c):rc,out=c['run'](c['prefix']+c['move_blocks'][i],'')
    require(rc==0 and key in out and 'REPLACE_OK' in out,'229d '+key)
    log(c,key)
def start_worker(c):
    require(c['kill_202'] is True and stamp('control-plane')==c['api_start'],'API or 202')
    absent('worker','observer')
    healthy('control-plane')
    require(c['check_pending'](c) is True,'158 worker')
    phase(c,12,'WORKER_CONFIRMED')
    healthy('worker')
    absent('observer')
    c['worker_start']=stamp('worker')
    return stamp('control-plane')==c['api_start']
def start_observer(c):
    require(stamp('control-plane')==c['api_start'] and stamp('worker')==c['worker_start'],'writers changed')
    absent('observer')
    phase(c,13,'OBSERVER_CONFIRMED')
    for name in ('control-plane','worker','observer'):healthy(name)
    phase(c,11,'CANDIDATE_VERIFIED')
    require(stamp('control-plane')==c['api_start'] and stamp('worker')==c['worker_start'],'writer restart')
    log(c,'READY_91',round(time.monotonic()-c['db_started'],2))
    return True
