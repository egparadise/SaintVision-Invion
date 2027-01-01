import os,sys,json,subprocess as sp,time,psycopg
from pathlib import Path
assert os.getenv("GITHUB_ACTIONS")=="true" and os.environ["GITHUB_REF"]=="refs/heads/ci/codex/field-blocks-0091"
os.umask(0o077)
p=Path.home()/"old-state"
p.mkdir()
dsn="host=127.0.0.1 port=55432 dbname=saintvision user=postgres password=fixture"
with psycopg.connect(dsn,autocommit=True) as c:
    def state():
        return (c.execute("SELECT pg_current_wal_insert_lsn(),pg_database_size(current_database()),(SELECT count(*) FROM pg_database WHERE datname LIKE 'inv_lan_rehearsal_%')").fetchone(),set(r[0] for r in c.execute("SELECT rolname FROM pg_roles")))
    t,e=c.execute("SELECT tenant_id::text,epoch::text FROM inv.tenants CROSS JOIN inv.control_epoch").fetchone()
    c.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch) VALUES(%s,%s,'offline',%s)",(t,'nod_'+'8'*26,e))
    c.execute("CREATE ROLE trial_reader LOGIN IN ROLE inv_kernel PASSWORD 'fixture'")
    (p/"private-state.json").write_text(json.dumps(dict(tenantId=t,epoch=e,adminDSN=dsn,runtimeDSN=dsn.replace("user=postgres","user=trial_reader"),nodeId="nod_"+"8"*26,nodeIP="192.0.2.8",container="saintvision-postgres")))
    before,roles=state()
    start=time.monotonic()
    rc=sp.run([sys.executable,"tools/rehearse_lan_upgrade.py","--state",p,"--output",p/"report.json","--retain-directory",p/"backup"]).returncode
    after,new=state()
    print("source rehearsal",rc,"seconds",round(time.monotonic()-start,2),"source bytes",before[1],"temp DB count",before[2],after[2],"new cluster roles",sorted(new-roles),"WAL bytes",c.execute("select pg_wal_lsn_diff(%s,%s)",(after[0],before[0])).fetchone()[0],flush=True)


    sp.run([sys.executable,"tools/check_migration_roles.py"],check=True)
    sys.exit(rc)