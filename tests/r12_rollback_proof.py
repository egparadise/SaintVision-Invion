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
direct=root/"file.dump"
subprocess.run(["pg_dump","-Fc","--file",direct],check=True)
for method,raw in [("stdout",archive),("file",direct.read_bytes())]:
    print("method",method,len(raw),[m.start() for m in re.finditer(b"PGDMP",raw)])
    for remove in (0,1,10,30,50,90):
        buf=raw[:len(raw)*(100-remove)//100]
        db=f"{method}{remove}"
        execute(f"create database {db} template template0","postgres")
        p=subprocess.run(["pg_restore","--exit-on-error","-d",db],input=buf,capture_output=True)
        print("case",method,remove,len(buf),digest(buf),"rc",p.returncode,p.stderr[:105])
        data,sqlbytes=capture(db)
        print("proof_data",data.get(("public","proof_data")),"different",sum(data.get(k)!=orig[0].get(k) for k in data.keys()|orig[0].keys()))
        if not p.returncode:
            if not remove: complete=sqlbytes
            assert sqlbytes==complete and data==orig[0]
            print("identical full restore",method,remove)
        else:
            assert remove>0
        execute(f"drop database {db}","postgres")
