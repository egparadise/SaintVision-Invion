"""Run on an isolated Linux host as root with a private mount namespace."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import node_fixed_files as files
import node_fixed_runtime as runtime
import node_signed_layout as layout
from node_created_start import initial_storage_floor
from node_fixed_relocation import snapshot, preserved_after_start


def certificate():
    key = Ed25519PrivateKey.generate()
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "test-node")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().issuer_name(name).subject_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now).not_valid_after(now + timedelta(hours=1))
            .sign(key, None))
    return cert.public_bytes(serialization.Encoding.PEM), hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()


def test_fixed_storage_first_start_renewal_and_replay(monkeypatch):
    assert os.geteuid() == 0
    with TemporaryDirectory(dir="/var/lib") as folder:
        base = Path(folder)
        monkeypatch.setattr(layout, "STORAGE_BASE", base/"sources")
        cid = "stc_" + "A"*26
        source = layout.STORAGE_BASE/cid
        source.mkdir(parents=True)
        config = base/"config"
        policies = config/"storage-by-cert"
        policies.mkdir(parents=True)
        os.chown(policies, 0, 1000)
        policies.chmod(0o750)
        state = config/"state"
        journal = state/"journal"
        journal.mkdir(parents=True, mode=0o700)
        os.chown(journal, 1000, 1000)
        def write(name, data):
            path = journal/name
            path.write_bytes(data)
            path.chmod(0o600)
            os.chown(path, 1000, 1000)
        write("identity.json", b"fixture")
        write(".peer-policy", b"floor")
        write("job", b"original")
        before = snapshot(state, startup=True)
        storage = dict(contributionId=cid, rootVersion=1, device=source.stat().st_dev, inode=source.stat().st_ino,
                       source=str(source), endpoint="https://127.0.0.2:8443")
        layout.check_storage_source(storage, config)
        source.rename(source.with_name("old"))
        source.symlink_to(source.with_name("old"), target_is_directory=True)
        with pytest.raises(OSError):
            layout.check_storage_source(storage, config)
        source.unlink()
        source.mkdir()
        with pytest.raises(ValueError, match="identity"):
            layout.check_storage_source(storage, config)
        source.rmdir()
        source.with_name("old").rename(source)
        doc = dict(storage=storage, tenant=str(uuid4()), epoch=str(uuid4()), node="nod_"+"B"*26)
        raw = layout.canonical(doc)
        (config/"transition-layout").mkdir()
        (config/"transition-layout/layout.json").write_bytes(raw)
        host = dict(configSource=str(config), configObject=[config.stat().st_dev, config.stat().st_ino],
                    layout=layout.digest(raw))
        old, first = certificate()
        (config/"node-cert.pem").write_bytes(old)
        files.publish_storage_policy(host, doc, 3, first)
        policy = files.storage_policy(doc, 3, first)
        pin = initial_storage_floor(host, {"storagePolicySHA256":layout.digest(policy)})
        channel = json.loads(policy)["channel"]
        ordered = {k:channel[k] for k in ("tenant_id","node_id","recovery_epoch","version","endpoint","certificate_sha256")}
        pin_bytes = json.dumps(dict(contributionId=cid, rootVersion=1, channelVersion=3,
            rootSha256=layout.digest(b"/contribution"),
            channelSha256=layout.digest(json.dumps(ordered, separators=(",",":")).encode()),
            policySha256=layout.digest(policy)), separators=(",",":")).encode()
        write(".storage-"+cid, pin_bytes)
        preserved_after_start(state, before, b"floor", storage=pin)
        write("job", b"changed")
        with pytest.raises(ValueError, match="job files"):
            preserved_after_start(state, before, b"floor", storage=pin)
        write("job", b"original")
        write(".storage-"+cid, b"other")
        with pytest.raises(ValueError, match="storage floor"):
            preserved_after_start(state, before, b"floor", storage=pin)
        leaf, second = certificate()
        manifest = dict(tenantId=doc["tenant"], nodeId=doc["node"], recoveryEpoch=doc["epoch"],
                        currentChannelVersion=3, targetChannelVersion=4,
                        currentNodeCertificateSHA256=first, nextNodeCertificateSHA256=second)
        target = dict(layout=raw.decode(), host=layout.canonical(host).decode())
        for _ in range(2):
            runtime.prepare_storage(target, manifest, {"node-cert.pem":leaf})
        current = policies/(second+".json")
        assert current.read_bytes() == files.storage_policy(doc, 4, second)
        assert stat.S_IMODE(current.stat().st_mode) == 0o400 and current.stat().st_uid == 1000
        assert (policies/(first+".json")).read_bytes() == policy
        with pytest.raises(ValueError, match="existing storage policy"):
            files.publish_storage_policy(host, doc, 5, second)
        with pytest.raises(ValueError, match="channel renewal"):
            runtime.prepare_storage(target, dict(manifest, nextNodeCertificateSHA256=first), {"node-cert.pem":old})
        assert current.read_bytes() == files.storage_policy(doc, 4, second)
        runtime.prepare_storage({"layout":"{}"}, {}, {})
