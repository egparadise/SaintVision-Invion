"""Field-only replay tests. Product signature and file ACL checks are stubbed here."""
import io
from pathlib import Path
from unittest.mock import patch
import pytest
import renewal_step as app
import pc5_renewal


def test_worker_replays_only_same_attempt(tmp_path):
    d = tmp_path
    (d/"completed").write_bytes(b"a")
    for name in pc5_renewal.PROPOSAL | {"rotation.json"}:
        (d/name).write_bytes(b"{}")
    raw = app.canonical({"nonce": "one"})
    with patch.object(app, "secure", lambda p:p), patch.object(app.relay, "protected", lambda p:p), \
         patch.object(app, "run", side_effect=[raw]) as sign, \
         patch.object(pc5_renewal, "result", side_effect=lambda data,*args:data) as check, \
         patch.object(app.sys, "stdout") as out:
        out.buffer=io.BytesIO()
        def fetch(attempt):
            app.worker_result("receipt",d,{"worker-root":str(d)},{"attempt":attempt},d,"finalize")
        fetch("a")
        fetch("a")
        assert out.buffer.getvalue()==raw*2 and sign.call_count==1 and check.call_count==2
        with pytest.raises(ValueError):fetch("b")
        check.side_effect=ValueError
        with pytest.raises(ValueError):fetch("a")
        assert out.buffer.getvalue()==raw*2


def test_manager_rechecks_publication_without_resigning(tmp_path):
    tail=["node5","a"*64,"finalize","n"]
    cache=tmp_path/"renewal-node5"/tail[1]/"results"/"attest-finalized.json"
    cache.parent.mkdir(parents=True)
    def manager(args):
        if args[1]=="attest-finalized":cache.write_bytes(b"{}")
    with patch.object(app,"manager",side_effect=manager) as m, patch.object(app.relay,"protected",lambda p:p):
        for _ in range(2):assert app.received(tmp_path,{},tail)==b"{}"
        assert [a.args[0][1] for a in m.call_args_list]==["export-finalize","attest-finalized","export-finalize"]
        m.side_effect=app.subprocess.CalledProcessError(1,["renew"])
        assert app.received(tmp_path,{},tail)==b"pending"
