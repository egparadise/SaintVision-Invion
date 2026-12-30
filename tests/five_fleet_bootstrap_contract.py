"""Exercise the actual packer on a fresh synthetic three-node snapshot."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from uuid import uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services/control-plane/src"))
from five_fleet_bootstrap import authority, pilot, prepare
from node_transition_material import check_material
from node_transition_approval import read_approval


def test_pack_three_switch_and_two_reservations(tmp_path, monkeypatch):
    import five_fleet_bootstrap as fixture
    # Only the CI process identity and environment are substituted. Use fresh keys and local test files.
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setattr(fixture.os,"getuid",lambda:0,raising=False)
    tenant, epoch = str(uuid4()), str(uuid4())
    old = authority("previous",10,expired=True)
    chain = pilot.pem(old[1])
    then = old[1].not_valid_before_utc + timedelta(hours=1)
    cp_key = Ed25519PrivateKey.generate()
    prefix = f"spiffe://saintvision.ai/tenant/{tenant}/"
    control = tmp_path/"control"/"current"
    control.mkdir(parents=True)
    old_cp = pilot.issue(*old,cp_key.public_key(),prefix+"control-plane/epoch/"+epoch,now=then)
    (control/"cert.pem").write_bytes(pilot.pem(old_cp))
    (control/"key.pem").write_bytes(pilot.private_pem(cp_key))
    (control/"ca.pem").write_bytes(chain)
    signer = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    request=dict(workspace=str(tmp_path),tenant=tenant,epoch=epoch,runId=uuid4().hex[:12],
                 database={"dsn":"postgresql://127.0.0.1/disposable"},nodes={},previousNodes={})
    for i in range(1,6):
        slot = "node"+str(i)
        identity = "nod_"+str(i)*26
        address = "127.0.0."+str(i)
        folder = tmp_path/slot/"config"
        folder.mkdir(parents=True)
        key = Ed25519PrivateKey.generate()
        cert = pilot.issue(*old,key.public_key(),prefix+"node/"+identity+"/epoch/"+epoch,address=address,now=then)
        request["nodes"][slot]=dict(nodeId=identity,config=str(folder),state=str(folder/"state"),address=address,hostPort=8443,endpoint=f"https://{address}:8443")
        request["previousNodes"][slot]=dict(certificateSha256=pilot.fingerprint(cert),channelVersion=1)
        (folder/"node-key.pem").write_bytes(pilot.private_pem(key))
        (folder/"node-cert.pem").write_bytes(pilot.pem(cert))
        (folder/"launch-signer.pub").write_bytes(signer)
        (folder/"state").mkdir()
        (folder/"state"/"peer-policy.json").write_text(json.dumps(dict(version=1)))
    exe = tmp_path/"synthetic-binary"
    exe.write_bytes(b"synthetic node only")
    result = prepare(request,{name:exe for name in ("cp", *request["nodes"])})
    home = tmp_path/"operator"
    trust = home/"bootstrap-trust"
    doc = read_approval((result/"approval.json").read_bytes(),(result/"approval.sig").read_bytes(),trust=trust)
    raw,batch,bundles = pilot._batch_material(home/"transition-bundle")
    check_material(doc,raw,batch,bundles,chain,signer,(trust/"operator.spki-sha256").read_text(),(trust/"login-ca.pem").read_bytes())
    assert set(doc["nodes"]) == {"node2","node3","node4"}
    assert set(doc["enrollments"]) == {"node1","node5"}
