import hashlib, json, os, shutil, subprocess, sys, tempfile
from pathlib import Path
import psycopg
from psycopg import sql

assert os.environ["GITHUB_ACTIONS"] == "true" and os.environ["PGPORT"] == "55432"
def execute(query, db="saintvision"):
    with psycopg.connect(dbname=db, autocommit=True) as c:
        cur=c.execute(query)
        return cur.fetchall() if cur.description else None

def metadata():
    return dict(db=execute("""select pg_get_userbyid(datdba),pg_encoding_to_char(encoding),
      datcollate,datctype,datlocprovider,daticulocale,daticurules,datcollversion,datconnlimit
      from pg_database where datname=current_database()"""),
      acl=execute("""select grantor,grantee,privilege_type,is_grantable from pg_database,
      lateral aclexplode(coalesce(datacl,acldefault('d',datdba))) where datname=current_database() order by 1,2,3,4"""),
      settings=execute("""select setrole,unnest(setconfig) from pg_db_role_setting where setdatabase=
      (select oid from pg_database where datname=current_database()) order by 1,2"""),
      rev=execute("select * from public.alembic_version"), marker=execute("select * from public.original_marker order by 1"))

def identity():
    return execute("select oid,datallowconn from pg_database where datname='saintvision'","postgres"),metadata()

def migrate(rev):
    subprocess.run([sys.executable,"-m","alembic","upgrade",rev],check=True)

def digest(data):
    return hashlib.sha256(data).hexdigest()

os.umask(0o077)
root=Path(tempfile.mkdtemp())
service=root/"pg_service.conf"
service.write_text("[rehearsal]\nhost=127.0.0.1\nport=55432\ndbname=saintvision\nuser=postgres\n")
service.chmod(0o600)
migrate("0074_device_withdrawal")
execute("INSERT INTO inv.control_epoch(singleton,epoch) VALUES(true,gen_random_uuid()) ON CONFLICT(singleton) DO NOTHING")
epoch=execute("SELECT epoch::text FROM inv.control_epoch WHERE singleton")[0][0]
execute("CREATE TABLE public.original_marker(k int primary key, marker text)")
execute("INSERT INTO public.original_marker VALUES (1,'before'),(2,'before')")
execute("CREATE TABLE public.proof_data AS SELECT md5(i::text) AS payload FROM generate_series(1,15000) i")
execute("ALTER DATABASE saintvision SET statement_timeout='5min'")
execute("ALTER ROLE inv_app IN DATABASE saintvision SET lock_timeout='2s'")
execute("ALTER DATABASE saintvision CONNECTION LIMIT 47")
execute("GRANT CONNECT ON DATABASE saintvision TO inv_app")
execute("REVOKE CONNECT ON DATABASE saintvision FROM PUBLIC")
import time
from time import monotonic as clock
sample=os.environ["SAMPLE"]
if sample=="indexed":
    execute("""CREATE TABLE public.many AS SELECT i, i%500 AS group_id, md5(i::text) AS payload
               FROM generate_series(1,5000000) i""")
    execute("ALTER TABLE public.many ADD PRIMARY KEY(i)")
    execute("CREATE INDEX grp ON public.many(group_id,i)")
    execute("CREATE INDEX lookup ON public.many(payload)")
else:
    execute("CREATE TABLE public.bulk(id int PRIMARY KEY, val bytea)")
    with psycopg.connect("") as c:
        with c.cursor().copy("COPY public.bulk FROM STDIN (FORMAT BINARY)") as cp:
            cp.set_types(["int4","bytea"])
            for i in range(int(sample)*8):
                cp.write_row((i,os.urandom(131072)))
execute("CHECKPOINT")
print("runner",sample,os.cpu_count(),shutil.disk_usage(root).free)
before=identity()
t=clock()
source=root/"original"
info=json.loads(subprocess.check_output([sys.executable,"tools/pc3_restore.py","backup","--directory",source,
    "--revision","0074_device_withdrawal"],cwd="separate-tools",
    env=dict(os.environ,PGSERVICE="rehearsal",PGSERVICEFILE=str(service))))
backup=clock()-t
print("backup",backup)
manifest=(source/"manifest.json").read_bytes()
assert digest(manifest)==info["transferSha256"]
proof_env=dict(os.environ)
image=subprocess.check_output(["docker","inspect","-f","{{.Image}}","saintvision-postgres"],text=True).strip()
def validate(directory,pin,rc):
    proc=subprocess.run([sys.executable,"tools/pc3_restore.py","restore","--directory",directory,"--manifest-sha256",pin,"--image",image],cwd="separate-tools",capture_output=True,text=True)
    print("verification",directory.name,proc.returncode,proc.stderr.strip())
    assert proc.returncode==rc
    if not rc:
        result=json.loads(proc.stdout)
        assert result["pinConfirmed"] and result["manifestSha256"]==pin
        return result
    assert not proc.stdout and 'private file' not in proc.stderr and 'security inventory' not in proc.stderr
    if directory.name=="changed": assert "content mismatch" in proc.stderr
t=clock()
info=validate(source,info["transferSha256"],0)
# Compare the previous stdout layout and --file at data loss and TOC boundaries.

verification=clock()-t
print("verificationSeconds",verification)
migrate("0089_project_authority")
execute("INSERT INTO public.original_marker VALUES (3,'live-0089')")
env=dict(os.environ,BACKUP_DIR=str(source),EXPECTED_MANIFEST_SHA256=info["manifestSha256"],
         EXPECTED_RECOVERY_EPOCH=epoch,PG_CONTAINER="saintvision-postgres",TARGET_DB="saintvision",PRESERVE_SUFFIX="proof")
t=clock()
subprocess.run(["bash","tests/r12_swap.sh"],env=env,check=True)
swap=clock()-t
execute("GRANT CONNECT ON DATABASE saintvision TO inv_app")
execute("REVOKE CONNECT ON DATABASE saintvision FROM PUBLIC")
execute("ALTER DATABASE saintvision SET statement_timeout='5min'")
execute("ALTER ROLE inv_app IN DATABASE saintvision SET lock_timeout='2s'")
execute("ALTER DATABASE saintvision CONNECTION LIMIT 47")
subprocess.run(["bash","tests/r12_verify.sh"],check=True,stdout=subprocess.DEVNULL)
assert metadata()==before[1]
rollback=clock()-t
m=json.loads(manifest)
print("BENCH",json.dumps(dict(sample=sample,db=m["databaseBytes"],dump=m["archiveBytes"],backup=backup,verification=verification,swap=swap,rollback=rollback,total=backup+verification+rollback)))
