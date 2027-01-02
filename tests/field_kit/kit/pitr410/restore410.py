"""Offline PC4 PG16 restore. Only the encrypted base and WAL are read."""
import datetime as dt, hashlib, json, os, re, resource, shutil, signal, stat, subprocess as sp, sys, tarfile, tempfile, time, uuid
from pathlib import Path
from psycopg.conninfo import make_conninfo
import psycopg

def need(x):
    if not x: raise ValueError("refused")

def run(*cmd,timeout=300,env=None):
    return sp.run(cmd,check=True,capture_output=True,timeout=timeout,env=env).stdout.strip()

def digest(p):
    with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()

def extract(base,key,data):
    with sp.Popen(['age','-d','-i',key,base],stdout=sp.PIPE,stderr=sp.DEVNULL) as proc:
        try:
            with tarfile.open(fileobj=proc.stdout,mode='r|') as t:
                for m in t:
                    p=data/m.name
                    need(m.name and not m.name.startswith('/') and '..' not in Path(m.name).parts)
                    if m.isdir():
                        p.mkdir(mode=0o700,parents=True,exist_ok=True)
                    else:
                        need(m.isfile() and not m.issparse())
                        p.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
                        with p.open('xb') as dst:shutil.copyfileobj(t.extractfile(m),dst)
                        p.chmod(0o600)
            while proc.stdout.read(65536):pass
            need(proc.wait(timeout=30)==0)
        finally:
            if proc.poll() is None:proc.kill()
    need((data/'PG_VERSION').read_text().strip()=='16' and (data/'backup_label').is_file())
    for n in ['tablespace_map','postmaster.pid','recovery.signal','standby.signal']:need(not (data/n).exists())

def main(repo,base,sha,wal,key,goal,image,db,out,ram):
    resource.setrlimit(resource.RLIMIT_CORE,(0,0));os.umask(0o077)
    need(os.getuid()==0 and not sys.flags.optimize)
    repo,base,wal,key,out,ram=map(Path,[repo,base,wal,key,out,ram])
    need(all(p.is_absolute() and p.resolve()==p for p in [repo,base,wal,key,out,ram]))
    need(not out.exists() and base.is_file() and wal.is_dir() and key.is_file())
    s=key.stat();need(s.st_uid==0 and s.st_nlink==1 and not s.st_mode&0o077)
    need(re.fullmatch('sha256:[a-f0-9]{64}',image) and re.fullmatch('[a-z][a-z0-9_]{0,62}',db))
    wanted=dt.datetime.fromisoformat(goal);need(wanted.tzinfo and wanted<dt.datetime.now(dt.timezone.utc))
    need(run('stat','-f','-c','%T',ram)==b'tmpfs' and not Path('/proc/swaps').read_text().splitlines()[1:])
    need(out.parent.stat().st_uid==0 and not out.parent.stat().st_mode&0o077)
    need(not ram.stat().st_mode&0o077 and ram.stat().st_uid==0 and not list(ram.iterdir()))
    need(digest(base)==sha)
    sys.path.insert(0,str(repo/'tools'))
    import pitr_archive as archive
    docker=['docker','-H','unix:///var/run/docker.sock']
    need(run(*docker,'image','inspect','--format','{{.Id}}',image).decode()==image)
    start=time.monotonic()
    d=Path(tempfile.mkdtemp(dir=ram));mounted=False
    try:
        data=d/'db';data.mkdir();sock=d/'socket';sock.mkdir()
        extract(base,key,data);need(digest(base)==sha)
        report=archive.unpack(wal,key,d/'wal');need(report['missingBetween']==0)
        for root,dirs,files in os.walk(d):
            for n in dirs+files:os.chown(Path(root)/n,70,70)
        bind=['--mount',f'type=bind,src={data},dst=/var/lib/postgresql/data']
        common=['--pull=never','--network=none','--read-only','--user=70:70','--cap-drop=ALL','--security-opt=no-new-privileges','--log-driver=none','--ulimit','core=0']
        mounted=True
        verifier='sv410-verify-'+uuid.uuid4().hex
        run(*docker,'run','--rm','--name',verifier,*common,*bind,'--entrypoint','pg_verifybackup',image,'-q','/var/lib/postgresql/data',timeout=1800)
        need(not run(*docker,'ps','-aq','--filter','name=^/'+verifier+'$'))
        (data/'recovery.signal').touch();os.chown(data/'recovery.signal',70,70)
        name='sv410-'+uuid.uuid4().hex
        cid=run(*docker,'create','--name',name,*common,*bind,'--mount',f'type=bind,src={sock},dst=/sock','--mount',f'type=bind,src={d}/wal,dst=/wal,readonly','--entrypoint','postgres',image,'-D','/var/lib/postgresql/data','-k','/sock','-c','listen_addresses=','-c','ssl=off','-c','archive_mode=off','-c','logging_collector=off','-c','primary_conninfo=','-c','restore_command=cp /wal/%f %p','-c','recovery_target_action=promote','-c','recovery_target_time='+wanted.isoformat(sep=' ')).decode()
        try:
            obj=json.loads(run(*docker,'inspect',cid))[0]
            need(obj['Image']==image and obj['HostConfig']['NetworkMode']=='none' and not obj['HostConfig']['PortBindings'])
            need(len(obj['Mounts'])==3 and all(m['Type']=='bind' for m in obj['Mounts']))
            run(*docker,'start',cid)
            conn=make_conninfo(host=str(sock),port=5432,user='postgres',dbname=db,connect_timeout=3)
            while True:
                need(time.monotonic()-start<3600 and run(*docker,'inspect','-f','{{.State.Running}}',cid)==b'true')
                try:
                    with psycopg.connect(conn) as c:
                        if c.execute('SELECT NOT pg_is_in_recovery()').fetchone()[0]:break
                except psycopg.OperationalError:pass
                time.sleep(1)
            run(sys.executable,'-B',repo/'tools/on_site_evidence.py','snapshot','--dsn-env','SV410_TARGET','--out',d/'target.json',env={**os.environ,'SV410_TARGET':conn})
            shot=json.loads((d/'target.json').read_bytes())
            need(not shot['inRecovery'] and dt.datetime.fromisoformat(shot['lastReplayAt'])<=wanted)
        finally:
            run(*docker,'rm','-f','-v',cid)
            need(not run(*docker,'ps','-aq','--filter','id='+cid))
            mounted=False
    finally:
        if mounted:print('CHECK_REMAINING_MOUNT',str(d),flush=True)
        else:shutil.rmtree(d)
    need(not list(ram.iterdir()))
    with out.open('x') as f:json.dump(shot,f,sort_keys=True)
    print('TARGET_ONLY_OK',digest(out))

if __name__=='__main__':
    def stop(*_):raise InterruptedError()
    signal.signal(signal.SIGTERM,stop);signal.signal(signal.SIGHUP,stop);signal.signal(signal.SIGALRM,stop);signal.alarm(3900)
    try:main(*sys.argv[1:])
    except Exception as e:
        import traceback
        print('STOP_410',type(e).__name__,[x.lineno for x in traceback.extract_tb(e.__traceback__)])
        sys.exit(2)
