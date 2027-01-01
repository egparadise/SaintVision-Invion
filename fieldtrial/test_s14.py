"""Field tests. Disposable roots, generated keys and no external connections."""
import os
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import Mock
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tests"))
import s14
from test_node_first_release_signing import pcs

@pytest.fixture(autouse=True)
def fixture_root(monkeypatch):
    monkeypatch.setattr(s14.relay, "protected", lambda path: path)


def test_resume_lost_return(pcs, monkeypatch):
    task=pcs.issue()
    source=pcs.waiting()
    raw=source.read_bytes()
    expected=s14.digest(raw)
    answers=[]
    def transport(cmd,data=b""):
        if cmd==["fixed","fetch",expected]:
            return raw
        assert cmd==["fixed","return",expected]
        answers.append(data)
        if len(answers)==1:
            raise TimeoutError
        pcs.publish(source.with_name("response.json"),data)
        return b""
    monkeypatch.setattr(s14,"run",transport)
    args=pcs.pc5,["fixed"],pcs.scope["node"],pcs.scope["batch"],expected
    with pytest.raises(TimeoutError):
        s14.sign(*args)
    monkeypatch.setattr(s14.signing,"sign",Mock(side_effect=AssertionError))
    s14.sign(*args)
    assert len(answers)==2 and answers[0]==answers[1]
    assert task.result(10)


def test_sign_wrong_binding_and_extra_key(pcs,monkeypatch):
    pcs.issue()
    raw=pcs.waiting().read_bytes()
    expected=s14.digest(raw)
    monkeypatch.setattr(s14,"run",lambda *args:raw)
    monkeypatch.setattr(s14.signing,"sign",Mock(side_effect=AssertionError))
    for k in ("batch","node","expected","extra"):
        args=dict(node=pcs.scope["node"],batch=pcs.scope["batch"],expected=expected)
        if k=="extra":
            d=pcs.pc5/("first-"+expected)
            d.mkdir(exist_ok=True)
            (d/"private.key").write_bytes(b"forbidden")
        else:
            args[k]="b"*64
        with pytest.raises(ValueError):
            s14.sign(pcs.pc5,["fixed"],**args)


def ticket(proposal,age=0):
    return s14.canonical(dict(body=dict(kind="install",issued=time.time()-age,proposal=proposal,
        count=5,remaining=3,closure=False),signature="1"*128))


def test_install5_fixed_command_and_expired_retry(tmp_path,monkeypatch):
    node="nod_"+"A"*26
    proposal=s14.digest(b"rotation")
    manifest=s14.canonical(dict(nodes=[dict(nodeId=node,proposalDigest=proposal)]))
    batch=s14.digest(manifest)
    folder=tmp_path/"renewal-node5"/batch
    source=folder/"inspect-install"
    source.mkdir(parents=True)
    (source/"rotation.json").write_bytes(b"rotation")
    (source/"batch.json").write_bytes(manifest)
    manager=Mock()
    monkeypatch.setattr(subprocess,"run",manager)
    check=folder/"install"/"fleet-check.json"
    check.parent.mkdir()
    check.write_bytes(ticket(proposal,61))
    raw=ticket(proposal)
    for invalid in (ticket(proposal,65),ticket("a"*64),s14.canonical({"privateKey":"invalid","body":{}})):
        with pytest.raises((ValueError,KeyError)):
            s14.install5(tmp_path,batch,node,invalid)
    extra=check.with_name("other.key")
    extra.write_bytes(b"forbidden")
    with pytest.raises(ValueError):
        s14.install5(tmp_path,batch,node,raw)
    extra.unlink()
    manager.assert_not_called()
    s14.install5(tmp_path,batch,node,raw)
    assert check.read_bytes()==raw
    manager.assert_called_once_with([sys.executable,s14.BASE/"tools/pc5_manager.py","renew","install",batch],
                                    stdin=subprocess.DEVNULL,check=True)
    with pytest.raises(ValueError):
        s14.install5(tmp_path,batch,node,ticket(proposal))


@pytest.mark.skipif(sys.platform!="linux",reason="Linux receipt publication")
def test_death_immediately_after_rename(tmp_path):
    path=tmp_path/"installed.json"
    code="""import os,stat,sys
from pathlib import Path
import s14
s14.relay.protected=lambda p:p
original=os.fsync
def cut(fd):
    if stat.S_ISDIR(os.fstat(fd).st_mode):
        os._exit(47)
    original(fd)
os.fsync=cut
s14.publish(Path(sys.argv[1]),b'receipt')
"""
    assert subprocess.run([sys.executable,"-c",code,str(path)],cwd=Path(__file__).parent).returncode==47
    assert s14.read(path)==b"receipt" and path.stat().st_nlink==1
    with pytest.raises(FileExistsError):
        s14.publish(path,b"other")
    assert s14.read(path)==b"receipt"
