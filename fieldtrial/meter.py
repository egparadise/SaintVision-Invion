import os, time, subprocess as sp, sys, psycopg, json, hashlib, shutil
from pathlib import Path
from datetime import datetime, timezone
assert os.environ.get("GITHUB_ACTIONS")=="true" and os.environ["GITHUB_REF"]=="refs/heads/ci/codex/field-blocks-0091"
assert os.getuid()==0
os.umask(0o077)
d=Path("/root/synthetic")
d.mkdir(exist_ok=True)
dsn="host=127.0.0.1 port=55432 dbname=saintvision user=postgres password=fixture"
py=sys.executable
def capture():
    import rehearse_lan_upgrade as r
    then=datetime.now(timezone.utc).isoformat()
    with psycopg.connect(dsn) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        conn.execute("SET LOCAL statement_timeout='30s'")
        snap=conn.execute("SELECT pg_export_snapshot()").fetchone()[0]
        heads=[x[0] for x in conn.execute("select version_num from public.alembic_version")]
        cols,rows=r.inventory(conn)
        archive=r.Postgres("saintvision-postgres").run("pg_dump",["--dbname",psycopg.conninfo.make_conninfo(dsn,port=5432),"--format=custom","--snapshot",snap])
        assert archive.returncode==0
    r.retain_snapshot(d/"isolated",archive.stdout,dict(scope="local-pilot-database-snapshot",sourceHeads=heads,createdAt=then,columns=cols,sourceInventory=rows,tenantId=t,recoveryEpoch=e))
    import founding_prepare as f
    from types import SimpleNamespace
    f.restore(SimpleNamespace(out=d/"witness",backup=d/"isolated",image="postgres:16"))
    scope,manifest,receipt,witness=f.verified_restore(d/"witness")
    assert scope==dict(tenant=t,epoch=e) and receipt["finalHeads"]==["0091_single_operator_approval"]
    print("verified independent witness",receipt["scope"],receipt["cleanup"]["status"],receipt["finalHeads"],receipt["sourceTables"],flush=True)
if len(sys.argv)>1:
    t,e=json.loads((d/"scope").read_text())
    capture()
    sys.exit(0)
with psycopg.connect(dsn,autocommit=True) as c:
    def one(q,args=()):return c.execute(q,args).fetchone()[0]
    def roles():return set(x[0] for x in c.execute("SELECT rolname FROM pg_roles"))
    def wal():return one("select pg_current_wal_insert_lsn()")
    def files():return one("select sum(size)::bigint from pg_ls_waldir()")
    def size():return one("select pg_database_size(current_database())")
    t,e=c.execute("SELECT tenant_id::text,epoch::text FROM inv.tenants CROSS JOIN inv.control_epoch").fetchone()
    (d/"scope").write_text(json.dumps([t,e]))
    c.execute("CREATE ROLE trial_reader LOGIN IN ROLE inv_kernel PASSWORD 'fixture'")
    for i in "789":
        c.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch) VALUES(%s,%s,'offline',%s)",(t,'nod_'+i*26,e))
    c.execute("CREATE TABLE public.field_payload(id bigint primary key, payload bytea not null)")
    with c.cursor().copy("COPY public.field_payload FROM STDIN (FORMAT binary)") as cp:
        cp.set_types(["int8","bytea"])
        for i in range(3020):
            cp.write_row((i,os.urandom(7000)))
    c.execute("ANALYZE public.field_payload")
    c.execute("CHECKPOINT")
    print("source bytes",size(),"initial WAL directory",files())
    (d/"private-state.json").write_text(json.dumps(dict(tenantId=t,epoch=e,adminDSN=dsn,runtimeDSN=dsn.replace("user=postgres","user=trial_reader"),nodeId="nod_"+"8"*26,nodeIP="192.0.2.8",container="saintvision-postgres")))
    def measure(mode):
        c.execute("CHECKPOINT")
        a=wal()
        initial=roles()
        w=files()
        b=time.monotonic()
        cmd=[py,"-Bu","fieldtrial/meter.py","capture"] if mode=="isolated" else [py,"-Bu","tools/rehearse_lan_upgrade.py","--state",d,"--output",d/(mode+".json"),"--retain-directory",d/mode]
        proc=sp.Popen(cmd)
        peak=locks=blocked=wal_peak=0
        lock_times=[]
        killed=False
        while proc.poll() is None:
            count,wait=c.execute("""select count(*) filter(where granted and mode='AccessShareLock'),count(*) filter(where not granted)
                from pg_locks where database=(select oid from pg_database where datname=current_database()) and pid<>pg_backend_pid() and locktype='relation'""").fetchone()
            if count:lock_times.append(time.monotonic()-b)
            locks=max(count,locks)
            blocked=max(blocked,wait)
            tmp=one("select coalesce(max(pg_database_size(oid)),0) from pg_database where starts_with(datname,'inv_lan_rehearsal_')")
            peak=max(peak,tmp)
            wal_peak=max(wal_peak,files()-w)
            if mode=="killed" and tmp>16000000 and not killed:
                proc.kill()
                killed=True
            time.sleep(.025)
        elapsed=time.monotonic()-b
        if killed:time.sleep(5)
        remain=c.execute("select pg_database_size(oid),datconnlimit from pg_database where starts_with(datname,'inv_lan_rehearsal_')").fetchall()
        backup=sum(x.stat().st_size for x in (d/mode).glob('*'))
        lsn=one("SELECT pg_wal_lsn_diff(pg_current_wal_insert_lsn(),%s)",(a,))
        print("MEASURE",mode,"exit",proc.returncode,"seconds",round(elapsed,3),"wal_insert",lsn,"wal_dir_growth_peak",wal_peak,"source_size",size(),"stage_peak",peak,"stage_left",remain,"saved",backup,"locks_max",locks,"lock_observed_span",round(max(lock_times)-min(lock_times),3) if lock_times else 0,"lock_samples",len(lock_times),"waiting_locks",blocked,"roles_added",sorted(roles()-initial),flush=True)
        return proc.returncode==(-9 if mode=="killed" else 0) and bool(remain)==killed
    results=[measure(k) for k in ["isolated","normal","killed"]]
    assert all(results),results