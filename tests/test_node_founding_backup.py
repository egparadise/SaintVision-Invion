"""Run only in a disposable Linux job, never with field material."""
from datetime import datetime, timezone, timedelta
from pathlib import Path
import os
import signal
import sys
import tempfile
import uuid

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"tools"))
import node_founding_backup as b
import node_founding_backup_relay as relay


def test_bad_transfer():
    with pytest.raises(ValueError):
        relay.transfer([sys.executable, "-c", "print('not an age stream')"],
                       [sys.executable, "-c", "import sys;sys.stdin.buffer.read()"])


@pytest.mark.skipif(os.environ.get("GITHUB_ACTIONS") != "true" or sys.platform != "linux"
                    or os.getuid() != 0 or os.environ.get("DISPOSABLE_FOUNDING") != "1",
                    reason="dedicated disposable postgres and root required")
def test_closed_founding(monkeypatch):
    import psycopg
    from cryptography import x509
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat, PrivateFormat, NoEncryption
    import node_fixed_host
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/root") as location:
        root = Path(location)
        cfg = root/"trust"
        dest = root/"custody"
        for folder in (cfg, dest, cfg/"first-release-inventories"):
            folder.mkdir(mode=0o700)
        identity = cfg/"recovery"
        target = b.recipient(identity, True)
        assert b.recipient(identity) == target
        with pytest.raises(FileExistsError):
            b.recipient(identity, True)
        now = datetime.now(timezone.utc)
        expires = (now+timedelta(hours=1)).isoformat()
        end = (now+timedelta(hours=24)).isoformat()
        doc = dict(purpose="saintvision/node-fleet-founding/v1", tenant=str(uuid.uuid4()),
                   epoch=str(uuid.uuid4()), operation=str(uuid.uuid4()), members={}, planDigest="a"*64,
                   renewal=dict(controlExpiry=end, nodeExpiries=dict.fromkeys(b.SLOTS,end)))
        hosts = {}
        for index, slot in enumerate(b.SLOTS, 1):
            key = Ed25519PrivateKey.generate()
            cert = (x509.CertificateBuilder().issuer_name(x509.Name([])).subject_name(x509.Name([]))
                    .public_key(key.public_key()).serial_number(index).not_valid_before(now)
                    .not_valid_after(now+timedelta(hours=24)).sign(key,None))
            source = root/slot
            (source/"state").mkdir(parents=True)
            (source/"node-cert.pem").write_bytes(cert.public_bytes(Encoding.PEM))
            (source/"node-key.pem").write_bytes(key.private_bytes(Encoding.PEM,PrivateFormat.PKCS8,NoEncryption()))
            os.chown(source/"node-key.pem",1000,1000)
            (source/"state/peer-policy.json").write_bytes(slot.encode())
            node = "nod_"+str(index)*26
            doc["members"][slot] = dict(id=node, leaf=b.digest(cert.public_bytes(Encoding.DER)),
                                        policy=b.digest(slot.encode()), layout=dict(policyDirectory="/state"))
            hosts[source] = dict(tenant=doc["tenant"],epoch=doc["epoch"],node=node,
                                 configSource=str(source),stateSource=str(source/"state"))
        monkeypatch.setattr(node_fixed_host,"inspect_target",lambda path:(hosts[path],None))
        service = root/"service"
        service.write_text("[fixture]\ndbname=backup_fixture\nuser=root\n")
        monkeypatch.setenv("PGSERVICEFILE",str(service))
        raw = b.canonical(doc)
        with psycopg.connect(service="fixture") as c:
            c.execute("""
                CREATE SCHEMA sv_transition;
                CREATE SCHEMA inv;
                CREATE TABLE sv_transition.operations(operation text,scope text,phase text,digest text,predecessor text);
                CREATE TABLE sv_transition.fleet_foundings(operation text,scope text,approval bytea);
                CREATE TABLE sv_transition.transition_closures(operation text,archive bytea);
                CREATE TABLE inv.node_channels(node_id text,certificate_sha256 text,tenant_id text,
                      recovery_epoch text,enabled boolean,certificate_not_after timestamptz);
                CREATE TABLE inv.control_epoch(singleton boolean,epoch text)""")
            group = doc["tenant"]+"/"+doc["epoch"]
            c.execute("INSERT INTO inv.control_epoch VALUES(true,%s)",(doc["epoch"],))
            c.execute("INSERT INTO sv_transition.operations VALUES(%s,%s,'complete',%s,NULL)",
                      (doc["operation"],group,b.digest(raw)))
            c.execute("INSERT INTO sv_transition.fleet_foundings VALUES(%s,%s,%s)",(doc["operation"],group,raw))
            c.execute("INSERT INTO sv_transition.transition_closures VALUES(%s,%s)",(doc["operation"],b"closed"))
            for m in doc["members"].values():
                c.execute("INSERT INTO inv.node_channels VALUES(%s,%s,%s,%s,true,%s)",
                          (m["id"],m["leaf"],doc["tenant"],doc["epoch"],end))
        files = {}
        for slot in b.SLOTS:
            for role in (*b.ROLES,"db") if slot=="node3" else b.ROLES:
                options=dict(slot=slot,recipient=target,workerRoot=str(root/slot),service="fixture")
                name=b.DB if role=="db" else doc["members"][slot]["id"]+"-"+role+".tar"
                with (root/"wire").open("w+b") as spool:
                    b.produce(options,doc,raw,slot,role,spool)
                    spool.seek(0)
                    files[name]=b.receive(dest,name,spool)
                    assert b"PRIVATE KEY" not in (dest/name).read_bytes()
        print("11 age ciphertexts")
        bad = dict(files)
        bad.pop(b.DB)
        with pytest.raises(ValueError):
            b.draft(dest,identity,doc,bad,expires)
        one, two = sorted(k for k in files if k.endswith("config.tar"))[:2]
        original=(dest/one).read_bytes()
        for content in ((dest/two).read_bytes(),original[:-1]):
            (dest/one).write_bytes(content)
            with pytest.raises(ValueError):
                b.draft(dest,identity,doc,{**files,one:b.digest(content)},expires)
            assert not (dest/"backup.json").exists()
        (dest/one).write_bytes(original)
        pid=os.fork()
        if pid==0:
            def cut(stream, member, role):
                with b.tarfile.open(fileobj=stream,mode="r|") as tar:
                    for entry in tar:
                        if entry.name=="node-key.pem" and b"PRIVATE KEY" in tar.extractfile(entry).read():
                            os.kill(os.getpid(),signal.SIGKILL)
            b.inspect_tar=cut
            b.draft(dest,identity,doc,files,expires)
            os._exit(2)
        assert os.waitstatus_to_exitcode(os.waitpid(pid,0)[1])==-signal.SIGKILL
        assert {p.name for p in dest.iterdir()} == set(files)
        assert all(b"PRIVATE KEY" not in p.read_bytes() for p in dest.iterdir())
        print("SIGKILL after plaintext in memory: only ciphertext remains")
        data=b.draft(dest,identity,doc,files,expires)
        signer=Ed25519PrivateKey.generate()
        public=signer.public_key()
        pin=b.digest(public.public_bytes(Encoding.DER,PublicFormat.SubjectPublicKeyInfo))
        (cfg/"operator.pub").write_bytes(public.public_bytes(Encoding.PEM,PublicFormat.SubjectPublicKeyInfo))
        (cfg/"operator.spki-sha256").write_text(pin)
        with pytest.raises(ValueError):
            relay.sign(data,doc,Ed25519PrivateKey.generate(),pin,expires)
        signature=relay.sign(data,doc,signer,pin,expires)
        for _ in range(2):
            assert b.finish(dest,identity,doc,signature,cfg)==b.digest(data)
        assert (cfg/"first-release-inventories"/(doc["operation"]+".sha256")).read_text()==b.digest(data)
        print("verified all members, pg_restore, signature, pin and retry")
        # Reuse the same key and a new isolated custody directory for the whole pipe path.
        second = root/"via-relay"
        second.mkdir()
        (root/"approval").write_bytes(raw)
        endpoints = {}
        script = """
import sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import node_founding_backup as b
import node_fixed_host
b.TRUST=Path(sys.argv[2])
node_fixed_host.inspect_target=lambda path:(b.parse((path.parent/(path.name+".fixture")).read_bytes()),None)
b.endpoint(sys.argv[3:])
"""
        for slot in b.SLOTS:
            own = root/("trust-"+slot)
            own.mkdir()
            opt = dict(slot=slot, recipient=target, workerRoot=str(root/slot), service="fixture",
                       folder=str(second), identity=str(identity), expires=expires,
                       approval=str(root/"approval"), approvalSHA256=b.digest(raw))
            (own/"founding-backup.json").write_bytes(b.canonical(opt))
            (root/(slot+".fixture")).write_bytes(b.canonical(hosts[root/slot]))
            endpoints[slot]=[sys.executable,"-c",script,str(Path(b.__file__).parent),str(own)]
            if slot=="node4":
                (own/"first-release-inventories").mkdir()
                for f in ("operator.pub","operator.spki-sha256"):
                    (own/f).write_bytes((cfg/f).read_bytes())
        received = relay.collect(endpoints,doc,b.digest(raw),expires)
        tail=[b.digest(raw),"node4","all"]
        assert relay.contact(endpoints["node4"]+["draft",*tail],
                             b.canonical(b.parse(received)["backups"])) == received
        sig=relay.sign(received,doc,signer,pin,expires)
        assert relay.contact(endpoints["node4"]+["finish",*tail],sig).decode().strip()==b.digest(received)
        print("source to relay to custodian, draft retry and finish passed")
