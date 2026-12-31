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
import re
def capture(db):
    raw=subprocess.check_output(["docker","exec","saintvision-postgres","pg_dump","-U","postgres","-d",db,"--quote-all-identifiers"])
    raw=re.sub(rb"(?m)^\\(?:un)?restrict .*?$",b"",raw)
    with psycopg.connect(dbname=db) as c:
        data={}
        for schema,name,kind in c.execute("""select nspname,relname,relkind from pg_class join pg_namespace on relnamespace=pg_namespace.oid
              where nspname !~ '^pg_' and nspname <> 'information_schema' and relkind in ('r','p','m','S')""").fetchall():
            if kind=="S": rows=c.execute(sql.SQL("SELECT last_value,is_called FROM {}").format(sql.Identifier(schema,name))).fetchall()
            else: rows=c.execute(sql.SQL("SELECT to_jsonb(t)::text FROM ONLY {} AS t ORDER BY 1 COLLATE \"C\"".replace('1 COLLATE','to_jsonb(t)::text COLLATE')).format(sql.Identifier(schema,name))).fetchall()
            data[schema,name]=(len(rows),digest(json.dumps(rows).encode()))
        counts=c.execute("""select (select count(*) from pg_index),(select count(*) from pg_constraint),(select count(*) from pg_proc)""").fetchone()
    print("inventory",db,len(data),counts,digest(raw),len(raw))
    return data,raw

def compare(db,orig):
    changed,raw=capture(db)
    print("row differences",[(k,orig[0].get(k),changed.get(k)) for k in sorted(set(orig[0])|set(changed)) if orig[0].get(k)!=changed.get(k)][:10])
    print("SQL identical",orig[1]==raw)
    if orig[1]!=raw:
        from collections import Counter
        print("differing categories",Counter(x.split(b' ')[0][:12] for x in set(orig[1].splitlines())^set(raw.splitlines())).most_common(15))
        print("sample differences", [x[:125] for x in sorted(set(orig[1].splitlines())^set(raw.splitlines()))[:4]])
    print("DB settings separate",execute("select datconnlimit,datacl::text from pg_database where datname=current_database()",db))

orig=capture("saintvision")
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
    assert p.returncode==expected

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

short=root/"short"
shutil.copytree(source,short)
pin=short_archive(short)
data=(short/"snapshot.dump").read_bytes()
print("sizes",len(archive),len(data),digest(archive),digest(data),len(data)/len(archive))
assert data==archive[:len(archive)*9//10] and len(data)<len(archive)
print("PGDMP offsets",[m.start() for m in re.finditer(b"PGDMP",archive)])
print("TOC string offsets",[m.start() for m in re.finditer(b"CREATE SCHEMA",archive)][:20])
print("Matching 128 byte chunk positions",[(i,archive.find(archive[i:i+128])) for i in range(len(archive)*6//10,len(archive)-128,len(archive)//10)])
for pct in (100,90,50):
    buf=archive[:len(archive)*pct//100]
    print("pct",pct,"size",len(buf),"nul",buf[-100:].count(b'\0'),"sha",digest(buf))
    for flag in ("--list","--data-only"):
        a=subprocess.run(["pg_restore",flag,"-f","-"],input=buf,capture_output=True)
        print(flag,a.returncode,len(a.stdout),digest(re.sub(rb"(?m)^\\(?:un)?restrict .*?$",b"",a.stdout)),a.stderr[-150:])
    if pct not in (100,90): continue
    db="db"+str(pct)
    execute(f"create database {db} template template0","postgres")
    subprocess.run(["docker","exec","-i","saintvision-postgres","sh","-c",f"cat >/tmp/verify{pct}.dump && sha256sum /tmp/verify{pct}.dump"],input=buf,check=True)
    ret=subprocess.run(["docker","exec","saintvision-postgres","sh","-c",f"pg_restore -U postgres -d {db} --exit-on-error < /tmp/verify{pct}.dump"])
    print("pg_restore",ret.returncode)
    compare(db,orig)
proof_tool(short,pin,0)
(short/"snapshot.dump").write_bytes(archive[:len(archive)//2])
obj=json.loads(manifest)
obj.update(archiveSha256=digest(archive[:len(archive)//2]),archiveBytes=len(archive)//2)
(short/"manifest.json").write_text(json.dumps(obj,sort_keys=True))
proof_tool(short,digest((short/"manifest.json").read_bytes()),2)
