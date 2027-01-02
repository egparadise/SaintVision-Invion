import sys, os, subprocess as sp, inspect, tempfile, json, time, traceback
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
def fail(kind, value, tb):
    with open(os.environ['METRICS'],'a') as out:
        print('0.00',kind.__name__,[(Path(f.filename).name,f.lineno) for f in traceback.extract_tb(tb)[-6:]],file=out)
sys.excepthook=fail
import pg_founding_handover as h
from psycopg.conninfo import make_conninfo
import psycopg, pc3_restore as pc
from pg_full_schema import upgrade

start = time.monotonic()
def log(*items):
    with open(os.environ["METRICS"],"a") as f: print(round(time.monotonic()-start,2),*items,file=f)

def run(*args, env=None, reject=False):
    p=sp.run(args,env=env,capture_output=True,text=True)
    if reject:
        assert p.returncode
        return
    if p.returncode:
        import re
        log('failed',Path(args[0]).name,p.returncode,re.findall(r'Stopped: \w+ \w+:\d+|ERROR:  \w+|stage mismatch|inventory mismatch|line \d+|[+]+ test\b',p.stderr)[-4:])
        if args[0]=='bash':
            lines=[x for x in p.stderr.splitlines() if x.startswith('+ ')]
            log('last commands', [x.split()[1][:12] for x in lines[-9:] if len(x.split())>1 and x.split()[1] in ['test','docker','printf','jq','grep','exit','echo','case','cleanup_stage']])
        raise RuntimeError()
    return p.stdout

def put(path,data):
    with path.open('wb' if path.name.startswith('terminal-') else 'xb') as f: f.write(data)

def main(root):
    assert os.environ['RUNNER_ENVIRONMENT']=='github-hosted' and os.getuid()==0
    os.umask(0o077)
    blank=root/'card'
    put(blank,b"APPROVED_SHA=''\n")
    for phase in ('pins','ready','upgrade','start','verify'):
        run('bash','tests/01b-step.sh',phase,blank,reject=True)
    log('empty card refused')
    # Reuse the existing disposable fixture setup and interactive terminal driver.
    src=inspect.getsource(h.test_read_only_to_founding_first_renewal)
    setup=src[src.index('    dsn ='):src.index('        exercise(')]
    import textwrap
    env=dict(vars(h))
    exec(textwrap.dedent(setup),env)
    db=env['installer']
    tenant,epoch=str(uuid4()),env['epoch']
    with psycopg.connect(db) as c:
        c.execute("INSERT INTO inv.tenants VALUES(%s,'fixture')",(tenant,))
        for n in '123':
            c.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch) VALUES(%s,%s,'offline',%s)",(tenant,'nod_'+n*26,epoch))
    state=root/'state'
    state.mkdir()
    live=state/'admin.dsn'
    put(live,(env['reader']+'\n').encode())
    src=inspect.getsource(h.Handover.block).replace('else "none",\n            SERVICE=', 'else self.after if step=="restore" else "none",\n            SERVICE=').replace('if installer else []','if installer or step=="restore" else []').replace('{"install":','{"restore":"ADMIN_DSN_RESTORED","install":')
    exec(textwrap.dedent(src),env)
    class Driver(h.Handover):
        block=env['block']
    a=Driver(SimpleNamespace(tmp=root,tenant=tenant,epoch=epoch,owner=db,put=put),SimpleNamespace(dsn=live))
    image=run('docker','inspect','--format','{{.Image}}',os.environ['TRIAL_CONTAINER']).strip()
    pg=dict(os.environ,PGSERVICE='trial',PGSERVICEFILE=str(a.service),PGPASSFILE=str(a.password))
    old='0074_device_withdrawal'
    def backup(tag,rev,*opts):
        loc=root/tag
        cmd=[sys.executable,'tools/pc3_restore.py']
        b=json.loads(run(*cmd,'backup','--directory',loc,'--revision',rev,*opts,env=pg))
        pin=b['transferSha256']
        assert pin==h.sha(loc/'manifest.json')
        log(tag,'backup')
        out=run(*cmd,'restore','--directory',loc,'--image',image,'--manifest-sha256',pin,*opts)
        result=json.loads(out)
        assert result['contentMatched'] and result['pinConfirmed'] and result['removed']
        put(root/(tag+'.json'),out.encode())
        log(tag,'verified')
        return pin
    log('fixture')
    pin=backup('original',old)
    opts=dict(pg,PG_CONTAINER=os.environ['TRIAL_CONTAINER'],TARGET_DB=a.name,BACKUP_DIR=str(root/'original'),VERIFIED_RESULT=str(root/'original.json'),EXPECTED_MANIFEST_SHA256=pin,EXPECTED_RECOVERY_EPOCH=epoch,REPO=os.getcwd(),PYTHON_BIN=sys.executable,STOP_CONFIRMED='yes',PC2_SEAL_STATUS='confirmed-open',PRESERVE_SUFFIX='trial')
    import hashlib,signal
    proof = root/'swap.json'
    opts.update(SWAP_PROOF=str(proof),PROOF_TOOL_SHA256=hashlib.sha256(Path("tests/01b-proof.py").read_bytes()).hexdigest())
    def crash():
        run("docker","kill","--signal=KILL",os.environ["TRIAL_CONTAINER"])
        run("docker","start",os.environ["TRIAL_CONTAINER"])
        for _ in range(90):
            try:
                with psycopg.connect(db,connect_timeout=2) as c:
                    c.execute("SELECT 1")
                return
            except psycopg.Error:
                time.sleep(1)
        raise AssertionError("database did not recover")
    def cut(command):
        # Bash observes a command boundary; the restore source and its SQL are unchanged.
        shell = """trap 'if [[ "$BASH_COMMAND" == "$CUT" ]]; then kill -KILL "$BASHPID"; fi' DEBUG
set -T
source "$0" """
        cp=sp.run(['bash','-c',shell,'tests/01b-restore.sh'],env=dict(opts,CUT=command),capture_output=True,timeout=150)
        if cp.returncode!=-signal.SIGKILL:
            log("cut failed",cp.returncode, "proof",proof.exists(), "stop",b"STOP:" in cp.stderr)
            raise AssertionError("not at cut")
        assert b"ROLLBACK_RESTORE_OK" not in cp.stdout
        opts["SWAP_PROOF_SHA256"]=hashlib.sha256(proof.read_bytes()).hexdigest()
        assert opts["SWAP_PROOF_SHA256"].encode() in cp.stdout
        crash()
    inspect_cmd=[sys.executable,"-I","-B","tests/01b-proof.py","inspect"]
    def check(rev):
        with psycopg.connect(db) as c:
            assert c.execute('select version_num from public.alembic_version').fetchall()==[(rev,)]
            assert c.execute('select count(*) from inv.nodes').fetchone()==(3,)
            if rev==old:
                m=json.loads((root/'original'/'manifest.json').read_bytes())
                assert pc.inventory(c)==m['inventory'] and pc.content_digest(c,m['inventory'])==m['contentSha256']
                assert pc.operational_settings(c)==m['operational'] and pc.db_acl(c)==m['databaseACL']
    check(old)
    cmd=['bash','-x','tests/01b-restore.sh']
    run(*cmd,env=dict(opts,PC2_SEAL_STATUS='closed'),reject=True)
    check(old)
    log('pre-migration abort and closed gate')
    from sqlalchemy.engine import URL
    params=h.conninfo_to_dict(db)
    murl=URL.create("postgresql+psycopg",username=params["user"],password=params["password"],host=params["host"],port=int(params["port"]),database=a.name)
    audit=dict(os.environ,INV_MIGRATION_DSN=murl.render_as_string(hide_password=False))
    run(sys.executable,'tools/check_migration_roles.py',env=audit)
    with psycopg.connect(db) as block:
        block.execute('LOCK TABLE public.alembic_version IN SHARE MODE')
        run(sys.executable,'-m','alembic','upgrade',h.HEAD,env=dict(audit,PGOPTIONS='-c lock_timeout=400ms',INV_MIGRATION_CHECK_ROLES='1'),reject=True)
    check(old)
    log('blocked migration left original content intact')
    block=psycopg.connect(db)
    block.execute('LOCK TABLE public.alembic_version IN SHARE MODE')
    proc=sp.Popen([sys.executable,'-m','alembic','upgrade',h.HEAD],env=dict(audit,INV_MIGRATION_CHECK_ROLES='1',PGAPPNAME='trial_01b_alembic'),stdout=sp.DEVNULL,stderr=sp.DEVNULL)
    for _ in range(300):
        with psycopg.connect(db) as probe:
            if probe.execute("SELECT 1 FROM pg_stat_activity WHERE datname=current_database() AND wait_event_type='Lock' AND pid<>pg_backend_pid() AND xact_start IS NOT NULL AND application_name='trial_01b_alembic' AND %s=ANY(pg_blocking_pids(pid))",(block.info.backend_pid,)).fetchone():
                break
        time.sleep(.1)
    else: raise AssertionError('no migration wait')
    crash()
    block.close()
    assert proc.wait(timeout=45)!=0
    check(old)
    log('MIGRATION_KILL_0074_VERIFIED')
    os.environ['INV_MIGRATION_CHECK_ROLES']='1'
    if os.environ['CASE']=='base':
        upgrade(db,h.HEAD)
        check(h.HEAD)
        log('upgrade')
        backup('base',h.HEAD,'--expect-renewal','no-ledger')
    else:
        a.install()
        check(h.HEAD)
        log('installed and switched')
        from saintvision.ids import new_id
        account=new_id("user")
        principal=str(uuid4())
        issuer="https://issuer.invalid/trial"
        conf=root/"api.json"
        put(conf,json.dumps(dict(business=True,identity=dict(tenant_id=tenant,issuer=issuer))).encode())
        provision=dict(os.environ,INV_PROVISION_DSN=db,INV_API_CONFIG=str(conf))
        command=[sys.executable,"tools/provision_account.py","--account-only","--tenant",tenant,"--user",account,"--issuer",issuer,"--sub","fixture"]
        unlinked=sp.run([*command,"--check"],env=provision,capture_output=True)
        assert unlinked.returncode==1 and json.loads(unlinked.stdout)["linked"] is False
        assert json.loads(run(*command,"--apply","--reason","fixture",env=provision))["linked"]
        for item in ('can_approve','can_contain','can_resume'):
            command=[sys.executable,"tools/provision_operator_grants.py","--tenant",tenant,"--user-id",account,"--person-id",principal,"--grant",item]
            plan=json.loads(run(*command,"--check",env=provision))
            assert plan['confirm'] and set(plan['after'])-set(plan['before'])=={item}
            assert json.loads(run(*command,"--apply","--reason","fixture","--confirm",plan['confirm'],env=provision))['applied']
            assert json.loads(run(*command,"--check",env=provision))['confirm'] is None
        log('provision verified')
        backup('extended',h.HEAD,'--expect-renewal','extended','--ledger-owner',a.role)
    with a.password.open("a") as stream:
        stream.write(a.password.read_text().replace(":"+a.name+":",":"+a.name+"_restore_stage_trial:"))
    run(*cmd,env=dict(opts,EXPECTED_RECOVERY_EPOCH=str(uuid4())),reject=True)
    check(h.HEAD)
    log('wrong epoch rejected after staging')
    if os.environ['CASE']=='base':
        cut('NEW_OID="$(jq -er .new "$SWAP_PROOF")"')
        status=sp.run(inspect_cmd,env=opts,capture_output=True)
        assert status.returncode==2 and b'STOP_STAGE_REMAINS' in status.stdout
        check(h.HEAD)
        log('STAGE_REMAINS_REFUSED')
        return
    cut('SWAPPED=1')
    check(old)
    run(*inspect_cmd,env=dict(opts,SWAP_PROOF_SHA256='0'*64),reject=True)
    run(*inspect_cmd,env=dict(opts,PC2_SEAL_STATUS='unknown'),reject=True)
    run(*inspect_cmd,env=dict(opts,EXPECTED_RECOVERY_EPOCH=str(uuid4())),reject=True)
    assert 'ROLLBACK_RESTORE_OBSERVED' in run(*inspect_cmd,env=opts)
    opts.pop('SWAP_PROOF_SHA256')
    assert 'FORWARD_ONLY' in run(*inspect_cmd,env=opts)
    log('PSQL_RETURNED_SHELL_ACK_LOST_RECONSTRUCTED')
    return
try:
    with tempfile.TemporaryDirectory(dir='/root') as root: main(Path(root))
except BaseException as exc:
    log(type(exc).__name__,[(Path(f.filename).name,f.lineno) for f in traceback.extract_tb(exc.__traceback__)[-6:]])
    raise

