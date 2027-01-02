"""Ephemeral CI fixture, never run with site data."""
import datetime as dt,gzip,hashlib,json,os,subprocess as sp,sys,time,uuid
from pathlib import Path
import psycopg
from psycopg.conninfo import conninfo_to_dict,make_conninfo
from saintvision.ids import new_id
sys.path.insert(0,str(Path('tools').resolve()))
import on_site_evidence as oe

def test_pitr(postgres,tmp_path):
    assert os.getenv('GITHUB_ACTIONS')=='true'
    dsn=postgres.owner
    db=conninfo_to_dict(dsn)['dbname']
    assert db.startswith('inv_test_')
    tenant=str(uuid.uuid4());user=new_id('user')
    def run(*cmd,inp=None,env=None):
        p=sp.run(cmd,input=inp,capture_output=True,env=env,timeout=240)
        if p.returncode:
            if cmd[0]=='sudo':print(p.stdout.decode()[:100])
            if cmd[0]==sys.executable:
                report=json.loads(p.stdout or b'{}')
                print(report.get('error','refused'),[k for k,v in report.items() if v is False])
            raise AssertionError('command failed '+str(p.returncode))
        return p.stdout
    def source(*args):return run('docker','exec','sv410src',*args)
    def snapshot(name):
        f=tmp_path/name
        run(sys.executable,'tools/on_site_evidence.py','snapshot','--dsn-env','SOURCE','--out',f,env=dict(os.environ,SOURCE=dsn))
        return json.loads(f.read_bytes())
    with psycopg.connect(dsn) as c:
        c.execute("INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES (%s,%s,'training')",(tenant,'fixture-'+tenant))
        c.execute("INSERT INTO public.users(user_id,tenant_id,external_subject,display_name) VALUES (%s,%s,%s,'operator')",(user,tenant,'test-'+tenant))
    import install_transition_guards as guards
    from psycopg import sql
    with psycopg.connect(dsn,autocommit=True) as c:
        c.execute("CREATE ROLE training_operator NOLOGIN NOINHERIT")
        c.execute(sql.SQL("GRANT CREATE ON DATABASE {} TO training_operator").format(sql.Identifier(db)))
        guards.install(c,'training_operator')
    print('TRANSITION_OK',flush=True)
    sys.path.insert(0,str(Path('proof410').resolve()))
    import watch410 as guard,sysconfig
    epoch=str(uuid.uuid4())
    with psycopg.connect(dsn) as c:
        c.execute("INSERT INTO inv.tenants(tenant_id,name) VALUES (%s,'training') ON CONFLICT DO NOTHING",(tenant,))
        node='nod_'+'0'*26
        c.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch) VALUES (%s,%s,'offline',%s)",(tenant,node,epoch))
        c.execute("INSERT INTO inv.node_channels(tenant_id,node_id,recovery_epoch,version,endpoint,certificate_sha256,certificate_not_after,enabled) VALUES (%s,%s,%s,1,'https://fixture.invalid',%s,now()+interval '1 day',true)",(tenant,node,epoch,'0'*64))
    def probes():
        with psycopg.connect(dsn) as c:return c.execute('SELECT count(*) FROM inv.node_probes').fetchone()[0]
    def grew(old):
        for _ in range(100):
            if probes()>old and guard.state(cid,oid)['Health']['Status']=='healthy':return
            time.sleep(.1)
        raise AssertionError('missing new probe')
    cid=run('docker','run','-d','--name','saintvision-observer','--network','host','--health-cmd',"python -c 'import os,time;assert time.time()-os.stat(\"/tmp/probe\").st_mtime<3'",'--health-interval','1s','-v',str(Path.cwd())+':/work:ro','-w','/work','-v',sysconfig.get_paths()['purelib']+':/deps:ro','-e','PYTHONPATH=/work/src:/work/services/control-plane/src:/deps','-e','FIXTURE','-e','EPOCH','-e','TRAINING','-e','DATABASE','python:3.12-bookworm','python','-B','proof410/probe410.py',env=dict(os.environ,FIXTURE=dsn,EPOCH=epoch,TRAINING=tenant,DATABASE=db)).decode().strip()
    oid=run('docker','inspect','-f','{{.Image}}',cid).decode().strip()
    grew(0)
    try:guard.quiet(cid,oid,dsn)
    except ValueError:pass
    else:raise AssertionError()
    print('ACTIVE_REFUSED',flush=True)
    guard.pause(cid,oid,dsn)
    try:raise InterruptedError()
    except InterruptedError:pass
    finally:
        old=probes();guard.resume(cid,oid);grew(old)
    print('INTERRUPT_RESUMED',flush=True)
    guard.pause(cid,oid,dsn)
    key=tmp_path/'key'
    run('age-keygen','-o',key)
    recipient=run('age-keygen','-y',key).decode().strip()
    def encrypt(data):return run('age','-r',recipient,inp=data)
    source('pg_basebackup','-U','postgres','-D','/tmp/b','-X','stream','-c','fast','--manifest-checksums=SHA256')
    base=tmp_path/'base.age'
    base.write_bytes(encrypt(source('tar','-cf','-','-C','/tmp/b','.')))
    sha=hashlib.sha256(base.read_bytes()).hexdigest()
    # Recent committed change, then the chosen recovery point, then one distinct CI-only change.
    with psycopg.connect(dsn) as c:c.execute("INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES (%s,%s,'before')",(str(uuid.uuid4()),'before-'+tenant))
    before=snapshot('before')
    with psycopg.connect(dsn) as c:goal=c.execute('SELECT clock_timestamp()').fetchone()[0]
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from saintvision.services.projects import create_project
    from saintvision.db.session import tenant_scope
    with Session(create_engine('postgresql+psycopg://',connect_args=conninfo_to_dict(dsn))) as session,session.begin(),tenant_scope(session,uuid.UUID(tenant)):
        create_project(session,tenant_id=uuid.UUID(tenant),code='pitr-drill-example',display_name='PITR training only',created_by_user_id=user,now=dt.datetime.now(dt.timezone.utc))
    after=snapshot('after')
    with psycopg.connect(dsn) as c:seg=c.execute('SELECT pg_walfile_name(pg_switch_wal())').fetchone()[0]
    for _ in range(60):
        names=source('ls','/tmp/w').decode().split()
        if seg in names:break
        time.sleep(1)
    assert seg in names
    wal=tmp_path/'wal';wal.mkdir()
    for n in names:
        if len(n)==24:(wal/(n+'.gz.age')).write_bytes(encrypt(gzip.compress(source('cat','/tmp/w/'+n))))
    ram=Path('/dev/shm')/uuid.uuid4().hex;ram.mkdir(mode=0o700)
    image=run('docker','inspect','-f','{{.Image}}','sv410src').decode().strip()
    root=tmp_path/'private';root.mkdir(mode=0o700)
    run('sudo','chown','root:root',root)
    target=root/'target.json'
    run('sudo','chown','root:root',ram,key)
    cmd=['sudo',sys.executable,'-B','proof410/restore410.py',Path.cwd(),base,sha,wal,key,goal.isoformat(),image,db,target,ram]
    print('ARCHIVE_OK',flush=True)
    run(*cmd)
    shot=json.loads(run('sudo','cat',target))
    still=snapshot('still')
    site=oe.Site(dsn,tenant)
    for x in (before,after,shot,still):oe._whole_database(x,site.tables())
    for k in ['counts','content','privileges','authorisation']:
        assert before[k]==shot[k] and after[k]==still[k]
    assert before['counts']!=after['counts'] and shot['timeline']>before['timeline']
    replay=dt.datetime.fromisoformat(shot['lastReplayAt'])
    assert replay<=goal and (dt.datetime.fromisoformat(after['takenAt'])-replay).total_seconds()<=900
    assert before['archiving'] and not shot['inRecovery']
    sys.path.insert(0,str(Path('proof410').resolve()))
    import measure410
    shots=dict(before=before,after=after,target=shot,still=still)
    assert measure410.verify(shots,goal.isoformat())[0]<=900
    for wrong in (dict(shots,target=after),dict(shots,still=before),dict(shots,after=before)):
        try:measure410.verify(wrong,goal.isoformat())
        except ValueError:continue
        raise AssertionError('bad snapshot accepted')
    bad=cmd.copy();bad[6]='0'*64
    assert sp.run(bad,capture_output=True).returncode==2
    print('PITR_SNAPSHOTS_OK REFUSALS_OK',flush=True)
    local=target
    folder=tmp_path/'release';folder.mkdir()
    run('sudo','useradd','--system','--no-create-home','sv-archive')
    run('sudo','chown','sv-archive',folder)
    pin=hashlib.sha256(run('sudo','cat',local)).hexdigest()
    send=['sudo',sys.executable,'proof410/return410.py','put',tmp_path,local,pin,'none']
    run(*send)
    assert sp.run(send,capture_output=True).returncode==2
    send[3]='clear'
    assert sp.run(send[:-2]+['0'*64,'none'],capture_output=True).returncode==2
    run(*send)
    assert not list(folder.iterdir()) and run('sudo','cat',local)==run('sudo','cat',target)
    drop=Path(run('mktemp','-d','/tmp/sv410-XXXXXXXX').decode().strip())/'target.json'
    drop.write_bytes(run('sudo','cat',local));drop.chmod(0o600)
    accept=root/'received';run('sudo','mkdir','-m','700',accept)
    take=['sudo',sys.executable,'proof410/return410.py','take',tmp_path,accept/'target.json',pin,drop]
    run(*take)
    assert sp.run(take,capture_output=True).returncode==2
    run(sys.executable,'proof410/return410.py','drop',tmp_path,drop,pin,'none')
    assert not drop.exists() and run('sudo','cat',accept/'target.json')==run('sudo','cat',local)
    print('RETURN_COPY_OK',flush=True)
    assert after['counts']['public.projects']==before['counts']['public.projects']+1
    admin=make_conninfo(os.environ['INV_TEST_ADMIN_DSN'],port=55482)
    roles=source('pg_dumpall','-U','postgres','--roles-only','--no-role-passwords','-l',db)
    run('docker','exec','-i','sv410logical','psql','-X','-q','-v','ON_ERROR_STOP=1','-U','postgres','-d','postgres',inp=roles.replace(b'CREATE ROLE postgres;',b''))
    env=dict(os.environ,INV_RECOVERY_SOURCE_DSN=dsn,INV_RECOVERY_ADMIN_DSN=admin)
    cmd=[sys.executable,'tools/recovery_drill.py','--definer-profile','transition','--transition-operator','training_operator','--json']
    old=probes();guard.resume(cid,oid);grew(old)
    bad=sp.run([*cmd,'--tenant',tenant,'--user',user],env=env,capture_output=True,timeout=240)
    report=json.loads(bad.stdout)
    assert bad.returncode==1 and 'inv.node_probes' in report['tablesWithDifferentCounts']
    with psycopg.connect(dsn) as c:
        assert c.execute("SELECT outcome,met_targets FROM public.recovery_drills WHERE drill_id=%s",(report['drillId'],)).fetchone()==('failed',False)
    print('ACTIVE_DRILL_FAILED_RECORD_OK',flush=True)
    guard.pause(cid,oid,dsn)
    first=json.loads(run(*cmd,env=env))
    assert first['transitionRebound'] and first['acceptance']['passed'] and not first.get('drillId')
    print('DRILL_PREVIEW_OK',flush=True)
    guard.quiet(cid,oid,dsn)
    r=json.loads(run(*cmd,'--tenant',tenant,'--user',user,env=env))
    assert r['acceptance']['passed'] and r['drillId']
    with psycopg.connect(dsn) as c:
        assert c.execute("SELECT outcome,met_targets FROM public.recovery_drills WHERE drill_id=%s",(r['drillId'],)).fetchone()==('passed',True)
    print('DRILL_RECORD_OK',flush=True)
    old=probes();guard.resume(cid,oid);grew(old)
    print('HEALTHY_AFTER_RESTART',flush=True)
    print('SAME_CONTAINER_NEW_PROBE_OK',flush=True)

def test_timer_and_ids(tmp_path):
    from unittest.mock import patch
    import pytest
    sys.path.insert(0,str(Path('proof410').resolve()))
    import watch410 as g
    ids=['nod_'+str(i)*26 for i in range(6)]
    wanted=g.nodes(','.join(ids[:5]))
    assert g.same_set(wanted,[(i,) for i in reversed(ids[:5])])
    assert not g.same_set(wanted,[(i,) for i in ids[1:]])
    with pytest.raises(ValueError):g.nodes(','.join([ids[0]]*5))
    print('SUBSTITUTION_REFUSED')
    waiting=['SubState=waiting','ActiveState=active','LastTriggerUSecMonotonic=0']
    fired=waiting[:-1]+['LastTriggerUSecMonotonic=100']
    for case,values in [('ok',[waiting,waiting]),('early',[fired]),('query',[OSError()]),('race',[waiting,fired])]:
        d=tmp_path/case;d.mkdir()
        (d/'pause').write_text(json.dumps(dict(unit='test.timer',end='stop')))
        with patch.object(g,'timer',side_effect=values),patch.object(g,'state',return_value=dict(Status='exited',FinishedAt='stop',StartedAt='start')),patch.object(g,'resume') as resume,patch.object(g,'run',return_value='inactive'):
            if case=='ok':g.restart('cid','image',d)
            else:
                with pytest.raises(ValueError):g.restart('cid','image',d)
            resume.assert_called_once()
            assert (d/'manual').exists()==(case=='ok')
    print('TIMER_MOCK_OK 4')

WATCH_SOURCE='( start || exit\nWATCH=\'<pause 또는 resume 또는 fresh>\' TENANT=\'<조직 UUID>\'\nNODES=\'<정지 전 독립 확인한 다섯 노드 ID를 쉼표로 붙인 한 줄>\'\nSERVICE=sv_install\nunset "${!PG@}"; export PGSERVICEFILE=/run/sv-install-db/service.conf PGPASSFILE=/run/sv-install-db/pass\nOBSERVER=\'<S7에서 대조한 saintvision-observer 컨테이너 ID 전체>\' OBS_IMAGE=\'<승인 observer 이미지 sha256: 전체>\'\nwatch410() {\n  echo \'SCRIPT_DIGEST  /root/sv-tools/pitr410/watch410.py\' | sha256sum -c || return 2\n  INV_READINESS_DSN="service=$SERVICE" "$PYTHON_BIN" -IB /root/sv-tools/pitr410/watch410.py "$1" "$OBSERVER" "$OBS_IMAGE" "$TENANT" "${NODES:-none}"\n}\ncase "$WATCH" in\n pause|resume|fresh) watch410 "$WATCH" || exit 2 ;;\n *) exit 2 ;;\nesac\n)\n'

def test_watch_shell():
    import re,threading
    assert os.environ['GITHUB_ACTIONS']=='true'
    def run(*args,inp=None):
        return sp.run(args,input=inp,stdout=sp.PIPE,check=True,timeout=90).stdout.decode().strip()
    admin=make_conninfo(os.environ['INV_TEST_ADMIN_DSN'],port=55482)
    with psycopg.connect(admin,autocommit=True) as c:c.execute('CREATE DATABASE saintvision')
    dsn=make_conninfo(admin,dbname='saintvision')
    tenant=str(uuid.uuid4())
    ids=['nod_'+str(i)*26 for i in range(5)]
    with psycopg.connect(dsn,autocommit=True) as c:
        c.execute("""CREATE SCHEMA inv;
        CREATE TABLE inv.runs(state text); INSERT INTO inv.runs VALUES ('running');
        CREATE TABLE inv.execution_deliveries(phase text);
        CREATE TABLE inv.resource_leases(released_at timestamptz);
        CREATE TABLE inv.build_execution_intents(status text);
        CREATE TABLE inv.nodes(tenant_id uuid,node_id text,status text,heartbeat_at timestamptz,recovery_epoch int);
        CREATE TABLE inv.node_channels(tenant_id uuid,node_id text,enabled boolean,recovery_epoch int);
        CREATE TABLE inv.node_probes(tenant_id uuid,node_id text,issued_at timestamptz,consumed_at timestamptz)""")
        for node in ids:
            c.execute("INSERT INTO inv.nodes VALUES(%s,%s,'online',now(),1)",(tenant,node))
            c.execute("INSERT INTO inv.node_channels VALUES(%s,%s,true,1)",(tenant,node))
    run('sudo','install','-D','-m','600','proof410/watch410.py','/root/sv-tools/pitr410/watch410.py')
    run('sudo','mkdir','-m','700','/run/sv-install-db')
    for f,data in [('service.conf','[sv_install]\nhost=127.0.0.1\nport=55482\nuser=postgres\ndbname=saintvision\n'),('pass','127.0.0.1:55482:saintvision:postgres:'+os.environ['POSTGRES_PASSWORD']+'\n')]:
        run('sudo','install','-m','600','/dev/stdin','/run/sv-install-db/'+f,inp=data.encode())
    raw=WATCH_SOURCE.replace('SCRIPT_DIGEST',hashlib.sha256(Path('proof410/watch410.py').read_bytes()).hexdigest())
    run('docker','rm','-f','saintvision-observer')
    cid=run('docker','run','-d','--network','none','--name','saintvision-observer','python:3.12-bookworm','python','-c','import signal,sys,time;signal.signal(signal.SIGTERM,lambda *a:sys.exit(0));time.sleep(600)')
    image=run('docker','inspect','-f','{{.Image}}',cid)
    def watch(mode,ok=True):
        values=iter([mode,tenant,','.join(ids),cid,image])
        body=re.sub(r"'<[^']+>'",lambda m:"'"+next(values)+"'",raw)
        body='start(){ set -euo pipefail; }\nPYTHON_BIN='+sys.executable+'\n'+body
        r=sp.run(['sudo','bash'],input=body.encode(),capture_output=True,timeout=100)
        out=r.stdout.decode()
        print(mode,r.returncode,[x for x in out.split() if x.isupper() or x in ('ValueError','CalledProcessError','OperationalError','ModuleNotFoundError')],flush=True)
        assert (r.returncode==0)==ok
        return out
    def running():return run('docker','inspect','-f','{{.State.Status}}',cid)=='running'
    assert 'STOP_OBSERVER_GUARD' in watch('pause',False) and running()
    print('ACTIVE_RUN_REFUSED')
    with psycopg.connect(dsn,autocommit=True) as c:c.execute("UPDATE inv.runs SET state='succeeded'")
    def quiet(ok):
        env='export PGSERVICEFILE=/run/sv-install-db/service.conf PGPASSFILE=/run/sv-install-db/pass INV_READINESS_DSN=service=sv_install\n'
        args=[sys.executable,'-IB','/root/sv-tools/pitr410/watch410.py','quiet',cid,image,tenant,'none']
        proc=sp.run(['sudo','bash'],input=(env+' '.join(args)).encode(),capture_output=True,timeout=70)
        assert proc.returncode==(0 if ok else 2)
        assert (b'OBSERVER_STOPPED_COUNTS_STABLE' in proc.stdout)==ok
        print('QUIET_MAIN_OK' if ok else 'QUIET_MAIN_EARLY_REFUSED',flush=True)
    def timer():
        out=watch('pause')
        unit=out.split('PAUSE_GUARDED ')[1].split()[1]
        assert not running() and run('systemctl','is-active',unit)=='active'
        assert '2h' in run('systemctl','show',unit,'-p','TimersMonotonic')
        return unit
    unit=timer()
    quiet(True)
    assert 'MANUAL_RESTART_VERIFIED' in watch('resume') and running()
    assert sp.run(['systemctl','is-active','--quiet',unit]).returncode!=0
    done=threading.Event()
    def pulses():
        with psycopg.connect(dsn,autocommit=True) as c:
            while not done.is_set():
                c.execute('UPDATE inv.nodes SET heartbeat_at=clock_timestamp()')
                c.execute("INSERT INTO inv.node_probes SELECT tenant_id,node_id,now(),now() FROM inv.nodes ORDER BY node_id LIMIT %s",(limit,))
                done.wait(.3)
    limit=4
    thread=threading.Thread(target=pulses,daemon=True);thread.start()
    try:
        assert 'STOP_OBSERVER_GUARD' in watch('fresh',False)
        limit=5
        assert 'OBSERVER_RETURNED' in watch('fresh')
    finally:done.set();thread.join()
    print('FOUR_REFUSED_FIVE_RETURNED')
    unit=timer()
    run('sudo','systemctl','start',unit.removesuffix('.timer')+'.service')
    quiet(False)
    assert running() and 'MANUAL_RESTART_VERIFIED' not in watch('resume',False)
    print('REAL_TIMER_STARTED_SAME_ID_EARLY_REFUSED')

APPROVED="825de23c349467ee959921bf426ded0194bdb7a8"
DOC={'t0': 'filled() { local a; for a; do case "$a" in "") echo "중단: 빈 값이 있습니다" >&2; return 2;; *"<"*">"*) echo "중단: 채우지 않은 값: $a" >&2; return 2;; esac; done; }\nfiles() { local f; filled "$@" || return; for f; do [[ $f = /* && -f $f && ! -L $f ]] || { echo "중단: 절대 경로의 파일이 아닙니다: $f" >&2; return 2; }; done; }\nready() { local n v ok; for n; do v="${!n-}"; ok=0; case "$n" in\n    *SHA) [[ $v =~ ^[0-9a-f]{40}$ ]] && ok=1;; PY|*PYTHON*) [[ $v = /* && -x $v ]] && ok=1;; *NODE) filled "$v" && ok=1;;\n    *) [[ $v = /* && $v != /tmp && $v != /tmp/* && -d $v && ! -L $v ]] && ok=1;; esac\n  if [ $ok = 1 ]; then echo "$n=$v"; else echo "중단: $n 값을 고쳐 다시 붙이세요: $v" >&2; unset "$n"; fi; done; }\nstart() { set -euo pipefail; exec </dev/null; trap \'echo "종료 코드 $?"\' EXIT; }\nreadenv() { local f="$1"; shift; files "$f"; readonly REPO APPROVED_SHA "$@"; exec 3>&2; trap \'echo "중단: 환경 파일을 읽지 못했습니다. 종료 코드 $?" >&3\' EXIT; set -a; . "$f" >/dev/null 2>&1; set +a; exec 3>&-; trap \'echo "종료 코드 $?"\' EXIT; }\ntooldir() { filled "$@" "${APPROVED_SHA-}" || return; unset PYTHONPATH; export PYTHONDONTWRITEBYTECODE=1\n  cd -P -- "$1" && [ -O . ] && [ -O tools/pc3_restore.py ] && [ "$(git rev-parse HEAD)" = "$APPROVED_SHA" ] && [ -z "$(git status --porcelain --untracked-files=all --ignored -- tools || echo x)" ] && [ -z "$(git ls-files -v -- tools | grep -v \'^H \')" ] || { echo \'중단: 복원 도구 폴더가 이 계정이 소유한 승인 커밋의 깨끗한 체크아웃이 아닙니다\' >&2; return 2; }\n  [ -z "${2-}" ] || [[ $PWD/ != "$(cd -P -- "$2" && pwd)"/* ]] || { echo \'중단: 복원 도구 폴더가 운영 폴더와 분리되지 않았습니다\' >&2; return 2; }; }\nrestored() { "$1" -I -c \'import json, sys\nr = json.load(open(sys.argv[1]))\nif r.get("pinConfirmed") is not True or r.get("contentMatched") is not True: raise SystemExit("중단: 복원 확인 값이 true가 아닙니다")\nprint("RESTORE_OK", r["revision"], "manifestSha256=" + r["manifestSha256"], "archiveSha256=" + r["archiveSha256"])\' "$2"; }\nrun() { filled "$@" || return; "$@"; }\nsave() { local name="$1" dir rc=0; filled "$@" || return; shift\n  case "$name" in */*|.*|-*) echo "중단: 파일 이름이 잘못됨: $name" >&2; return 2;; esac\n  dir="$(mktemp -d "${PRIVATE:?}/out.XXXXXX")" || return; (umask 077; "$@" >"$dir/$name") || rc=$?\n  [ $rc != 0 ] || [ -s "$dir/$name" ] || rc=1\n  if [ $rc = 0 ]; then echo "저장: $dir/$name"; else mv "$dir/$name" "$dir/$name.failed"; echo "실패: 저장하지 않았습니다" >&2; fi; return $rc; }\nsure() { local what="$1" target="$2" why="$3" again code; filled "$@" || return; shift 3\n  printf \'%s\\n  대상: %s\\n  사유: %s\\n\' "$what" "$target" "$why"\n  while read -r -s -t 0.2 -N 4096 again </dev/tty; do :; done\n  code="$(od -An -N4 -tu4 /dev/urandom)"; code=$(( code % 9000 + 1000 ))\n  read -r -p "대상 이름과 번호를 한 칸 띄어 적으세요. 번호 $code: " again </dev/tty\n  [ "$again" = "$target $code" ] || { echo "중단: 대상이나 번호가 다릅니다. 실행하지 않았습니다" >&2; return 2; }; "$@"; }\nusedb() { local v; for v in $(compgen -e PG || true); do unset "$v"; done; unset INV_PROVISION_DSN # 아래 확인을 통과한 파일만 씀\n  INV_PROVISION_DSN="$("${PYTHON_BIN:?}" -I -B - "$1" <<\'PY\'\nimport os, re, stat, subprocess, sys\nfrom pathlib import Path\nimport psycopg\ndef need(ok, why):\n    if not ok: raise SystemExit("중단: " + why)\nkind = {"install": ("/run/sv-install-db", 0o40700, "postgres", "open"), "record": ("/run/sv-record-db", 0o40711, "sv_business", "record")}\nneed(sys.argv[1] in kind, "알 수 없는 접속입니다")\nhome, mode, user, step = kind[sys.argv[1]]; home, me = Path(home), os.geteuid()\nneed(user != "postgres" or me == 0, "root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다")\nASK = "SELECT system_identifier::text||\':\'||oid::text FROM pg_control_system(),pg_database WHERE datname=current_database()"\ntry:\n    for up in home.parents:\n        s = up.lstat(); need(stat.S_ISDIR(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022, "위의 폴더가 링크이거나 다른 계정이 바꿀 수 있습니다: " + str(up))\n    s = home.lstat(); need((s.st_mode, s.st_uid) == (mode, 0), "접속 파일의 폴더가 NB-256이 만든 모양이 아닙니다: " + str(home))\n    s = (home / "pass").lstat(); need((s.st_mode, s.st_uid, s.st_nlink) == (0o100600, me, 1), "접속 파일의 소유자나 권한이 다릅니다: " + str(home / "pass"))\n    need(re.fullmatch(r"127\\.0\\.0\\.1:5432:saintvision:" + user + r":[0-9a-f]{64}\\n", (home / "pass").read_text()), "접속 파일의 모양이 다릅니다: " + str(home / "pass"))\n    dsn = f"host=127.0.0.1 port=5432 dbname=saintvision user={user} passfile={home}/pass"\n    with psycopg.connect(dsn, connect_timeout=5) as c:\n        row = c.execute("SELECT session_user::text, current_user::text, rolsuper, rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls, (SELECT coalesce(string_agg(m.roleid::regrole::text || CASE WHEN m.admin_option THEN \' ADMIN\' ELSE \'\' END, \' \'), \'\') FROM pg_auth_members m WHERE m.member=r.oid), current_setting(\'transaction_read_only\'), pg_is_in_recovery() FROM pg_roles r WHERE rolname=current_user").fetchone()\n        need(row == (("postgres", "postgres", True, True, "", "off", False) if user == "postgres" else (user, user, False, False, "inv_app", "off", False)), "정한 계정의 쓰기 접속이 아닙니다: " + user)\n        mine = c.execute(ASK).fetchone()[0]\n    done = subprocess.run(["docker", "exec", "saintvision-postgres", "psql", "-XAtw", "-U", "postgres", "-d", "saintvision", "-c", ASK], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)\n    need(done.returncode == 0 and done.stdout.strip() == mine, "접속한 DB가 saintvision-postgres 컨테이너의 DB가 아닙니다")\nexcept FileNotFoundError: raise SystemExit("중단: 접속 파일이 없습니다. 먼저 NB-256을 붙입니다. STEP=" + step) from None\nexcept psycopg.Error as e: raise SystemExit("중단: DB에 접속하거나 읽지 못했습니다 (" + type(e).__name__ + ")") from None\nexcept (OSError, ValueError, subprocess.SubprocessError) as e: raise SystemExit("중단: 접속 파일이나 Docker를 읽지 못했습니다 (" + type(e).__name__ + ")") from None\nprint("DB 접속 확인", user, "saintvision", file=sys.stderr); print(dsn)\nPY\n)" || { unset INV_PROVISION_DSN; return 2; }; export INV_PROVISION_DSN; } # 값에는 파일 경로만 있고 암호는 없음\n', 't1': "export REPO='<후보 저장소 폴더>'\nexport PYTHON_BIN='/opt/saintvision/venv/bin/python'\nexport PYTHONDONTWRITEBYTECODE=1\nexport APPROVED_SHA='<최종 승인 SHA 40자>'\nexport PRIVATE='<비공개 작업 폴더>'\nready REPO PYTHON_BIN APPROVED_SHA PRIVATE\n", 'watch': '( start || exit\nWATCH=\'<pause 또는 resume 또는 fresh>\' TENANT=\'<조직 UUID>\'\nNODES=\'<정지 전 독립 확인한 다섯 노드 ID를 쉼표로 붙인 한 줄>\'\nSERVICE=sv_install\nunset "${!PG@}"; export PGSERVICEFILE=/run/sv-install-db/service.conf PGPASSFILE=/run/sv-install-db/pass\nOBSERVER=\'<S7에서 대조한 saintvision-observer 컨테이너 ID 전체>\' OBS_IMAGE=\'<승인 observer 이미지 sha256: 전체>\'\nwatch410() {\n  echo \'DIGEST_watch410  /root/sv-tools/pitr410/watch410.py\' | sha256sum -c || return 2\n  INV_READINESS_DSN="service=$SERVICE" "$PYTHON_BIN" -IB /root/sv-tools/pitr410/watch410.py "$1" "$OBSERVER" "$OBS_IMAGE" "$TENANT" "${NODES:-none}"\n}\ncase "$WATCH" in\n pause|resume|fresh) watch410 "$WATCH" || exit 2 ;;\n *) exit 2 ;;\nesac\n)\n', 'measure': '( start || exit\numask 077\nSTEP=\'<before 또는 after 또는 finish>\' TOOL=/root/sv-tools/pitr410 OUT=\'<같은 훈련의 비공개 폴더. 처음에는 없는 절대 경로>\'\nSERVICE=\'<원본 서비스 이름>\' SERVICE_FILE=\'<서비스 파일>\' PASS_FILE=\'<암호 파일>\'\nTENANT=\'<조직 UUID>\' COPY=\'<PC4 사본 번호>\' BASE_SHA=\'<사본 암호문 지문>\' MANIFEST=\'<승인한 후보 이미지 선언서>\' PIN=\'<선언서 지문>\'\nTARGET_SHA=\'<finish는 PC4 원본 target.json 지문. 그 외 none>\'\nfilled "$STEP" "$TOOL" "$OUT" "$SERVICE" "$TENANT" "$COPY" "$BASE_SHA" "$PIN" "$TARGET_SHA"\nfiles "$SERVICE_FILE" "$PASS_FILE" "$MANIFEST" "$TOOL/measure410.py"\n[[ "$SERVICE" =~ ^[A-Za-z0-9_-]+$ && "$OUT" = /* && "$TOOL" = /* ]] || exit 2\necho "DIGEST_measure410  $TOOL/measure410.py" | sha256sum -c\nunset "${!PG@}"; export PGSERVICEFILE="$SERVICE_FILE" PGPASSFILE="$PASS_FILE" INV_READINESS_DSN="service=$SERVICE"\nOBSERVER=\'<S7에서 대조한 saintvision-observer 컨테이너 ID 전체>\' OBS_IMAGE=\'<승인 observer 이미지 sha256: 전체>\'\nwatch410() {\n  echo \'DIGEST_watch410  /root/sv-tools/pitr410/watch410.py\' | sha256sum -c || return 2\n  INV_READINESS_DSN="service=$SERVICE" "$PYTHON_BIN" -IB /root/sv-tools/pitr410/watch410.py "$1" "$OBSERVER" "$OBS_IMAGE" "$TENANT" "${NODES:-none}"\n}\nobserved="$(PGSERVICE="$SERVICE" psql -X -qAt -v ON_ERROR_STOP=1 -c "SELECT current_user=\'postgres\' AND current_database()=\'saintvision\' AND NOT pg_is_in_recovery() AND NOT EXISTS (SELECT FROM inv.resource_leases WHERE released_at IS NULL) AND NOT EXISTS (SELECT FROM inv.execution_deliveries WHERE phase IN (\'queued\',\'uncertain\')) AND NOT EXISTS (SELECT FROM inv.runs WHERE state NOT IN (\'succeeded\',\'failed\',\'cancelled\'))")" || exit $?\n[ "$observed" = t ] || exit 2\ncase "$STEP" in\n before|after) [ "$TARGET_SHA" = none ] || exit 2; set -- ;;\n finish) [[ "$TARGET_SHA" =~ ^[0-9a-f]{64}$ ]] || exit 2; set -- "$TARGET_SHA" ;;\n *) exit 2 ;;\nesac\nwatch410 quiet || exit 2\n"$PYTHON_BIN" -B "$TOOL/measure410.py" "$STEP" "$REPO" "$OUT" "$TENANT" "$COPY" "$BASE_SHA" "$MANIFEST" "$PIN" "$@"\n)\n', 'restore': '( start || exit\numask 077\nTOOL=/root/sv-tools/pitr410 TOP=\'<PC4 NB-259b의 TOP>\' BASE=\'<base 안 사본 파일명>\' SHA=\'<PC3와 독립 대조한 사본 해시>\'\nKEY=\'<PC4 복구 신원>\' GOAL=\'<BEFORE_OK의 목표 시각>\' IMAGE=\'<원본 PG16 이미지 ID>\' OUT=\'<저장소 밖 새 비공개 절대 경로>\'\nfilled "$TOOL" "$TOP" "$BASE" "$SHA" "$KEY" "$GOAL" "$IMAGE" "$OUT"\n[[ $EUID = 0 && $TOP = /* && "$BASE" =~ ^[A-Za-z0-9_.-]+\\.tar\\.age$ && $OUT = /* && ! -e $OUT ]] || exit 2\necho "DIGEST_restore410  $TOOL/restore410.py" | sha256sum -c\n[ "$(git -C "$REPO" rev-parse HEAD)" = 825de23c349467ee959921bf426ded0194bdb7a8 ] && [ -z "$(git -C "$REPO" status --porcelain --untracked-files=all || echo bad)" ] || exit 2\n"$PYTHON_BIN" -I -c \'import os,sys; os.mkdir(sys.argv[1],0o700)\' "$OUT" || exit 2\nRAM="$(mktemp -d /dev/shm/sv410.XXXXXXXX)"\necho "RAM $RAM"\n"$PYTHON_BIN" -B "$TOOL/restore410.py" "$REPO" "$TOP/base/$BASE" "$SHA" "$TOP/wal/wal" "$KEY" "$GOAL" "$IMAGE" saintvision "$OUT/target.json" "$RAM" || exit $?\nrmdir -- "$RAM"\n)\n', 'transfer': '( start || exit\nSTEP=\'<put, get, take, drop, clear 중 하나>\' TOOL=/root/sv-tools/pitr410 TOP=\'<PC4의 TOP>\' OUT=\'<이 PC의 비공개 폴더>\'\nPIN=\'<PC4 TARGET_ONLY_OK 지문>\' HOST=\'<get은 PC4 IPv4, take는 get 임시 폴더의 target.json 절대 경로, 나머지 none>\'\nfilled "$STEP" "$TOOL" "$TOP" "$OUT" "$PIN" "$HOST"\ncase "$STEP" in get|drop) TOOL=/opt/saintvision ;; esac\necho "DIGEST_return410  $TOOL/return410.py" | sha256sum -c\ncase "$STEP" in\n put|take) [ "$EUID" = 0 ] || exit 2 ;;\n get) [[ $EUID != 0 && "$OUT" = none ]] || exit 2; OUT="$(mktemp -d /tmp/sv410-XXXXXXXX)"; echo "인계 폴더 $OUT" ;;\n drop|clear) read -r -p \'PC3 TARGET_TAKE_OK 뒤 해시 전체: \' seen </dev/tty; [ "$seen" = "$PIN" ] || exit 2 ;;\n *) exit 2 ;;\nesac\ncase "$STEP" in get|drop) PYTHON_BIN=/usr/bin/python3 ;; esac\n"$PYTHON_BIN" -IB "$TOOL/return410.py" "$STEP" "$TOP" "$OUT/target.json" "$PIN" "$HOST"\n)\n', 'drill': '( start || exit\nSERVICE=\'<원본 DB의 PGSERVICE>\' SERVICE_FILE=\'<서비스 파일>\' PASS_FILE=\'<암호 파일>\'\nOWNER=\'<승인된 운영자 역할>\' IMAGE=\'<sha256:으로 시작하는 원본 PG16 이미지 ID>\'\nTENANT=\'<조직 UUID>\' USER_ID=\'<수행한 사람의 사용자 번호 usr_>\' KNOWN=\'none\'\nfilled "$SERVICE" "$OWNER" "$IMAGE" "$TENANT" "$USER_ID" "$KNOWN"; files "$SERVICE_FILE" "$PASS_FILE"; tooldir \'<승인 SHA 복원 도구 체크아웃 폴더>\' "${REPO:?}"\n[ -z "$(git status --porcelain --untracked-files=all || echo x)" ] || { echo \'중단: 도구 폴더에 바뀐 파일이 있습니다\' >&2; exit 2; }\necho \'6517aa39cc8ad927d97d72325167e9089bb17390e069539b301ec7f68fcd7ae3  tools/recovery_drill.py\' | sha256sum -c\nunset "${!PG@}" "${!INV_@}"; export PGSERVICEFILE="$SERVICE_FILE" PGPASSFILE="$PASS_FILE"\nask() { PGSERVICE="$SERVICE" psql -X -qAt -v ON_ERROR_STOP=1 -v owner="$OWNER" -v tenant="$TENANT" -v person="$USER_ID"; }\n[ "$(docker image inspect -f \'{{.Id}}\' "$IMAGE")" = "$IMAGE" ] || { echo \'중단: 이미지 ID가 다릅니다\' >&2; exit 2; }\nDB="$(ask <<\'SQL\'\nSELECT current_database() WHERE current_user=\'postgres\' AND NOT pg_is_in_recovery()\n AND EXISTS (SELECT FROM public.alembic_version WHERE version_num=\'0091_single_operator_approval\')\n AND EXISTS (SELECT FROM sv_transition.installation_authority WHERE ledger_operator=:\'owner\')\n AND EXISTS (SELECT FROM public.users WHERE tenant_id::text=:\'tenant\' AND user_id=:\'person\' AND status=\'active\')\nSQL\n)"\n[ -n "$DB" ] || { echo \'중단: DB, 원장 운영자, 조직, 수행자 가운데 맞지 않는 것이 있습니다\' >&2; exit 2; }\nlatest() { ask <<\'SQL\'\nSELECT drill_id, outcome, CASE WHEN met_targets AND integrity_verified AND fencing_verified THEN \'ok\' ELSE \'not_met\' END\n FROM public.recovery_drills WHERE tenant_id::text=:\'tenant\' AND scope=\'database\' AND performed_at>now()-interval \'1 day\' ORDER BY performed_at DESC LIMIT 1\nSQL\n}\nlast="$(latest)"; [[ $last != *\'|passed|ok\' ]] || { echo "DRILL_ALREADY_RECORDED $last"; exit 0; }\n[[ -z $last || ${last%%|*} = "$KNOWN" ]] || { echo "DRILL_NOT_PASSED $last"; echo \'중단: 하루 안에 통과하지 못한 기록이 있습니다. 다시 하지 말고 보고하세요\' >&2; exit 2; }\nneed="$(ask <<<\'SELECT pg_database_size(current_database())*3\')"; free="$(df -PB1 "$(docker info -f \'{{.DockerRootDir}}\')" | awk \'NR==2{print $4}\')"\n[ "$free" -gt "$need" ] || { echo "중단: 디스크가 모자랍니다. 필요 $need, 남음 $free" >&2; exit 2; }\nsure \'예행이 통과하면 복구 훈련 결과를 이 DB에 한 줄 기록합니다. 업무 쓰기가 멈춰 있어야 합니다.\' "$DB" \'16단계 S12 수집 전 복구 훈련\' true\nBOX="recovery-rehearsal-$(od -An -N6 -tx1 /dev/urandom | tr -d \' \\n\')"; SECRET="$(od -An -N24 -tx1 /dev/urandom | tr -d \' \\n\')"\ntrap \'rc=$?; trap "" INT TERM HUP; docker rm -f -v "$BOX" >/dev/null 2>&1 || { echo "확인: 일회용 서버 $BOX 를 지우지 못했습니다"; [ $rc != 0 ] || rc=3; }; echo "종료 코드 $rc"; exit $rc\' EXIT; trap \'exit 130\' INT TERM HUP\nPOSTGRES_PASSWORD="$SECRET" docker run -d --pull=never --name "$BOX" -e POSTGRES_PASSWORD -p 127.0.0.1::5432 "$IMAGE" >/dev/null\nfor i in $(seq 60); do docker exec "$BOX" pg_isready -q -h 127.0.0.1 -U postgres && break; sleep 1; done; PORT="$(docker port "$BOX" 5432/tcp)"; PORT="${PORT##*:}"\nPGSERVICE="$SERVICE" pg_dumpall --roles-only --no-role-passwords -l "$DB" | grep -vx \'CREATE ROLE postgres;\' | docker exec -i "$BOX" psql -X -q -v ON_ERROR_STOP=1 -U postgres -d postgres >/dev/null\nOUT="$(mktemp -d "${PRIVATE:?}/drill.XXXXXX")"\ndrill() { local name="$1" rc=0; shift; (umask 077; INV_RECOVERY_SOURCE_DSN="service=$SERVICE" INV_RECOVERY_ADMIN_DSN="host=127.0.0.1 port=$PORT user=postgres password=$SECRET dbname=postgres" "$PYTHON_BIN" tools/recovery_drill.py --json --definer-profile transition --transition-operator "$OWNER" "$@" >"$OUT/$name") || rc=$?; echo "저장: $OUT/$name"\n  "$PYTHON_BIN" -I -c \'import json, sys\nr = json.load(open(sys.argv[1], encoding="utf-8")); a = r.get("acceptance") or {}\nbad = [k for k in ("integrityVerified", "fencingVerified", "privilegesRestored", "authorisationRestored", "transitionRebound", "definerFunctionsSafe", "serviceResumed") if r.get(k) is not True]\nrpo, rto = r.get("measuredRpoSeconds"), r.get("measuredRtoSeconds")\nok = sys.argv[2] == "0" and a.get("passed") is True and not bad and None not in (rpo, rto) and rpo <= 900 and rto <= 3600\nprint("DRILL_OK" if ok else "DRILL_FAIL", "rpo=%s rto=%s recorded=%s" % (rpo, rto, r.get("drillId")))\nif not ok: print("이유:", sys.argv[2], r.get("error"), bad, *(r.get(k) for k in ("tablesWithDifferentCounts", "tablesWithDifferentContent", "authorisationChanged", "rehearsalCleanupProblems")))\nraise SystemExit(0 if ok else 1)\' "$OUT/$name" "$rc"; }\nOBSERVER=\'<S7에서 대조한 saintvision-observer 컨테이너 ID 전체>\' OBS_IMAGE=\'<승인 observer 이미지 sha256: 전체>\'\nwatch410() {\n  echo \'DIGEST_watch410  /root/sv-tools/pitr410/watch410.py\' | sha256sum -c || return 2\n  INV_READINESS_DSN="service=$SERVICE" "$PYTHON_BIN" -IB /root/sv-tools/pitr410/watch410.py "$1" "$OBSERVER" "$OBS_IMAGE" "$TENANT" "${NODES:-none}"\n}\nwatch410 quiet || exit 2\necho \'예행(기록하지 않음)\'; drill rehearsal.json\nwatch410 quiet || exit 2\necho \'기록\'; rc=0; drill recorded.json --tenant "$TENANT" --user "$USER_ID" || rc=$?\nrow="$(latest)"; [ "$row" != "$last" ] || row=\'\'; echo "운영 DB의 이번 기록: ${row:-없음}"; [ $rc = 0 ] || exit 1\nid="$("$PYTHON_BIN" -I -c \'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["drillId"])\' "$OUT/recorded.json")"\n[ "$row" = "$id|passed|ok" ] || { echo "중단: 결과 파일의 번호나 판정이 운영 DB의 기록과 다릅니다: $id" >&2; exit 1; }\necho "DRILL_RECORDED $id"; sha256sum "$OUT"/*.json\n)\n'}

def test_pasted():
    import pexpect,re,shutil
    assert os.environ['GITHUB_ACTIONS']=='true'
    def run(*a,inp=None):return sp.check_output(a,input=inp).decode().strip()
    def install(path,data,mode='755'):
        run('sudo','install','-D','-m',mode,'/dev/stdin',path,inp=data.encode())
    base='/opt/saintvision'
    repo=base+'/repo'
    tools=base+'/tools-check'
    run('sudo','mkdir','-p',repo,base+'/private')
    run('sudo','useradd','--system','--no-create-home','sv-archive')
    run('sudo','install','-d','-o','sv-archive','-m','755',base+'/release')
    for n in ['restore410','measure410','return410','watch410']:
        run('sudo','install','-D','-m','600','proof410/'+n+'.py','/root/sv-tools/pitr410/'+n+'.py')
    run('sudo','install','-m','644','proof410/return410.py',base+'/return410.py')
    for n in ['pc3_restore','recovery_drill']:run('sudo','install','-D','-m','600','tools/'+n+'.py',tools+'/tools/'+n+'.py')
    for n in ['service','pass','manifest']:install(base+'/'+n,'fixture','600')
    install(base+'/bin/ssh','#!/bin/bash\necho ARCHIVE_ACCOUNT_OK sv-archive /opt/saintvision\n')
    install(base+'/bin/sftp','#!/bin/bash\nread -r verb src dst; test "$verb" = get && test "$dst" = result && sudo -n -u sv-archive cat "$src" >result\n')
    install(base+'/venv/bin/python',"""#!/bin/bash
case "$*" in
 *watch410.py*) test "$FAIL" != quiet || exit 2; echo OBSERVER_STOPPED_COUNTS_STABLE ;;
 *measure410.py*) case "$3" in before) echo BEFORE_OK ;; after) echo AFTER_OK ;; finish) echo PITR_EVIDENCE_CHECKED ;; *) exit 2 ;; esac ;;
 *restore410.py*) printf '{}' >"${11}"; chmod 600 "${11}"; echo TARGET_ONLY_OK ;;
 *recovery_drill.py*) echo '{"acceptance":{"passed":true},"integrityVerified":true,"fencingVerified":true,"privilegesRestored":true,"authorisationRestored":true,"transitionRebound":true,"definerFunctionsSafe":true,"serviceResumed":true,"measuredRpoSeconds":1,"measuredRtoSeconds":2,"drillId":"example"}'; if [[ "$*" = *--tenant* ]]; then touch /root/mockrecord; fi ;;
 *) exec /usr/bin/python3 "$@" ;;
esac
""")
    pre=r"""
export PATH=/opt/saintvision/bin:$PATH
git() { case "$*" in *rev-parse*) echo "$APPROVED_SHA";; esac; return 0; }
psql() {
 if [[ "$*" = *'-c '* ]]; then echo t; test "$FAIL" != sql; return; fi
 local q; q="$(cat)"
 case "$q" in
 *current_database*WHERE*) echo saintvision ;;
 *public.recovery_drills*) if [[ -e /root/mockrecord ]]; then echo 'example|passed|ok'; fi ;;
 *pg_database_size*) echo 1 ;;
 *) return 2 ;;
 esac
}
docker() {
 case "$1" in image) echo "$IMAGE";; info) echo /;; port) echo local:5432;; exec) if [[ "$*" = *psql* ]]; then cat >/dev/null; fi;; esac
 return 0
}
pg_dumpall() { echo 'CREATE ROLE sample;'; }
"""
    def materialize(k,vals):
        raw=DOC[k]
        for name in ('watch410','measure410','restore410','return410'):
            raw=raw.replace('DIGEST_'+name,hashlib.sha256(Path('proof410/'+name+'.py').read_bytes()).hexdigest())
        vals=iter(vals)
        answer=re.sub(r"'<[^'\n]+>'",lambda m:"'"+next(vals)+"'",raw)
        assert next(vals,None)==None
        return answer
    def paste(k,v,expect,fail='',owner=True,answer=None):
        child=pexpect.spawn('sudo' if owner else '/bin/bash',(['-n','/bin/bash'] if owner else [])+['--noprofile','--norc','-i'],encoding='utf8',timeout=18,echo=False)
        child.setwinsize(60,180)
        try:
            child.sendline("PS1=''; PS2=''; bind 'set enable-bracketed-paste off'; stty -echo; echo SET""UP")
            child.expect_exact('SETUP\r\n')
            child.send(pre+"\nexport FAIL='"+fail+"'\n"+DOC['t0']+'\n'+materialize('t1',[repo,APPROVED,base+'/private'])+'\necho PREPARED\n')
            child.expect_exact('PREPARED\r\n')
            assert '중단:' not in child.before
            child.send(materialize(k,v).rstrip()+'\n')
            if k=='drill':
                child.expect(r'번호 ([0-9]{4}): ')
                child.sendline('saintvision '+child.match[1])
            if answer:
                child.expect_exact('해시 전체: ')
                child.sendline(answer)
            child.expect(r'종료 코드 ([0-9]+)\r\n')
            out=child.before
            if not ((child.match[1]=='0')== (not fail) and (not expect or expect in out)):
                print('MISMATCH',k,fail,child.match[1],[s[:100] for s in out.splitlines() if '중단' in s or 'Error' in s])
                raise AssertionError()
            return out
        finally:child.close(force=True)
    pin=hashlib.sha256(b'{}').hexdigest()
    service=['sv_install',base+'/service',base+'/pass']
    obs=['a'*64,'sha256:'+'b'*64]
    tenant=str(uuid.uuid4())
    def job(mode):
        return [mode,'/root/taken',*service,tenant,'copy',pin,base+'/manifest',pin,pin if mode=='finish' else 'none',*obs]
    paste('measure',job('before'),None,'sql')
    paste('measure',job('before'),'BEFORE_OK')
    paste('measure',job('after'),'AFTER_OK')
    print('PTY_410_BEFORE_AFTER_REFUSAL')
    target='/root/sandbox'
    restore=[base,'test.tar.age',pin,base+'/identity','2027-01-01T00:00:00Z',obs[1],target]
    paste('restore',restore,'TARGET_ONLY_OK')
    paste('restore',restore,None,'duplicate')
    print('PTY_411_EXCLUSIVE_OK')
    run('sudo','mkdir','-m','700','/root/taken')
    run('sudo','chown','sv-archive',base+'/release')
    def transfer(mode,out,host='none',ans=None,fail=''):
        return paste('transfer',[mode,base,out,pin,host],None if fail else 'TARGET_'+mode.upper()+'_OK',fail,mode not in ('get','drop'),ans)
    assert run('sudo','stat','-c','%u:%a',target)=='0:700'
    assert run('sudo','stat','-c','%u:%a:%s',target+'/target.json')=='0:600:2'
    assert run('sudo','sha256sum',target+'/target.json').split()[0]==pin
    assert run('sudo','stat','-c','%U',base+'/release')=='sv-archive'
    transfer('put',target)
    transfer('put',target,fail='duplicate')
    got=transfer('get','none','127.0.0.1')
    tmp=re.search(r'/tmp/sv410-[a-zA-Z0-9]{8}',got)[0]
    transfer('take','/root/taken',tmp+'/target.json')
    transfer('drop',tmp,ans='wrong',fail='mismatch')
    transfer('drop',tmp,ans=pin)
    transfer('clear',target,ans=pin)
    print('PTY_412_HANDOFF_OK')
    paste('measure',job('finish'),'PITR_EVIDENCE_CHECKED')
    print('PTY_410_FINISH_OK')
    args=[*service,'training',obs[1],tenant,'usr_fixture',tools,*obs]
    paste('drill',args,None,'quiet')
    result=paste('drill',args,'DRILL_RECORDED')
    assert result.count('DRILL_OK')==2
    print('PTY_58_PREVIEW_RECORD_GUARD_OK')
