"""Round-trip synthetic survivors' renewed channel material and PostgreSQL on a disposable runner."""
import io
import os
from pathlib import Path
import subprocess
import tarfile
from tempfile import TemporaryDirectory
from uuid import uuid4

import psycopg
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from inv.node_channels import node_uri, provision_channel
from inv.tooling import NodePrincipal
from lan_pki import ca_pair, issue, pem
from node_departure_receipt import canonical, digest
from node_finalization_release import age_authenticator
from node_fixed_backup import verify_private_backup
from psycopg.conninfo import make_conninfo


def archive(name, data):
    with io.BytesIO() as out:
        with tarfile.open(fileobj=out, mode="w") as tar:
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            entry.mode = 0o600
            tar.addfile(entry, io.BytesIO(data))
        return out.getvalue()


def verify_survivors(db, dsn, operator_dsn, runtime_dsn, tenant, epoch, origin, versions, withdrawal):
    from node_overlap_recovery import remaining_fleet

    fleet, tip = remaining_fleet(db, tenant, epoch, origin, versions)
    assert tip == withdrawal["receiptSha256"]
    assert withdrawal["removedNodeId"] not in fleet
    ca = ca_pair()
    assets = {}
    expected = []
    for node, prior in sorted(fleet.items()):
        principal = NodePrincipal(tenant, node)
        key = Ed25519PrivateKey.generate()
        cert = issue(*ca, key.public_key(), node_uri(principal, epoch), address="127.0.0.1")
        der = cert.public_bytes(serialization.Encoding.DER)
        version = provision_channel(db, principal, epoch=epoch, endpoint="https://fixture.invalid",
                                    certificate_der=der, expected_version=prior)
        assert version == prior + 1
        expected.append((node, version, digest(der)))
        # Keep the synthetic private leaf inside the encrypted configuration archive.
        config = pem(cert) + key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption())
        state = canonical(dict(node=node, version=version, receipt=tip))
        for role, name, data in (("config", "identity.pem", config), ("state", "channel.json", state)):
            assets[f"{node}-{role}.tar.age"] = archive(name, data)
    db.commit()
    assert os.environ["WITHDRAWAL_DISPOSABLE"] == "1"
    container = os.environ["WITHDRAWAL_PG_CONTAINER"]
    docker = ["docker", "exec", "-i", container]
    assets["control-db.dump.age"] = subprocess.check_output(
        docker + ["pg_dump", "-U", "postgres", "-Fc", "postgres"])
    query = """SELECT node_id,version,certificate_sha256 FROM inv.node_channels
               WHERE tenant_id=%s AND enabled ORDER BY node_id"""
    assert db.execute(query, (tenant,)).fetchall() == expected
    with TemporaryDirectory(dir="/root") as temp:
        directory = Path(temp)
        identity = directory / "identity"
        subprocess.run(["age-keygen", "-o", identity], check=True, stderr=subprocess.DEVNULL)
        recipient = subprocess.check_output(["age-keygen", "-y", identity]).decode().strip()
        decrypt = age_authenticator(identity)
        restored_db = "withdrawal_restore_" + uuid4().hex
        for name, plain in assets.items():
            output = directory / name
            ciphertext = subprocess.check_output(["age", "-r", recipient], input=plain)
            with os.fdopen(os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as stream:
                stream.write(ciphertext)
            verify_private_backup(directory, name, digest(ciphertext), authenticate=decrypt)
            recovered = subprocess.check_output(["age", "-d", "-i", identity, output])
            assert recovered == plain
            if name.endswith(".tar.age"):
                with tarfile.open(fileobj=io.BytesIO(recovered)) as tar:
                    entry, = tar.getmembers()
                    assert entry.isfile() and tar.extractfile(entry).read()
            else:
                subprocess.run(docker + ["createdb", "-U", "postgres", restored_db], check=True)
                subprocess.run(docker + ["pg_restore", "-U", "postgres", "--exit-on-error", "-d", restored_db],
                               input=recovered, check=True)
        with psycopg.connect(make_conninfo(dsn, dbname=restored_db)) as restored:
            assert restored.execute(query, (tenant,)).fetchall() == expected
            assert restored.execute("SELECT receipt->>'receiptSha256' FROM sv_transition.membership_withdrawals "
                                    "WHERE tenant=%s", (tenant,)).fetchone() == (tip,)
            assert restored.execute("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s",
                                    (tenant,)).fetchone() == (True,)
            assert restored.execute(
                "SELECT enabled FROM inv.project_nodes WHERE tenant_id=%s AND node_id=%s",
                (tenant, withdrawal["removedNodeId"]),
            ).fetchall() == [(False,)]
            with pytest.raises(psycopg.errors.CheckViolation, match="permanently withdrawn"):
                restored.execute(
                    "UPDATE inv.project_nodes SET enabled=true WHERE tenant_id=%s AND node_id=%s",
                    (tenant, withdrawal["removedNodeId"]),
                )
        restored_login = make_conninfo(runtime_dsn, dbname=restored_db)
        with psycopg.connect(restored_login) as app:
            app.execute("SELECT set_config('inv.tenant_id',%s,false)", (tenant,))
            assert app.execute("SELECT has_table_privilege(current_user,c.oid,'DELETE') FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='sv_transition' AND c.relname='membership_withdrawals'").fetchone() == (False,)
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                with app.transaction():
                    app.execute("DELETE FROM sv_transition.membership_withdrawals WHERE tenant=%s", (tenant,))
        # The role owns no tables but has the normal node-channel write grant.
        operator = make_conninfo(operator_dsn, dbname=restored_db)
        with psycopg.connect(operator) as app:
            app.execute("SELECT set_config('inv.tenant_id',%s,false)", (tenant,))
            with pytest.raises(psycopg.errors.CheckViolation, match="permanently withdrawn"):
                with app.transaction():
                    app.execute("UPDATE inv.node_channels SET enabled=true,version=version+1 WHERE tenant_id=%s AND node_id=%s",
                                (tenant, withdrawal["removedNodeId"]))
            assert app.execute("SELECT enabled FROM inv.node_channels WHERE node_id=%s",
                               (withdrawal["removedNodeId"],)).fetchone() == (False,)
        verify_clear(db, dsn, runtime_dsn, tenant, epoch, origin, withdrawal, expected, directory,
                     identity, {name:digest((directory/name).read_bytes()) for name in assets})


def verify_clear(db, dsn, runtime_dsn, tenant, epoch, origin, withdrawal, expected, directory, identity, inventory):
    from datetime import datetime, timedelta, timezone
    from node_transition_approval import TRUST
    from node_withdrawal_release import BACKUP, RESTORE, record_verified_restore
    reason = "two survivors" if len(expected) == 2 else "verified restore required"
    from inv.approvals import Principal
    from inv.containment import Containment
    from inv.containment_approvals import ControlApprovals
    from inv.db import Database
    runtime = Database(runtime_dsn, recovery_epoch=epoch)
    approvals = ControlApprovals(runtime)
    owner = Principal(tenant, "owner")
    version, = db.execute("SELECT version FROM inv.tenant_controls WHERE tenant_id=%s", (tenant,)).fetchone()
    db.commit()
    args = dict(expectedVersion=version, reasonCode="maintenance")
    proposal = approvals.propose(owner, dict(operation="clear", nodeId=None, **args), str(uuid4()))
    approval = proposal["approvalId"]
    for name, status in (("voter1", "pending"), ("voter2", "approved")):
        voter = Principal(tenant, name)
        challenge = approvals.challenge(voter, approval)
        assert approvals.decide(voter, approval, dict(challenge, decision="approve"), str(uuid4()))["status"] == status
    with pytest.raises(psycopg.errors.RaiseException, match=reason):
        Containment(runtime).change(owner, "clear", dict(args, approvalId=approval), str(uuid4()))
    assert db.execute("SELECT status FROM inv.containment_approvals WHERE approval_id=%s",
                      (approval,)).fetchone() == ("approved",)
    assert db.execute("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s", (tenant,)).fetchone() == (True,)

    if len(expected) == 2:
        return
    expires = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    members = []
    operation = str(uuid4())
    # Fixture inputs from the already completed per-node closure stage. No
    # grant or vote is inserted by the fixture. The real clear path owns both.
    with psycopg.connect(dsn) as fixtures:
        fixtures.execute("INSERT INTO sv_transition.operations(operation,scope,batch,plan_digest,digest,phase) VALUES(%s,%s,%s,'fixture',%s,'complete')",
                         (operation,tenant+'/'+epoch,'a'*64,'b'*64))
        for node, channel, certificate in expected:
            evidence = digest(canonical([operation,node,channel,certificate]))
            fixtures.execute("INSERT INTO sv_transition.closed_node_steps VALUES(%s,%s,%s,%s,%s)",
                             (operation,node,certificate,channel,evidence))
            fixtures.execute("UPDATE inv.nodes SET heartbeat_at=clock_timestamp(),clock_skew_seconds=0 WHERE tenant_id=%s AND node_id=%s",
                             (tenant,node))
            fixtures.execute("INSERT INTO inv.node_resource_snapshots VALUES(%s,%s,%s,%s,clock_timestamp(),'{}')",
                             (tenant,node,epoch,channel))
            members.append(dict(nodeId=node,channelVersion=channel,certificate=certificate,
                                operation=operation,closeEvidence=evidence))
    def signing_key(name):
        key = Ed25519PrivateKey.generate()
        folder = TRUST / name
        folder.mkdir()
        pub = key.public_key()
        (folder/"operator.pub").write_bytes(pub.public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo))
        (folder/"operator.spki-sha256").write_text(digest(pub.public_bytes(serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo)))
        return key
    bk, rk = signing_key("withdrawal-backup"), signing_key("withdrawal-restore")
    backup = dict(purpose=BACKUP, expires=expires, members=members, backups=inventory,
                  tenant=tenant,epoch=epoch,receiptSha256=withdrawal["receiptSha256"],
                  originalCommitSha256=origin,gateVersion=version)
    def record(document):
        b = canonical(document)
        r = canonical(dict(purpose=RESTORE, expires=expires, backupSha256=digest(b),
                           restored=inventory, receiptSha256=withdrawal["receiptSha256"]))
        return record_verified_restore(db, tenant=tenant,epoch=epoch,original_commit_sha256=origin,
                 directory=directory,recovery_identity=identity,backup_raw=b,
                 backup_signature=bk.sign(BACKUP.encode()+bytes(1)+b),restore_raw=r,
                 restore_signature=rk.sign(RESTORE.encode()+bytes(1)+r))
    with pytest.raises(ValueError,match="expired"):
        record(dict(backup,expires="2000-01-01T00:00:00+00:00"))
    with pytest.raises(ValueError,match="scope differs"):
        record(dict(backup,gateVersion=version+1))
    release = record(backup)
    db.commit()
    if os.environ.get("OVERLAP_ISOLATION_ONLY") == "1":
        from pg_overlap_isolation import check_approved_clear
        def try_clear():
            Containment(runtime).change(owner, "clear", dict(args, approvalId=approval), str(uuid4()))
        check_approved_clear(dsn, tenant, epoch, expected[0], withdrawal["receiptSha256"], try_clear)
        assert db.execute("SELECT used_by FROM sv_transition.withdrawal_releases WHERE digest=%s",
                          (release,)).fetchone() == (None,)
        db.commit()
    Containment(runtime).change(owner, "clear", dict(args, approvalId=approval), str(uuid4()))
    assert db.execute("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s",(tenant,)).fetchone() == (False,)
    assert db.execute("SELECT used_by::text FROM sv_transition.withdrawal_releases WHERE digest=%s",
                      (release,)).fetchone() == (approval,)
    from inv.errors import DomainError
    with pytest.raises(DomainError):
        Containment(runtime).change(owner,"clear",dict(args,approvalId=approval),str(uuid4()))
    # A consumed restore attests a particular withdrawal generation and live roster.
    # Revoking one survivor, or adding a channel nobody attested, invalidates it even
    # when a fresh clear quorum agrees.
    from inv.node_channels import revoke_channel
    def revoke_survivor(setup):
        device, channel_version, _ = expected[0]
        revoke_channel(setup, NodePrincipal(tenant,device), expected_version=channel_version)
    def add_channel(setup):
        principal = NodePrincipal(tenant, "nod_" + "Z"*26)
        setup.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch) VALUES(%s,%s,'offline',%s)",
                      (tenant,principal.node_id,epoch))
        leaf = issue(*ca_pair(), Ed25519PrivateKey.generate().public_key(), node_uri(principal,epoch), address="127.0.0.1")
        provision_channel(setup, principal, epoch=epoch, endpoint="https://fixture.invalid",
                          certificate_der=leaf.public_bytes(serialization.Encoding.DER), expected_version=0)
    for change, refusal in ((revoke_survivor,"survivor membership changed"),
                            (add_channel,"unrecognized active channel")):
        with psycopg.connect(dsn) as setup:
            setup.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
            current, = setup.execute("UPDATE inv.tenant_controls SET kill_switch=true,version=version+1 "
                                     "WHERE tenant_id=%s RETURNING version", (tenant,)).fetchone()
            change(setup)
        new_args = dict(expectedVersion=current, reasonCode="maintenance")
        new_approval = approvals.propose(owner, dict(operation="clear",nodeId=None,**new_args),
                                        str(uuid4()))["approvalId"]
        for name in ("voter1","voter2"):
            voter=Principal(tenant,name)
            challenge=approvals.challenge(voter,new_approval)
            approvals.decide(voter,new_approval,dict(challenge,decision="approve"),str(uuid4()))
        with pytest.raises(psycopg.errors.RaiseException,match=refusal):
            Containment(runtime).change(owner,"clear",dict(new_args,approvalId=new_approval),str(uuid4()))
        assert db.execute("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s",(tenant,)).fetchone()==(True,)
        assert db.execute("SELECT used_by::text FROM sv_transition.withdrawal_releases WHERE digest=%s",
                          (release,)).fetchone()==(approval,)
