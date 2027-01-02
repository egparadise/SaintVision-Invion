import hashlib
import json
import os
from pathlib import Path
import pwd
import shlex
import subprocess
import sys
import re

assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted" and os.geteuid() == 0
here = Path(__file__).resolve().parent
sys.path.insert(0, str(here / "public/field_c19"))
from terminal import Terminal, BLOCKS
fixtures = here / "public/founding_blocks"
ssh = Path("/var/lib/roundsender")
dest = Path("/var/lib/roundreceiver")
keyfile = ssh / ".ssh/key"
known = ssh / ".ssh/known_hosts"


t0 = (fixtures / "NB-T0.bash").read_text()
round_text = (here / "round.bash").read_text()


def paste(text, marker, ok=True, **values):
    for name, value in values.items():
        text, n = re.subn(r"\b" + name + "='<[^']+>'", lambda _: name + "=" + shlex.quote(str(value)), text)
        assert n == 1, name
    with Terminal() as term:
        assert term.paste(t0)[0] == 0
        status, out, _ = term.paste(text)
    assert (status == 0) == ok and (marker is None or (marker in out.splitlines()) == ok)
    assert ("종료 코드 0" in out.splitlines()) == ok
    print("verified", marker or ("outbound" if "MODE" in values else "return"), "OK" if ok else "REFUSED", flush=True)


def block(name, marker, ok=True, **values):
    paste((fixtures / ("NB-" + name + ".bash")).read_text(), marker, ok, **values)


def channel():
    out_text = (here / "out.bash").read_text()
    back_text = (here / "back.bash").read_text()
    work = dest / "share/pc4-check.abcdefgh"
    sample = ("verify.tar", "pc4_restore.py", "manifest.json", "snapshot.dump")
    for name in sample:
        item = ssh / "export" / name
        item.write_bytes(os.urandom(96))
        os.chown(item, pwd.getpwnam("roundsender").pw_uid, -1)
    for folder in [work, work / "copy"]:
        folder.mkdir()
        os.chown(folder, pwd.getpwnam("roundreceiver").pw_uid, -1)
    answer = work / "pc4-restore.json"
    answer.write_bytes(os.urandom(96))
    os.chown(answer, pwd.getpwnam("roundreceiver").pw_uid, -1)
    extra = dest / "share/pc4-check.abcd1234"
    for folder in [extra, extra / "copy", extra / "verified"]:
        folder.mkdir()
        os.chown(folder, pwd.getpwnam("roundreceiver").pw_uid, -1)
    for filename in ("result.json", "witness.json"):
        path = extra / "verified" / filename
        path.write_bytes(os.urandom(96))
        os.chown(path, pwd.getpwnam("roundreceiver").pw_uid, -1)
    account = pwd.getpwnam("roundsender")
    pid = os.fork()
    if not pid:
        try:
            os.initgroups(account.pw_name, account.pw_gid)
            os.setgid(account.pw_gid)
            os.setuid(account.pw_uid)
            os.chdir(ssh)
            os.environ.clear()
            os.environ.update(PATH="/usr/bin:/bin", HOME=str(ssh))
            wrong = ssh / ".ssh/incorrect"
            wrong.write_text(known.read_text().split()[0] + " " + keyfile.with_suffix(".pub").read_text())
            paste(round_text, "BACKUP_ROUNDTRIP_OK", False,
                  P4="roundtarget", KEY=keyfile, KNOWN=wrong, OUT=ssh / "export", DEST=dest / "share")
            paste(round_text, "BACKUP_ROUNDTRIP_OK",
                  P4="roundtarget", KEY=keyfile, KNOWN=known, OUT=ssh / "export", DEST=dest / "share")
            assert set(x.name for x in (ssh / "export").iterdir() if x.is_file()) == set(sample)
            common = dict(P4="roundtarget", KEY=keyfile, KNOWN=known, WORK=work)
            paste(out_text, None, OUT=ssh / "export", MODE="178", **common)
            paste(back_text, None, STAGE="S1", **common)
            common["WORK"] = extra
            (ssh / "export/pc4_founding_restore.py").write_bytes(os.urandom(96))
            paste(out_text, None, OUT=ssh / "export", MODE="163b", **common)
            paste(back_text, None, STAGE="S3", **common)
        except BaseException:
            os._exit(1)
        os._exit(0)
    assert os.waitpid(pid, 0)[1] == 0
    assert set((dest / "share").iterdir()) == {work, extra}
    for name in (*sample, "pc4_founding_restore.py"):
        remote = extra / ("copy" if name in sample[2:] else "") / name
        assert remote.read_bytes() == (ssh / "export" / name).read_bytes()
    for filename in ("result.json", "witness.json"):
        result, = ssh.glob("pc4-return.*/" + filename)
        assert result.read_bytes() == (extra / "verified" / filename).read_bytes()
    print("verified additional outbound and return bytes", flush=True)
    for name in sample:
        remote = work / ("copy" if name in sample[2:] else "") / name
        assert remote.read_bytes() == (ssh / "export" / name).read_bytes()
    reply, = ssh.glob("pc4-return.*/pc4-restore.json")
    assert reply.read_bytes() == answer.read_bytes()
    print("verified sample outbound and return bytes", flush=True)


def endpoint(sha, password_file):
    paste(BLOCKS["NB-151a"]["text"], "LAYOUT_COMMAND_READY backup",
          ROLE="backup", TOOLS="/opt/saintvision/repo/tools", PY=sys.executable,
          SSH_USER="none", STATE="none")
    cmd = ["runuser", "-u", "roundsender", "--", "ssh", "-n", "-T", "-o", "BatchMode=yes",
           "-o", "ControlPath=none", "-o", "StrictHostKeyChecking=yes", "-o", "IdentitiesOnly=yes",
           "-i", str(keyfile), "sv-relay@roundtarget", "sudo", "-n", "/opt/saintvision/founding-backup-endpoint",
           "send", sha, "node3", "db"]
    good = subprocess.run(cmd, capture_output=True, check=True, timeout=180)
    assert good.stdout.startswith(b"age-encryption.org/v1\n")
    print("verified restricted relay succeeded before rejection", flush=True)
    hidden = password_file.with_suffix(".held")
    assert not hidden.exists()
    password_file.rename(hidden)
    try:
        refused = subprocess.run(cmd, capture_output=True, timeout=60)
        assert refused.returncode == 1 and b"Backup stopped: " in refused.stderr
        if refused.stdout:
            assert refused.stdout.startswith(b"age-encryption.org/v1\n")
            plain = subprocess.run(["age", "-d", "-i", str(root / "age")], input=refused.stdout,
                                   capture_output=True, timeout=30)
            assert not plain.stdout
            print("NOTICE rejected command emitted ciphertext without plaintext", flush=True)
        else:
            print("verified rejected command stdout empty", flush=True)
    finally:
        hidden.rename(password_file)
    print("verified missing dedicated password refused", flush=True)
    again = subprocess.run(cmd, capture_output=True, check=True, timeout=180)
    assert again.stdout.startswith(b"age-encryption.org/v1\n")
    return good.stdout


import psycopg
os.umask(0o077)
root=Path('/root/interrupt')
blocks=Path('tests/founding_blocks')
dbdir=Path('/root/sv-backup-db')
def run(*cmd,env=None,ok=True):
    r=subprocess.run(cmd,capture_output=True,env=env,timeout=600)
    if (r.returncode==0)!=ok: raise RuntimeError('command status')
    return r.stdout.decode()
original=run
def phase(label): print('verified',label,flush=True)
cid=run('docker','inspect','--format','{{.Id}}','saintvision-postgres').strip()
img=run('docker','inspect','--format','{{.Image}}',cid).strip()
meta=root/'data-services.json'
meta.write_text(json.dumps(dict(project='sample',postgres=dict(container=cid,image=img,volume='trial-db'))))
pin=hashlib.sha256(meta.read_bytes()).hexdigest()
key=os.environ.pop('POSTGRES_PASSWORD')
(root/'server.env').write_text('INV_RELEASE_COMPOSE_PROJECT=sample\nINV_POSTGRES_VOLUME=trial-db\nPOSTGRES_PASSWORD='+key+'\n')
Path('/root/.pg_service.conf').write_text('[sv_backup]\nhost=127.0.0.1\nport=1\n')
Path('/root/.pgpass').write_text('')
def prep(step,ok=True):
    block('240a','BACKUP_FILES_READY',ok,OUT=root,PIN=pin,STEP=step)
root.chmod(0o755)
prep('create',False)
root.chmod(0o700)
prep('create')
dbdir.chmod(0o755)
prep('check',False)
dbdir.chmod(0o700)
prep('create',False)
prep('check')
service=dbdir/'service.conf'
passwd=dbdir/'pass'
env=dict(os.environ,PGSERVICEFILE=str(service),PGPASSFILE=str(passwd),PGSERVICE='sv_backup')
assert run('psql','-XAtw','-c','show transaction_read_only',env=env).strip()=='on'
run('psql','-XAtw','-v','ON_ERROR_STOP=1','-c','CREATE TABLE forbidden(a int)',env=env,ok=False)
phase('default read only')
p=sys.executable
channel()
if sys.argv[1]=="capture":
    import uuid
    tenant,epoch,op=map(str,(uuid.uuid4(),uuid.uuid4(),uuid.uuid4()))
    c=psycopg.connect(host='127.0.0.1',user='postgres',dbname='saintvision',password=key,autocommit=True)

    stage='capture'
    def run(*cmd,ok=True,who=None,input=None):
        r=subprocess.run(cmd,capture_output=True,user=who,input=input,timeout=180)
        assert (r.returncode==0)==ok
        return r.stdout
    c.execute("""CREATE TABLE alembic_version(version_num text);
    INSERT INTO alembic_version VALUES('0074_device_withdrawal');
    CREATE SCHEMA inv; CREATE TABLE inv.control_epoch(singleton boolean,epoch text);
    CREATE TABLE inv.nodes(tenant_id text,recovery_epoch text);
    CREATE TABLE public.marker AS SELECT generate_series(1,5000) AS n;""")
    c.execute("INSERT INTO inv.control_epoch VALUES(true,%s)",(epoch,))
    c.execute("INSERT INTO inv.nodes VALUES(%s,%s)",(tenant,epoch))
    files=["--service-file",str(service),"--pass-file",str(passwd)]
    snap=[p,"tools/founding_snapshot.py","capture","--backup",str(root/"out"),
          "--service","sv_backup","--tenant",tenant,"--epoch",epoch,*files]
    stage="snapshot"
    run(*snap,ok=False,who="nobody")
    run(*snap)
    archive=(root/"out/snapshot.dump").read_bytes()
    print("snapshot capture and ordinary refusal passed",flush=True)
    c.execute("""CREATE SCHEMA sv_transition;
    CREATE TABLE sv_transition.operations(operation text,scope text,phase text,digest text,predecessor text);
    CREATE TABLE sv_transition.fleet_foundings(operation text,scope text,approval bytea);
    CREATE TABLE sv_transition.transition_closures(operation text,archive bytea);
    CREATE TABLE inv.node_channels(node_id text,certificate_sha256 text,tenant_id text,
    recovery_epoch text,enabled boolean,certificate_not_after timestamptz)""")
    members={"node"+str(i):dict(id="nod_"+str(i)*26,leaf=str(i)*64,policy="0"*64) for i in range(1,6)}
    raw=json.dumps(dict(purpose="saintvision/node-fleet-founding/v1",tenant=tenant,epoch=epoch,operation=op,
                        planDigest="1"*64,members=members),sort_keys=True,separators=(",",":")).encode()
    sha=hashlib.sha256(raw).hexdigest()
    scope=tenant+"/"+epoch
    c.execute("INSERT INTO sv_transition.operations VALUES(%s,%s,'complete',%s,NULL)",(op,scope,sha))
    c.execute("INSERT INTO sv_transition.fleet_foundings VALUES(%s,%s,%s)",(op,scope,raw))
    c.execute("INSERT INTO sv_transition.transition_closures VALUES(%s,%s)",(op,b"closed"))
    for m in members.values():
        c.execute("INSERT INTO inv.node_channels VALUES(%s,%s,%s,%s,true,now()+interval '1 day')",(m["id"],m["leaf"],tenant,epoch))
    trust=Path("/etc/saintvision/node-transition-approval")
    trust.mkdir(parents=True)
    key=root/"age"
    run("age-keygen","-o",str(key))
    recipient=run("age-keygen","-y",str(key)).decode().strip()
    (root/"doc").write_bytes(raw)
    (trust/"founding-backup.json").write_text(json.dumps(dict(slot="node3",service="sv_backup",approval=str(root/"doc"),approvalSHA256=sha,recipient=recipient)))

    stage="encrypted"
    cipher=endpoint(sha, passwd)
    second=run("age","-d","-i",str(key),input=cipher)
    assert second.startswith(b"PGDMP")
    toc=run("/usr/bin/pg_restore","--list",input=second)
    assert b"TABLE DATA public marker" in toc and b"TABLE DATA sv_transition fleet_foundings" in toc
    print("verified endpoint dump via SSH and decrypted archive inventory",flush=True)
    c.execute("UPDATE alembic_version SET version_num='0091_single_operator_approval'; CREATE ROLE inv_app; CREATE ROLE inv_kernel; CREATE ROLE sv_runtime; CREATE ROLE sv_business; GRANT inv_app TO sv_business; GRANT inv_kernel TO sv_runtime")
    run=original
    prep('check')
    block('191','BACKUP_HOST_OK node3 S12',SLOT='node3')
    c.close()
block('240b','BACKUP_FILES_REMOVED',CONFIRM='REMOVE')
assert not dbdir.exists()
prep('create')
passwd.unlink()
prep('check',False)
block('240b','BACKUP_FILES_REMOVED',CONFIRM='REMOVE')
phase('interrupted copy recovery')
