"""Partial CI only. Synthetic login, old apps, S3 evidence, object credentials and release receipt."""
import os,json,sys,time,secrets,re,shutil,traceback,subprocess as sp
from pathlib import Path
from uuid import uuid4
import jwt,psycopg
from cryptography.hazmat.primitives.asymmetric import ed25519,rsa
from cryptography.hazmat.primitives.serialization import Encoding,PrivateFormat,NoEncryption
from db_stages import prepare68,move,upgrade,start,rollback,cmd,docker,write,pin,fill,job,link
from term_db import Terminal
import replace_guard as guard
kit=Path(__file__).parent
p=Path('/root/continuous')
repo=Path.cwd()
logfile=os.fdopen(os.dup(3),'w')
def log(*v):print(*v,file=logfile,flush=True)
def shell(body,answer='',sure=False):
    with Terminal(cwd=str(repo)) as term:
        rc,out,n=term.paste(body,target=os.uname().nodename if sure else None,confirm=answer.strip() or None,limit=330)
    assert n==int(sure or bool(answer))
    if rc:
        hints=re.findall(r'(?:MOVE_STOP [\w ]+|STOP [a-zA-Z0-9_ ]+|event not found|line [0-9]+|[A-Za-z]+Error|not found|중단: [가-힣 ]+|Permission denied|No such file|Traceback|refused|FATAL)',out)
        log('REFUSAL',rc,re.findall(r'column reference|does not exist|ambiguous|operator is not unique|database system is starting up|could not connect|syntax error|no such table|could not translate|connection failed|fatal:|invalid reference|invalid input|authentication failed|not permitted|not running',out,re.I)[-5:],[h[:55] for h in hints[-5:]],re.findall(r'(?m)^(?:중단: [가-힣 A-Za-z]{1,48}|종료 코드 [0-9]+|[A-Za-z0-9_]+_OK|[a-zA-Z]+Error)',out)[-6:])
    return rc,out
def copy(src,f,dst,g,sha):
    assert src=='pc3' and dst=='pc4' and not g.exists() and pin(f)==sha
    shutil.copyfile(f,g);assert pin(g)==sha
    return True
def snapshot(c):
    assert job.check_live(c,'0074_device_withdrawal')
    with c['connect']['new']() as conn:
        assert sorted(conn.execute('select rolname from pg_roles where rolcanlogin').fetchall())==[('postgres',),('sv_business',),('sv_runtime',)]
    return True
def receipt(c):
    write(c['receipt'],json.dumps(dict(schemaVersion='role-release-backup:1',status='completed',workspaceData={},sourceSha=c['product'],database='saintvision',postgresVolume=c['db_volume'],minioVolume=c['data_inputs']['MINIO_VOLUME'])))
    cmd('bash','tests/pc3_frozen_copy.sh')
    return True
def negatives(c):
    body=c['prefix']+c['move_blocks'][10]
    def reject(label):
        rc,text=shell(body)
        assert rc and 'STOP replace' in text and 'CANDIDATE_UP_CONFIRMED' not in text
        log('REFUSED',label)
    file=Path('/var/lib/saintvision/working/extra')
    write(file,'test')
    reject('file');file.unlink()
    path=c['config_dir']/'api.json'
    raw=path.read_bytes()
    path.write_text(json.dumps(dict(json.loads(raw),workspace={'nodeId':'old'})))
    reject('workspace');path.write_bytes(raw)
    with c['connect']['new']() as db:
        db.execute("insert into public.workspaces(tenant_id,project_id,workspace_id,name,status,created_by_user_id) select tenant_id,project_id,%s,'extra','ready',created_by_user_id from public.workspaces limit 1",('wsp_'+'9'*26,))
        try:guard.checked(db,c['private']/'space.json',c['space_pin'])
        except ValueError:pass
        else:raise AssertionError('extra')
        db.rollback()
    log('REFUSED','additional-row-rolled-back')
def statistics(c):
    raw=(kit/'stats.bash').read_text()
    base=c['db_blocks']['T0']+'\n'+fill(c['db_blocks']['T1'],dict(REPO=repo,PRIVATE=p,APPROVED_SHA=c['product']))+'\n'
    text=fill(raw,dict(CONTAINER='saintvision-postgres'))
    live=c['move_live']
    def identity():
        x=job.check_live(c,'0074_device_withdrawal')
        assert x==live
        return dict(system=x[0],oid=x[2],volume=x[5],statsReset=x[3].strftime('%Y-%m-%dT%H:%M:%SZ'))
    first=identity();rc,out=shell(base+text)
    link.validate_shutdown(rc,out,'213',first,identity())
    log('ORIGINAL_24H_REFUSED')
    assert text.count('if hours < 24:')==1
    with c['connect']['new']() as db:age=db.execute('select extract(epoch from clock_timestamp()-stats_reset) from pg_stat_wal').fetchone()[0]
    time.sleep(max(0,61-float(age)))
    rc,out=shell(base+text.replace('if hours < 24:','if hours < 60 / 3600:'))
    assert rc==0 and 'WAL_STATS_OK' in out and first==identity()
    log('TRIAL_60S_OK')
def main():
    assert os.environ['RUNNER_ENVIRONMENT']=='github-hosted' and os.geteuid()==0 and os.environ['GITHUB_REF']=='refs/heads/ci/codex/solo-transition'
    os.umask(0o077);p.mkdir()
    env=os.environ
    def image(tag):return docker('image','inspect','-f','{{.Id}}',tag)
    pg=image('postgres:16-alpine')
    source='postgres@'+(Path(env['CLIENT'])/'tests/public_pg_pin').read_text().strip()
    login=docker('run','-d','--name','trial-login','--network','none','--entrypoint','sleep',source,'infinity')
    project='pc3fixture'
    store=env.get('MINIO_IMAGE') or 'docker.io/coollabsio/minio@sha256:72b4794d7faa001823364f8ee239717141327fc450a3264414f573a6abf3c629'
    digests=json.loads(docker('image','inspect','-f','{{json .RepoDigests}}',store))
    if store not in digests:store=store.removeprefix('docker.io/')
    assert store in digests
    c=dict(product=env['PRODUCT'],private=p,repo=repo,kit=kit,ref=Path('/root/approved-ref.json'),legacy_repo=Path(env['OLD']),python=Path('/opt/saintvision/venv/bin/python'),tenant=str(uuid4()),epoch=str(uuid4()),source_image=source,login_id=login,db_log=log,run=shell,sure_run=lambda body:shell(body,sure=True),channels={'pc3':shell,'pc4':shell},copy=copy,origin='https://portal.sv.lan',issuer='https://synthetic-idp.invalid/realm',trust=Path('/etc/saintvision/node-transition-approval'),db_blocks=json.loads((kit/'db_blocks.json').read_bytes()),move_blocks=json.loads((kit/'blocks.json').read_bytes()),snapshot_after_233=snapshot,prepare188a=lambda c:True,receipt193=receipt,negative=negatives,config_dir=p/'config',receipt=p/'receipt.json')
    c['data_inputs']=dict(PROJECT=project,PG_IMAGE_ID=pg,MINIO_IMAGE=store,NGINX_IMAGE_ID=image(env['NGINX_IMAGE']),PG_VOLUME='trial_pg',MINIO_VOLUME='trial_store',API_VOLUME='trial_api',WORKER_VOLUME='trial_worker')
    prepare68(c)
    with c['connect']['old']() as db:
        for i in range(1,4):
            db.execute("insert into inv.runs(tenant_id,project_id,run_id) select tenant_id,project_id,%s from inv.workspace_starts",('run_'+str(i)*26,))
        for state in ('validated','planned','awaiting_approval'):
            db.execute("update inv.runs set state=%s,version=version+1 where run_id in (select run_id from inv.workspace_starts)",(state,))
        ago='-1 hour' if env['CASE']=='normal' else '2 hours'
        aid='apr_'+'3'*26
        db.execute("insert into inv.approval_requests(tenant_id,project_id,run_id,approval_id,requester_id,action_digest,policy_decision_id,policy_version,recovery_epoch,bound_run_version,required_approvals,expires_at,created_at) select tenant_id,project_id,run_id,%s,requester_id,%s,'synthetic','trial',recovery_epoch,4,2,clock_timestamp()+%s::interval,clock_timestamp()-interval '3 hours' from inv.workspace_starts",(aid,'f'*64,ago))
        db.execute("insert into inv.approval_audit(tenant_id,approval_id,event_id,actor_id,phase,record) select tenant_id,approval_id,gen_random_uuid(),requester_id,'requested','{}' from inv.approval_requests")
        assert db.execute("select status,recovery_epoch::text from inv.nodes").fetchall()==[("offline",c["epoch"])]
        assert db.execute("select p.state,r.state from public.runs p join inv.runs r using(tenant_id,run_id)").fetchall()==[('draft','awaiting_approval')]
        log('FALSE_FOUR_LINKED')
        assert dict(db.execute('select state,count(*) from inv.runs group by state').fetchall())=={'draft':3,'awaiting_approval':1}
    import move68 as m
    from unittest.mock import patch
    old=c['targets']['old']
    with patch.dict(os.environ,PGSERVICE='move',PGSERVICEFILE=str(old['service']),PGPASSFILE=str(old['pass'])), c['connect']['old']() as db:
        db.execute('set transaction isolation level repeatable read read only')
        m.settings(db)
        native=json.loads(c['ref'].read_bytes())['native']
        current=m.ref(db,True)
        log('REFERENCE_COMPARE',m.pin(native['schema'])==m.pin(current['schema']),[k for k,v in native['shape'].items() if m.pin(v)!=m.pin(current['shape'][k])])
    move(c)
    env.update(dict(x.split('=',1) for x in c['env_file'].read_text().splitlines()))
    env.update(PRIVATE=str(p),FIXTURE_TENANT=c['tenant'],INV_MIGRATION_DSN=c['installer']().replace('postgresql:','postgresql+psycopg:'),INV_RELEASE_BACKUP_RECEIPT=str(c['receipt']),INV_RELEASE_SOURCE_SHA=c['product'],INV_RELEASE_EXECUTE='1',INV_RELEASE_APPROVED_SHA=c['product'])
    statistics(c)
    sp.run([sys.executable,'-B',kit/'real_s3.py'],pass_fds=(3,),check=True)
    cmd('docker','compose','--project-name',project,'-f','docker-compose.prod.yml','build','control-plane','worker','observer')
    entries={};ids={}
    for name in ('postgres','minio','control-plane','worker','observer'):
        tag={'postgres':'postgres:16-alpine','minio':store}.get(name,project+'-'+name)
        item=entries[name]=dict(container='saintvision-'+name,imageId=image(tag))
        if name=='minio':item.update(external=True,repoDigest=store)
        if name not in ('postgres','minio'):ids[name.upper().replace('-','_')+'_ID']=item['imageId']
    manifest=Path('/root/c19-inputs/candidate/candidate.json')
    manifest.parent.mkdir(parents=True)
    write(manifest,json.dumps(dict(schemaVersion='role-release-inspection:1',sourceSha=c['product'],composeProject=project,alembicVersion='0091_single_operator_approval',controlEpoch=c['epoch'],services=entries,configFiles={'compose':dict(path=str(repo/'docker-compose.prod.yml'),sha256=pin(repo/'docker-compose.prod.yml'))})))
    write(p/'installer',env['INV_MIGRATION_DSN']);write(p/'audit',c['installer']())  # libpq form, unlike the SQLAlchemy MIGRATION_FILE
    c['candidate_fields']=dict(**ids,MANIFEST_SHA256=pin(manifest),CANDIDATE=manifest,ORIGIN=c['origin'],ISSUER=c['issuer'],MIGRATION_FILE=p/'installer',AUDIT_FILE=p/'audit')
    frozen=p/'frozen'
    tool=[sys.executable,'-B','tools/pc3_restore.py']
    answer=json.loads(cmd(*tool,'backup','--directory',frozen,'--revision','0074_device_withdrawal',env=dict(env,PGSERVICE='move',PGSERVICEFILE=str(c['service_file']),PGPASSFILE=str(c['pass_file']))))
    shutil.copytree(frozen,p/'proof')
    c.update(frozen_manifest=frozen/'manifest.json',frozen_pin=answer['transferSha256'],pc4_result=p/'independent.json')
    write(c['pc4_result'],cmd(*tool,'restore','--directory',p/'proof','--manifest-sha256',c['frozen_pin'],'--image',pg))
    log('FROZEN_RESTORED')
    # Refusal is mandatory. Testing an isolated API after a separate lab migration
    # cannot approve the field upgrade or replace its ready gate.
    try:upgrade(c)
    except ValueError as exc:
        assert str(exc)=='assignment state changed' and job.check_live(c,'0074_device_withdrawal')==c['move_live']
        import shlex
        raw=re.sub(r"'<[^'\n]+>'",lambda _:shlex.quote(str(c['candidate_card'])),c['move_blocks'][8])
        rc,out=shell('kit='+shlex.quote(str(kit))+'\n'+raw,'FROZEN_74_BACKUP_VERIFIED')
        assert rc and 'STOP replace ValueError' in out and 'PRE_MIGRATION_LIST_CONFIRMED' not in out
        log('FIELD_READY_REFUSED_74')
    else:raise AssertionError('open gate')
    cmd(sys.executable,'-m','alembic','upgrade','0091_single_operator_approval',env=dict(env,INV_MIGRATION_CHECK_ROLES='1'))
    assert job.check_live(c)==c['move_live']
    log('LAB_ONLY_91')
    key=ed25519.Ed25519PrivateKey.generate()
    (p/'product.pem').write_bytes(key.private_bytes(Encoding.PEM,PrivateFormat.PKCS8,NoEncryption()))
    test_signer=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    row=json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(test_signer.public_key()))
    row.update(kid=uuid4().hex,alg='RS256',use='sig');row.pop('key_ops',None)
    write(p/'jwks.json',json.dumps(dict(issuer=c['issuer'],expiresAt=int(time.time())+20000,keys=[row])))
    s3=p/'s3'
    from cryptography import x509
    issuer,root=x509.load_pem_x509_certificates((s3/'public/chain.pem').read_bytes())
    issuer.verify_directly_issued_by(root)
    write(p/'root.pem',root.public_bytes(Encoding.PEM).decode())
    c['config_inputs']=dict(IMAGE=ids['CONTROL_PLANE_ID'],POLICY='trial-1',PROFILE=json.loads((repo/'deploy/release/training-profile.example.json').read_bytes())['version'],STORE='local',STORE_KEY='none',CA=p/'root.pem',KEY=s3/'CP/control-key.pem',PRODUCT=p/'product.pem',JWKS=p/'jwks.json')
    def record():
        with c['connect']['new']() as db:
            from psycopg import sql
            from collections import Counter
            db.execute('set transaction isolation level repeatable read read only')
            rows=guard.inspect(db)
            snaps={};columns={}
            runs={r['run_id']:r for r, in db.execute('select to_jsonb(r) from inv.runs r')}
            reasons={i for i, in db.execute("select run_id from inv.evidence where envelope->>'actorId'='containment-reconciler:v1' and envelope->>'action'='before-execution.kill-switch' and envelope->>'result'='denied'")}
            for ns,t in db.execute("select schemaname,tablename from pg_tables where schemaname not in ('pg_catalog','information_schema') order by 1,2").fetchall():
                q=sql.SQL("select sha256(convert_to(row_to_json(x)::text,'UTF8')) from only {} x").format(sql.Identifier(ns,t))
                snaps[ns+'.'+t]=Counter(h for h, in db.execute(q))
                col=sql.SQL("select e.k,sha256(convert_to(e.v::text,'UTF8')) from only {} x cross join lateral jsonb_each(to_jsonb(x)) e(k,v)").format(sql.Identifier(ns,t))
                columns[ns+'.'+t]=Counter(db.execute(col))
            events=db.execute("select run_id,event_type,payload->>'reason' from inv.outbox").fetchall()
            run=db.execute('select r.run_id,r.state,r.attempt,r.version from inv.runs r join inv.workspace_starts w using(tenant_id,project_id,run_id)').fetchall()
            assert len(run)==1
            ordered=db.execute("select run_id,sequence,event_type,payload->>'reason' from inv.outbox").fetchall()
            return rows,run[0],snaps,events,columns,runs,reasons,ordered
    before=record()
    from api_probe import probe
    before=probe(c,record,log,receipt,test_signer,row['kid'])
    if before is False:return
    after=record()
    live=job.check_live(c)
    for tab,old in before[2].items():
        new=after[2][tab]
        if old!=new:
            a,b=before[4][tab],after[4][tab]
            log("TABLE_DIFF",tab,"removed",sum((old-new).values()),"added",sum((new-old).values()),"columns",sorted({name for name,_ in (a-b)+(b-a)}))
    assert set(before[5])==set(after[5]) and len(before[5])==4
    for rid,r in before[5].items():
        cur=after[5][rid]
        keys=sorted(k for k,v in r.items() if v!=cur[k])
        ev=(rid,'inv.containment.run_cancelled','kill_switch')
        log('RUN_DIFF',r['state'],cur['state'],keys,'new_kill_event',ev in after[3] and ev not in before[3],'new_decision',rid in after[6]-before[6],'start_linked',rid==before[1][0])
    log("WORKSPACE_ROWS_EQUAL",before[0]==after[0])
    log("START_RUN_EQUAL",before[1]==after[1],"state",before[1][1],after[1][1],"attempt_equal",before[1][2]==after[1][2],"version_delta",after[1][3]-before[1][3])
    log("DB_IDENTITY_EQUAL",live==c['move_live'])
    log("KILL_EVENT",sum(e==(before[1][0],"inv.containment.run_cancelled","kill_switch") and e not in before[3] for e in after[3]))
    assert before[0]==after[0]==json.loads((p/'space.json').read_bytes())
    assert live==c['move_live']
    assert after[1][2]==0 and before[5].keys()==after[5].keys()
    for rid,r in before[5].items():
        cur=after[5][rid]
        assert cur['state']=='cancelled' and cur['version']==r['version']+1 and cur['attempt']==r['attempt']==0
        assert set(k for k in r if r[k]!=cur[k])=={'state','version','updated_at','event_sequence'}
        seq=r['event_sequence']
        assert cur['event_sequence']==seq+2 and cur['updated_at']>r['updated_at']
        assert (rid,seq+1,'inv.run.state_changed',None) in after[7]
        assert (rid,seq+2,'inv.containment.run_cancelled','kill_switch') in after[7]
        assert rid in after[6]-before[6]
        for ev in [(rid,'inv.containment.run_cancelled','kill_switch'),(rid,'inv.run.state_changed',None)]:
            assert after[3].count(ev)-before[3].count(ev)==1
    for table in ('public.runs','inv.approval_requests','inv.approval_audit','inv.run_attempts','inv.tool_claims'):
        assert before[2][table]==after[2][table]
    for service in ('control-plane','worker'):
        assert docker('inspect','-f','{{.State.Running}} {{.RestartCount}}','saintvision-'+service)=='true 0'
    assert after[6]-before[6]==set(before[5])
    assert set(after[2])==set(before[2])
    for table,old in before[2].items():
        if table=='inv.runs':continue
        new=after[2][table]
        assert not (old-new) and sum((new-old).values())=={'inv.evidence':4,'inv.outbox':8}.get(table,0)
    log('FOUR_EXACT_CANCELLATIONS')
if __name__=='__main__':
    try:main()
    except BaseException as e:
        log('FAIL',type(e).__name__,[(Path(x.filename).name,x.lineno) for x in traceback.extract_tb(e.__traceback__)[-7:]])
        if isinstance(e,sp.CalledProcessError):
            log('COMMAND_EXIT',e.returncode,Path(str(e.cmd[0])).name,re.findall(r'[A-Za-z.]+(?:Error|Exception)|FATAL|permission denied|not found|unknown option|refused|already exists|not set|No such file',str(e.stderr))[-5:])
        raise
