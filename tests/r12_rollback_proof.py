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
before=identity()
source=root/"original"
info=json.loads(subprocess.check_output([sys.executable,"tools/pc3_restore.py","backup","--directory",source,
    "--revision","0074_device_withdrawal"],cwd="separate-tools",
    env=dict(os.environ,PGSERVICE="rehearsal",PGSERVICEFILE=str(service))))
archive=(source/"snapshot.dump").read_bytes()
manifest=(source/"manifest.json").read_bytes()
assert digest(manifest)==info["transferSha256"] and digest(archive)==json.loads(manifest)["archiveSha256"]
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
info=validate(source,info["transferSha256"],0)
# Compare the previous stdout layout and --file at data loss and TOC boundaries.
def cut_matrix():
    src=root/"stdout"
    src.mkdir(mode=0o700)
    with (src/"snapshot.dump").open("wb") as file:
        subprocess.run(["pg_dump","-Fc"],stdout=file,check=True)
    buf=(src/"snapshot.dump").read_bytes()
    for name,original,boundary in (("stdout",buf,len(buf)), ("stdout",buf,len(buf)*9//10),
                                   ("stdout",buf,len(buf)//2),("file",archive,len(archive)-1)):
        assert len(original)>=boundary
        raw=original[:boundary]
        (src/"snapshot.dump").write_bytes(raw)
        obj=json.loads(manifest)
        obj.update(archiveSha256=digest(raw),archiveBytes=len(raw))
        meta=json.dumps(obj,sort_keys=True).encode()
        (src/"manifest.json").write_bytes(meta)
        print("actual cut",name,len(original),len(raw))
        validate(src,digest(meta),0 if boundary>len(archive) else 2)
def changed_row():
    changed=root/"changed"
    changed.mkdir(mode=0o700)
    execute("UPDATE public.original_marker SET marker='edited' WHERE k=1")
    subprocess.run(["pg_dump","-Fc","-f",changed/"snapshot.dump"],check=True)
    execute("UPDATE public.original_marker SET marker='before' WHERE k=1")
    raw=(changed/"snapshot.dump").read_bytes()
    meta=json.dumps(dict(json.loads(manifest),archiveSha256=digest(raw),archiveBytes=len(raw))).encode()
    (changed/"manifest.json").write_bytes(meta)
    validate(changed,digest(meta),2)
    assert identity()==before
changed_row()
cut_matrix()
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

def test_case(case):
    folder=root/case
    shutil.copytree(source,folder)
    dump=folder/"snapshot.dump"
    meta=folder/"manifest.json"
    pin=info["manifestSha256"]
    obj=json.loads(manifest)
    same=archive[:-1]+bytes([archive[-1]^1])
    if case in ("same_size","both","paste_after_failure","and","or","if"):
        dump.write_bytes(same)
    if case=="truncated":
        dump.write_bytes(archive[:len(archive)//2])
    if case=="manifest":
        meta.write_bytes(manifest+b" ")
    if case=="missing_manifest": meta.unlink()
    if case=="missing_dump": dump.unlink()
    if case=="bad_list": dump.write_bytes(b"not a PG archive")
    if case=="repinned_short":
        pin=short_archive(folder)
        validate(folder,pin,2)
    if case=="sequence": obj["inventory"]["sequences"][0][2]+=1
    if case=="empty": obj["inventory"]={"tables":[],"sequences":[]}
    if case=="count": obj["inventory"]["tables"][0][2]+=1
    if case=="space": obj["databaseBytes"]=2**50
    if case=="system": obj["operational"]["systemIdentifier"]="1"
    if case in ("both","bad_list","sequence","empty","count","space","system"):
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
    env.update(BACKUP_DIR=str(folder),EXPECTED_MANIFEST_SHA256=pin,EXPECTED_RECOVERY_EPOCH=epoch,
               PG_CONTAINER="saintvision-postgres",TARGET_DB="otherdb" if case=="wrong_target" else "saintvision",
               PRESERVE_SUFFIX="proof")
    read=lambda n: Path("tests/r12_"+n+".sh").read_text()
    block=read("swap")
    if case=="paste_after_failure": block=read("check")+"\n"+block
    if case=="and": block=block.rstrip()+" && echo ok"
    if case=="or": block=block.rstrip()+" || true"
    if case=="if": block="if "+block.rstrip()+"; then echo ok; fi"
    if case in ("SIGINT","SIGTERM","restore_failure","busy","create_term","compare_term"):
        import time,signal
        proc=subprocess.Popen(["/bin/bash","-c",block],env=env,text=True,start_new_session=True,
                              stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        found=False
        with psycopg.connect(dbname="postgres",autocommit=True) as watcher:
            condition="application_name='pg_restore' and datname like 'saintvision_restore_stage_%'"
            if case=="create_term": condition="query ilike 'CREATE DATABASE %restore_stage_%'"
            if case in ("compare_term","busy"): condition="query ilike 'WITH objs AS %' and datname like 'saintvision_restore_stage_%'"
            while proc.poll() is None:
                active=watcher.execute("select pid from pg_stat_activity where state='active' and "+condition).fetchone()
                if active:
                    found=True
                    if case=="restore_failure":
                        assert watcher.execute("select pg_terminate_backend(%s)",active).fetchone()[0]
                    elif case=="busy":
                        # Real late connection. Pause this disposable backend until RENAME fails.
                        conn=psycopg.connect(dbname="saintvision")
                        conn.execute("select 1")
                        pid=str(conn.info.backend_pid)
                        subprocess.run(["docker","exec","saintvision-postgres","kill","-STOP",pid],check=True)
                    else:
                        if case=="SIGINT": os.killpg(proc.pid,signal.SIGINT)
                        else:
                            def script_pid(pid):
                                try:
                                    cmd=Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
                                    if cmd[1:2]==[b"tests/rollback-01b1-restore.sh"]: return pid
                                    for child in Path(f"/proc/{pid}/task/{pid}/children").read_text().split():
                                        match=script_pid(int(child))
                                        if match: return match
                                except FileNotFoundError:
                                    pass
                            pid=script_pid(proc.pid)
                            assert pid, "script not found"
                            os.kill(pid,signal.SIGTERM)
                    break
                time.sleep(.001)
        try:
            if case=="busy" and found:
                time.sleep(10)
                subprocess.run(["docker","exec","saintvision-postgres","kill","-CONT",pid],check=True)
            out,err=proc.communicate(timeout=55)
        finally:
            if found and case=="busy":
                conn.close()
        assert found,case+" did not reach pg_restore"
        result=subprocess.CompletedProcess([],proc.returncode,out,err)
    else:
        result=subprocess.run(["/bin/bash"],input=block,text=True,capture_output=True,env=env,timeout=100)
    print(case,"exit",result.returncode,result.stderr[-350:],result.stdout[-160:])
    if case!="normal":
        assert identity()==current
        assert other==execute("select oid from pg_database where datname='otherdb'","postgres")
        assert other_marker==execute("select * from public.original_marker order by 1","otherdb")
        assert not execute("select datname from pg_database where datname like '%restore_stage_%'","postgres")
        if case not in ("or","if"): assert result.returncode!=0
        if case in ("and","or","if"): assert "computed checksum" in result.stderr and "ROLLBACK_RESTORE_OK" not in result.stdout
        if case=="space": assert "free space insufficient" in result.stderr and "CREATE DATABASE" not in result.stdout
        if case in ("sequence","count"): assert "inventory mismatch" in result.stderr
        if case=="busy": assert "being accessed" in result.stderr or "other users" in result.stderr
        if case in ("SIGTERM","create_term","compare_term"): assert result.returncode in (143,-15)
        if case=="repinned_short": assert "pg_restore: error" in result.stderr
        if case=="paste_after_failure": assert result.stderr.count("computed checksum") == 2
        if case=="wrong_target": assert result.returncode!=0 and "CREATE DATABASE" not in result.stdout
        if case=="restore_failure": assert "pg_restore: error" in result.stderr
        print("PRESERVED",case)
        return
    assert result.returncode==0 and "ROLLBACK_RESTORE_OK" in result.stdout
    assert execute("select oid,datconnlimit from pg_database where datname='saintvision_preserved_proof'","postgres")==[(current[0][0][0],0)]
    assert execute("select * from public.original_marker order by 1","saintvision_preserved_proof")==current[1]["marker"]
    # DBA manual step, only known fixture values from the pre-window record.
    execute("GRANT CONNECT ON DATABASE saintvision TO inv_app")
    execute("REVOKE CONNECT ON DATABASE saintvision FROM PUBLIC")
    execute("ALTER DATABASE saintvision SET statement_timeout='5min'")
    execute("ALTER ROLE inv_app IN DATABASE saintvision SET lock_timeout='2s'")
    execute("ALTER DATABASE saintvision CONNECTION LIMIT 47")
    verified=subprocess.check_output(["/bin/bash"],input=read("verify"),env=env,text=True)
    assert "saintvision|1|0074_device_withdrawal|1|"+epoch in verified
    assert metadata()==before[1], [k for k,v in before[1].items() if metadata()[k]!=v]
    with psycopg.connect("") as conn:
        for schema,name,count in obj["inventory"]["tables"]:
            assert conn.execute(sql.SQL("SELECT count(*) FROM ONLY {}").format(sql.Identifier(schema,name))).fetchone()==(count,)
    print("RESTORED metadata, ACL, settings, limit, marker, all table counts",len(obj["inventory"]["tables"]))


    env.update(PRESERVE_DB="saintvision_preserved_proof",ORIG_CONNLIMIT=str(current[1]["db"][0][-1]),ABORT_SUFFIX="run"+str(abs(current[1]["db"][0][-1])))
    back=subprocess.check_output(["/bin/bash"],input=read("back"),env=env,text=True)
    assert "ROLLBACK_SWAPBACK_OK" in back and identity()==current
    print("SWAPBACK verified original OID, rows, metadata and connection limit")
errors=[]
for case in ("same_size","truncated","manifest","both","bad_list","missing_manifest","missing_dump","no_jq","paste_after_failure","wrong_target","system","space","and","or","if","restore_failure","SIGINT","SIGTERM","create_term","compare_term","busy","sequence","empty","count","repinned_short","normal"):
    try:
        test_case(case)
    except Exception:
        import traceback
        traceback.print_exc()
        errors.append(case)
execute("ALTER DATABASE saintvision CONNECTION LIMIT -1")
current=identity()
shutil.move(root/"normal",root/"first_normal")
test_case("normal")
assert not errors,errors
