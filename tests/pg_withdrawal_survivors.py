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
        restored_login = make_conninfo(runtime_dsn, dbname=restored_db)
        with psycopg.connect(restored_login) as app:
            app.execute("SELECT set_config('inv.tenant_id',%s,false)", (tenant,))
            assert app.execute("SELECT has_table_privilege(current_user,'sv_transition.membership_withdrawals','DELETE')").fetchone() == (False,)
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
    reason = "two survivors" if len(fleet) == 2 else "verified restore required"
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
