"""Only on a disposable hosted system. This is a product behavior probe, not a release route."""
import os,time,uuid,psycopg
from db_stages import block,job,docker,safe
import single_operator_db as lab

def probe(c,record,log,receipt,test_signer,kid):
    safe(c)
    cfg=dict(c['config_inputs'],OLD_API=c['old_api'],ENV=c['env_file'],ORIGIN=c['origin'],CERT=c['cp_cert'],CP_PIN=c['fields']['CP_PIN'],DIR=c['config_dir'])
    block(c,'232',cfg,'S4_CONFIG_READY')
    def quiet():
        for n in ('worker','observer','web'):
            assert not docker('ps','-aq','--filter','name=^/saintvision-'+n+'$')
        assert job.check_live(c)==c['move_live']
        with c['connect']['new']() as db:
            for name,where in [('nodes',"status is distinct from 'offline'"),('resource_leases','released_at is null'),('tool_claims','true'),('run_attempts','true'),('execution_sessions',"node_state<>'stopped'")]:
                assert not db.execute('select 1 from inv.'+name+' where '+where).fetchone()
            assert not db.execute('select 1 from public.workspace_edit_locks where released_at is null').fetchone()
    quiet()
    compose=['compose','--project-name',c['data_inputs']['PROJECT'],'-f','docker-compose.prod.yml','up','--no-deps','-d','--no-build','--pull','never']
    receipt(c)
    from db_stages import cmd
    import sys,subprocess
    approval=[sys.executable,'tools/recover_pc3_data.py','--approve','up']
    cmd(*approval)
    before=record()
    docker(*compose,'control-plane')
    for _ in range(75):
        if docker('inspect','-f','{{.State.Health.Status}}','saintvision-control-plane')=='healthy':break
        time.sleep(1)
    else:raise AssertionError('api')
    quiet()
    from access_trial import exercise
    exercise(c,test_signer,kid,log)
    time.sleep(20)
    after=record()
    log('API_ONLY_TABLE_DELTA',sorted(k for k in before[2] if before[2][k]!=after[2][k]))
    assert before==after
    log('API_ONLY_QUIET_OK')
    t=c['tenant']
    with c['connect']['new']() as db:
        assert db.execute('select kill_switch,approval_mode from inv.tenant_controls').fetchall()==[(False,'independent-two')]
        try:
            with db.transaction():
                # Product test fixtures for closure and login only. No human authentication claimed.
                assert lab.enable_single(db,t,'oidc:'+'1'*64,str(uuid.uuid4()))==1
        except psycopg.Error as exc:
            log('MODE_STOP',exc.sqlstate)
            assert os.environ['CASE']=='live' and exc.sqlstate=='SA084' and 'unused approvals are still open' in str(exc)
            assert db.execute('select kill_switch,approval_mode from inv.tenant_controls').fetchall()==[(False,'independent-two')]
            quiet()
            assert record()[5]==before[5]
            log('LIVE_APPROVAL_REFUSED')
            return False
    assert os.environ['CASE']=='normal'
    quiet()
    api=docker('inspect','-f','{{.Id}}','saintvision-control-plane')
    docker('stop','saintvision-control-plane')
    docker('restart','saintvision-minio')
    try:cmd(*approval)
    except subprocess.CalledProcessError:
        log('STALE_RECEIPT_REFUSED')
    else:raise AssertionError('stale receipt')
    quiet()
    assert record()[5]==before[5]
    renewed=c['private']/'renewed';renewed.mkdir()
    os.environ['PRIVATE']=str(renewed)
    c['receipt']=renewed/'receipt.json'
    os.environ['INV_RELEASE_BACKUP_RECEIPT']=str(c['receipt'])
    receipt(c)
    cmd(*approval)
    docker('start',api)
    for _ in range(75):
        if docker('inspect','-f','{{.State.Health.Status}}',api)=='healthy':break
        time.sleep(1)
    else:raise AssertionError('resume')
    quiet()
    log('LAB_SAME_API_RESUMED')
    with c['connect']['new']() as db:
        lab.tenant_scope(db,t)
        v=db.execute('select version from inv.tenant_controls').fetchone()[0]
        assert db.execute("select inv.close_admission(%s,'synthetic cutover',session_user::text)",(t,)).fetchone()==(v+1,)
    with c['connect']['new']() as db:
        assert db.execute("select kill_switch,version,approval_mode from inv.tenant_controls").fetchall()==[(True,v+1,'single-operator')]
        assert db.execute('select gate_version from inv.admission_closures').fetchall()==[(v+1,)]
    quiet()
    gate=record()
    assert before[5]==gate[5] and before[0]==gate[0]
    log('CLOSED_BEFORE_WORKER')
    docker(*compose,'worker')
    for _ in range(100):
        with c['connect']['new']() as db:
            if db.execute("select count(*) from inv.runs where state='cancelled'").fetchone()==(4,):break
        time.sleep(1)
    log('WORKER_OBSERVED')
    return gate
