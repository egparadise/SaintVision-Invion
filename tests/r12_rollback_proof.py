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
def test_case(case):
    folder=root/case
    shutil.copytree(source,folder)
    dump=folder/"snapshot.dump"
    meta=folder/"manifest.json"
    pin=info["manifestSha256"]
    obj=json.loads(manifest)
    same=archive[:-1]+bytes([archive[-1]^1])
    if case in ("same_size","both","paste_after_failure"):
        dump.write_bytes(same)
    if case=="truncated":
        dump.write_bytes(archive[:len(archive)//2])
    if case=="manifest":
        meta.write_bytes(manifest+b" ")
    if case=="missing_manifest": meta.unlink()
    if case=="missing_dump": dump.unlink()
    if case=="bad_list": dump.write_bytes(b"not a PG archive")
    if case=="restore_failure":
        dump.write_bytes(archive[:len(archive)*9//10])
        subprocess.run(["pg_restore","--list",dump],check=True,stdout=subprocess.DEVNULL)
    if case in ("both","bad_list","restore_failure"):
        obj.update(archiveSha256=digest(dump.read_bytes()),archiveBytes=dump.stat().st_size)
        meta.write_text(json.dumps(obj,sort_keys=True))
        if case!="both": pin=digest(meta.read_bytes())
    if case=="bad_list":
        assert subprocess.run(["pg_restore","--list",dump],capture_output=True).returncode!=0
    env=dict(os.environ)
    if case=="no_jq":
        tools=root/"no-jq"
        tools.mkdir()
        for d in os.get_exec_path():
            if not Path(d).is_dir(): continue
            for exe in Path(d).iterdir():
                dest=tools/exe.name
                if exe.name!="jq" and exe.is_file() and os.access(exe,os.X_OK) and not dest.is_symlink():
                    dest.symlink_to(exe.resolve())
        env["PATH"]=str(tools)
        assert shutil.which("jq",path=env["PATH"]) is None
    assert current==identity()
    print("Fixture ready",case)
for case in ("same_size","truncated","manifest","both","bad_list","missing_manifest","missing_dump","no_jq","paste_after_failure","wrong_target","restore_failure","normal"):
    test_case(case)
