"""Per-device routing is selected from the managed ledger before proof verification."""
import json
from types import SimpleNamespace
import sys
from pathlib import Path
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
from node_transition_closure import verify_device_finalization


@pytest.fixture
def proof(monkeypatch):
    calls=[]
    def verifier(version):
        def run(value,manifest,files):
            calls.append((version,bytes(manifest),files))
            if value.get("nodeSignature")!="sentinel":
                raise ValueError("validator refused proof")
            return version
        return SimpleNamespace(verify_finalized_attestation=run)
    monkeypatch.setitem(sys.modules,"worker_leaf_rotation",verifier("3"))
    monkeypatch.setitem(sys.modules,"fixed_worker_leaf_rotation",verifier("4"))
    state={"tenantId":"tenant","epoch":"epoch"}
    manifest=json.dumps(dict(nodeId="device",tenantId="tenant",recoveryEpoch="epoch")).encode()
    def check(selection,version,*,signature="sentinel",node="device"):
        rows=[("operations",),(),(selection,) if selection is not None else None]
        class Reader:
            def execute(self,sql,params=None):
                if "renewal_layouts" in sql:
                    assert params==("tenant/epoch","device")
                return SimpleNamespace(fetchone=lambda:rows.pop(0))
        value=dict(nodeId=node,schemaVersion="saintvision-node-finalized-attestation:"+version,nodeSignature=signature)
        return verify_device_finalization(Reader(),state,value,manifest,{"synthetic":True})
    return check,calls


@pytest.mark.parametrize("fixed,version",[(True,"4"),(False,"3")])
def test_matching_route_forwards_original_evidence(proof,fixed,version):
    check,calls=proof
    assert check(fixed,version)==version and calls[0][0]==version
    with pytest.raises(ValueError,match="validator refused"):
        check(fixed,version,signature="invalid")
    assert [r[0] for r in calls]==[version,version]


@pytest.mark.parametrize("selection,version",[(True,"3"),(False,"4"),(None,"4"),(None,"3"),(False,"1")])
def test_wrong_or_missing_layout_is_rejected_before_dispatch(proof,selection,version):
    check,calls=proof
    with pytest.raises(ValueError):
        check(selection,version)
    assert not calls


def test_other_device_proof_refused(proof):
    check,calls=proof
    with pytest.raises(ValueError):
        check(True,"4",node="other")
    assert not calls
