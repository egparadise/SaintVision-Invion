import os, sys, hashlib, json, subprocess, uuid, tempfile
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / "tools"))
import psycopg
from node_first_record_install import install
from node_first_record import roles
from node_transition_approval import TRUST
os.umask(0o077)
os.environ.update(PGUSER="postgres", PGPASSWORD="fixture", PGHOST="127.0.0.1", PGDATABASE="postgres")
op = str(uuid.uuid4())
with tempfile.TemporaryDirectory(dir="/root") as folder:
    root = Path(folder)
    raw = json.dumps(dict(operation=op)).encode()
    approval = root / "approval.json"
    approval.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    report = root / "verified.json"
    with psycopg.connect("", autocommit=True) as db:
        db.execute("CREATE SCHEMA sv_transition")
        install(db, "postgres")
        oid, system = db.execute("SELECT oid,(pg_control_system()).system_identifier::text FROM pg_database WHERE datname=current_database()").fetchone()
    report.write_text(json.dumps(dict(purpose="pc3-independent-restore/v1",operation=op,approvalSHA256=digest,
        backupSHA256="a"*64,restoreResult="verified",databaseOid=oid,systemIdentifier=system)))
    pin = TRUST / "restore-verifications" / (op+".sha256")
    pin.parent.mkdir(parents=True)
    pin.write_text(hashlib.sha256(report.read_bytes()).hexdigest())
    def check(status, result):
        proc = subprocess.run([sys.executable,"tools/node_first_record_command.py","reconcile",
            "--approval",str(approval),"--restore-report",str(report)],capture_output=True,text=True)
        assert proc.returncode == status and proc.stdout == result+"\n" and not proc.stderr, (status, proc.returncode)
        print(result, status)
    check(10,"ABSENT_REQUIRES_NEW_ATTEMPT")
    approval.chmod(0o644)
    check(2,"INDETERMINATE")
    approval.chmod(0o600)
    with psycopg.connect("") as db:
        db.execute("""INSERT INTO sv_transition.first_records
            (operation,scope,authority,batch,generation,archive,inventory,expires,contract)
            VALUES (%s,'fixture',%s,repeat('a',64),1,repeat('b',64),repeat('c',64),now(),repeat('d',64))""",(op,digest))
    check(0,"RECORDED_FULL_RESTORE_CLOSED")
