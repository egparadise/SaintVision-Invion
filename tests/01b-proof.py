"""Offline R2 proof. Never modifies a database or authorizes a reverse swap."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import secrets
import sys
import psycopg

def need(ok):
    if not ok:
        raise ValueError("mismatch")

def digest(raw):
    return hashlib.sha256(raw).hexdigest()

def main():
    env = os.environ
    need(sys.argv[1:] in (["prepare"], ["inspect"]))
    prepare = sys.argv[1] == "prepare"
    need(env["STOP_CONFIRMED"] == "yes" and env["PC2_SEAL_STATUS"] == "confirmed-open")
    target, suffix = env["TARGET_DB"], env["PRESERVE_SUFFIX"]
    need(all(re.fullmatch("[a-z0-9_]+", x) for x in (target, suffix)))
    kept, stage = target+"_preserved_"+suffix, target+"_restore_stage_"+suffix
    need(max(len(stage), len(kept)) <= 63)
    path = Path(env["SWAP_PROOF"])
    need(path.is_absolute() and path.resolve() == path)
    for parent in path.parents:
        st = parent.lstat()
        need(st.st_uid == os.geteuid() or st.st_uid == 0)
        need(stat.S_ISDIR(st.st_mode) and not st.st_mode & 0o022)
    need(stat.S_IMODE(path.parent.stat().st_mode) == 0o700 and path.parent.stat().st_uid == os.geteuid())
    raw = (Path(env["BACKUP_DIR"])/"manifest.json").read_bytes()
    need(digest(raw) == env["EXPECTED_MANIFEST_SHA256"])
    m = json.loads(raw)
    need(m["revision"] == "0074_device_withdrawal")
    sys.path.insert(0, env["REPO"]+"/tools")
    import pc3_restore as pc
    oid = int(m["sourceOid"])
    limit = m["operational"]["connectionLimit"]
    need(limit == -1 or limit > 0)
    binding = dict(pin=digest(raw), epoch=env["EXPECTED_RECOVERY_EPOCH"], target=target,
                   stage=stage, kept=kept, old=oid, system=m["operational"]["systemIdentifier"],
                   after=limit, container=env["PG_CONTAINER"])
    if not prepare:
        st = path.lstat()
        need(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_uid == os.geteuid()
             and stat.S_IMODE(st.st_mode) == 0o600)
        data = path.read_bytes()
        stamp = Path(str(path)+".sha256")
        meta = stamp.lstat()
        need(stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1 and meta.st_uid == os.geteuid()
             and stat.S_IMODE(meta.st_mode) == 0o600)
        need(stamp.read_bytes()==(digest(data)+"\n").encode())
        need(digest(data)==env.get("SWAP_PROOF_SHA256",digest(data)))
        rec = json.loads(data)
        need(rec == dict(binding, new=rec["new"], before=rec["before"]))
        need(oid != rec["new"] and type(rec["before"]) is int and rec["before"] >= -1)
    name = stage if prepare else target
    token = "proof_" + secrets.token_hex(16)
    with psycopg.connect(dbname=name, application_name=token, connect_timeout=5, options="-c default_transaction_read_only=on -c statement_timeout=120000") as c:
        c.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        need(c.info.dbname == name and c.execute("SHOW transaction_read_only").fetchone() == ("on",))
        need(c.execute("SELECT system_identifier::text FROM pg_control_system()").fetchone() == (binding["system"],))
        need(c.execute("SELECT pg_is_in_recovery()").fetchone()==(False,))
        query = ("SELECT count(*) FROM pg_stat_activity WHERE pid=%d AND application_name='%s' "
                 "AND datname='%s' AND backend_type='client backend' AND NOT pg_is_in_recovery()"
                 % (c.info.backend_pid, token, name))
        need(subprocess.check_output(["docker","exec",env["PG_CONTAINER"],"psql","-X","-U","postgres",
                                      "-d","postgres","-Atqc",query],timeout=15).strip()==b"1")
        names = [target, stage, kept]
        dbs = {n:(i,l) for n,i,l in c.execute("SELECT datname,oid,datconnlimit FROM pg_database WHERE datname=ANY(%s)",(names,))}
        need(not c.execute("SELECT 1 FROM pg_stat_activity WHERE datname=ANY(%s) AND pid<>pg_backend_pid() AND backend_type='client backend'", (names,)).fetchone())
        need(not c.execute("SELECT 1 FROM pg_prepared_xacts WHERE database=ANY(%s)", (names,)).fetchone())
        if prepare:
            need(set(dbs)=={target,stage} and dbs[target]==(oid,int(env["ORIG_CONNLIMIT"])) and dbs[stage][1]==0)
            rec = dict(binding, new=dbs[stage][0], before=dbs[target][1])
        else:
            if dbs.get(target)==(oid,rec["before"]) and kept not in dbs:
                need(stage not in dbs or dbs[stage]==(rec["new"],0))
                print("STOP_STAGE_REMAINS" if stage in dbs else "STOP_ORIGINAL_REMAINS", flush=True)
                return 2
            need(dbs=={target:(rec["new"],limit),kept:(oid,0)})
        need(c.execute("SELECT version_num FROM public.alembic_version").fetchall()==[(m["revision"],)])
        need(c.execute("SELECT epoch::text FROM inv.control_epoch WHERE singleton").fetchall()==[(binding["epoch"],)])
        need(pc.operational_settings(c)==dict(m["operational"],connectionLimit=0 if prepare else limit))
        need(pc.database_properties(c)==m["properties"])
        need(pc.db_acl(c)==m["databaseACL"] and pc.inventory(c)==m["inventory"])
        need(pc.content_digest(c,m["inventory"])==m["contentSha256"])
    if prepare:
        data = json.dumps(rec,sort_keys=True).encode()
        with os.fdopen(os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600),"wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        with os.fdopen(os.open(str(path)+".sha256",os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600),"wb") as out:
            out.write((digest(data)+"\n").encode())
            out.flush()
            os.fsync(out.fileno())
        fd = os.open(path.parent,os.O_DIRECTORY|os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        print("SWAP_PROOF_SHA256",digest(data),flush=True)
    else:
        print("ROLLBACK_RESTORE_OBSERVED",target,"preserved="+kept,"newOid="+str(rec["new"]),
              "oldOid="+str(oid),"manifest="+binding["pin"],"FORWARD_ONLY")
    return 0

if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit("STOP: restore outcome not confirmed")
