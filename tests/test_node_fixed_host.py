"""Signed host observations never retry the standard layout after a failed fixed check."""
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
import node_fixed_host as host


def test_damaged_binding_still_selects_fixed_path(tmp_path):
    assert not host.marked(tmp_path)
    (tmp_path/"fixed-host.sig").write_bytes(b"damaged")
    assert host.marked(tmp_path)
    with pytest.raises(ValueError,match="unsupported signed fixed layout"):
        host.dispatch(SimpleNamespace(command="repair-current",worker_root=tmp_path))


def test_signed_observation_compares_runtime_twice(tmp_path,monkeypatch):
    import json
    from types import ModuleType

    phase=ModuleType("peer_policy_phase")
    phase.strict=json.loads
    nonces = []
    def verify(proof,cert,scope,*,nonce):
        assert cert == b"synthetic certificate" and scope["nodeId"] == "synthetic"
        nonces.append(nonce)
    phase.verify_floor=verify
    monkeypatch.setitem(sys.modules,"peer_policy_phase",phase)
    cert=tmp_path/"node-cert.pem"
    cert.write_bytes(b"synthetic certificate")
    binding={"node":"synthetic","tenant":"fixture","epoch":"scope","generation":7,"executable":"d"*64,
             "container":"b"*64,"configSource":str(tmp_path)}
    running=dict(running=True,restarting=False,status="running",started="first")
    views=[]
    def inspect(*args):
        return views.pop(0)
    monkeypatch.setattr(host,"inspect_target",inspect)
    monkeypatch.setattr(host,"secure",lambda path:path)
    proof=dict(servingPID=1,journalUID=1000,servingExecutableSHA256=binding["executable"])
    def exec_node(args,**kw):
        assert args[args.index("--fixed-layout-generation")+1]=="7"
        assert args[args.index("--tls-key")+1]=="/config/node-key.pem"
        return subprocess.CompletedProcess(args,0,json.dumps(proof).encode())
    monkeypatch.setattr(host.subprocess,"run",exec_node)
    views.extend([(binding,running)]*4)
    assert host.observe(tmp_path,"e"*64) == proof
    assert len(nonces) == 2 and nonces[0] != nonces[1] and nonces[1] == "e"*64
    views.extend([(binding,running),(binding,dict(running,started="other"))])
    with pytest.raises(ValueError,match="changed during observation"):
        host.observe(tmp_path,"e"*64)
    monkeypatch.setattr(host.subprocess,"run",lambda *a,**k:subprocess.CompletedProcess([],1,b""))
    views.append((binding,running))
    with pytest.raises(ValueError,match="fixed floor observation failed"):
        host.observe(tmp_path,"e"*64)


@pytest.mark.parametrize("observations, expected_error", [
    ([b"old", b"new", b"new"], None), ([b"other"], "unexpected journal floor"),
    ([b"old", b"old"], "did not publish expected floor"),
])
def test_restart_waits_only_for_exact_floor_publication(monkeypatch, observations, expected_error):
    import node_fixed_runtime as runtime
    values = iter(observations)
    from node_fixed_files import time
    clock = iter([0, 0.1, 0.2, 0.3] if expected_error is None else [0.0, 0.1, 2.1])
    monkeypatch.setattr(runtime, "journal_floor", lambda binding: next(values))
    monkeypatch.setattr(time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(time, "sleep", lambda duration: None)
    if expected_error is None:
        runtime.wait_for_published_floor({}, b"old", b"new")
    else:
        with pytest.raises(ValueError, match=expected_error):
            runtime.wait_for_published_floor({}, b"old", b"new")
