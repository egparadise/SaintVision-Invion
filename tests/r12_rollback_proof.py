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
before=identity()
source=root/"original"
info=json.loads(subprocess.check_output([sys.executable,"tools/pc3_restore.py","backup","--directory",source,
    "--revision","0074_device_withdrawal"],cwd="separate-tools",
    env=dict(os.environ,PGSERVICE="rehearsal",PGSERVICEFILE=str(service))))
archive=(source/"snapshot.dump").read_bytes()
manifest=(source/"manifest.json").read_bytes()
assert digest(manifest)==info["manifestSha256"] and digest(archive)==info["archiveSha256"]
migrate("0089_project_authority")
execute("INSERT INTO public.original_marker VALUES (3,'live-0089')")
current=identity()
assert current[0]==before[0] and current[1]["rev"]!=before[1]["rev"]

print("document",Path("tests/r12_doc.sha256").read_text().strip())
execute("CREATE DATABASE otherdb TEMPLATE saintvision","postgres")
other=execute("select oid from pg_database where datname='otherdb'","postgres")
other_marker=execute("select * from public.original_marker order by 1","otherdb")
def proof_tool(folder,pin,expected):
    image=subprocess.check_output(["docker","inspect","-f","{{.Image}}","saintvision-postgres"],text=True).strip()
    p=subprocess.run([sys.executable,"tools/pc3_restore.py","restore","--directory",folder,
        "--manifest-sha256",pin,"--image",image],cwd="separate-tools",capture_output=True,text=True)
    print("independent",folder.name,p.returncode,p.stderr.strip(),p.stdout[:90])
    assert p.returncode==expected and (not expected or "data mismatch" in p.stderr)

def short_archive(folder):
    dump=folder/"snapshot.dump"
    meta=folder/"manifest.json"
    dump.write_bytes(archive[:len(archive)*9//10])
    obj=json.loads(manifest)
    obj.update(archiveSha256=digest(dump.read_bytes()),archiveBytes=dump.stat().st_size)
    meta.write_text(json.dumps(obj,sort_keys=True))
    assert obj["inventory"]==json.loads(manifest)["inventory"]
    subprocess.run(["pg_restore","--list",dump],check=True,stdout=subprocess.DEVNULL)
    return digest(meta.read_bytes())

proof_tool(source,info["manifestSha256"],0)
short=root/"short"
shutil.copytree(source,short)
pin=short_archive(short)
execute("create database verify_stage template template0","postgres")
with (short/"snapshot.dump").open("rb") as data:
    ret=subprocess.run(["docker","exec","-i","saintvision-postgres","pg_restore","-U","postgres","-d","verify_stage","--exit-on-error"],stdin=data)
print("pg_restore",ret.returncode)
print("proof_data rows",execute("select count(*) from public.proof_data","verify_stage"))
proof_tool(short,pin,2)
assert identity()==current
