"""Replay public CI evidence only; no keys, SSH or live installation."""
import base64
from datetime import datetime
from io import BytesIO
from contextlib import contextmanager
import json
from pathlib import Path
import sys
import zipfile
from uuid import uuid4
import pytest

sys.path[:0]=[str(Path(__file__).parent),str(Path.cwd()/"tools"),str(Path.cwd()/"deploy/lan")]
import issuance_transfer as t
import node_bootstrap_issuance as init
import node_issuance_authority as authority
from cryptography.hazmat.primitives.serialization import load_pem_public_key

SAMPLES=Path(__file__).resolve().parents[3]/"review-final-candidate/candidate-17/renewal-pair-logs/53182631344"


def read(name):
    with zipfile.ZipFile(SAMPLES/("wire-1-"+name+".zip")) as z:
        return json.loads(z.read("public.json"))


def frames(*values):
    buf=BytesIO()
    for data in values:
        t.send(buf,data)
    buf.seek(0)
    return buf


@pytest.fixture
def case(monkeypatch,tmp_path):
    root=tmp_path/"public"
    ex=root/"issuance/exchange"
    ex.mkdir(parents=True)
    monkeypatch.setattr(t,"TRUST",root)
    monkeypatch.setattr(t,"EX",ex)
    for m in (t,init,t.regular):
        monkeypatch.setattr(m,"secure",lambda p:p)
    monkeypatch.setattr(t,"append",lambda path,data:path.open("xb").write(data))
    def public(folder,name,pin):
        pub=load_pem_public_key((folder/name).read_bytes())
        mark=(folder/pin).read_text()
        assert init.pin(pub)==mark
        return pub,mark
    monkeypatch.setattr(authority,"public_key",public)
    pins=read("pins")
    for n,v in pins["pins"].items():
        (root/"issuance"/n).write_bytes(v.encode())
    grant=read("setup")["grant"]
    tenant=json.loads(grant)["tenant"]
    home=root/"issuance/bootstrap"/tenant
    home.mkdir(parents=True)
    for n,v in dict(pins["book"],**{"installation.json":grant}).items():
        (home/n).write_bytes(v.encode())
    monkeypatch.setattr(t.boot,"clock",lambda:datetime.fromisoformat("2027-01-01T18:48:00+00:00"))
    one=read("renew-fresh")
    record=root/"issuance/regular"/tenant
    record.mkdir(parents=True)
    (record/"current.sha256").write_bytes(one["pin"].encode())
    for p in (record/"ca.pem",root/"issuance/renewal-ca.pem"):
        p.write_bytes(one["chain"].encode())
    second=json.loads(read("renew-two")["request"])["request"]
    monkeypatch.setattr(t.regular,"now",lambda:datetime.fromisoformat(second["created"]))
    leaves={n:row["current"] for n,row in second["nodes"].items()}
    leaves["CP"]=second["control"]
    return one["request"].encode(),read("proof-fresh")["proof"].encode(),t.canonical(
        dict(requestHash=one["digest"],leaves=leaves))


@pytest.mark.parametrize("slot",["root","issuer","temporary","seal"])
def test_roundtrip(slot,case,monkeypatch):
    raw=read(slot)["packet"].encode()
    nonce=t.parse(raw)["request"]["nonce"]
    reply=read(slot+"-reply")["ack"].encode()
    pending,answer=t.paths("bootstrap",nonce)
    pending.write_bytes(raw)
    output=BytesIO()
    t.serve("node2",frames(t.canonical(dict(mode="bootstrap",token=nonce)),reply),output)
    assert output.getvalue()==frames(raw,t.digest(reply).encode()).getvalue()
    assert answer.read_bytes()==reply
    opens=[]
    @contextmanager
    def link(role):
        opens.append(role)
        sent=BytesIO()
        yield frames(raw,t.digest(reply).encode()),sent
        assert sent.getvalue()==frames(t.canonical(dict(mode="bootstrap",token=nonce)),reply).getvalue()
    monkeypatch.setattr(t,"connection",link)
    answers=iter([t.digest(raw),"SEND"])
    monkeypatch.setattr("builtins.input",lambda _:next(answers))
    t.client("bootstrap",nonce)
    assert opens==["node2"]


def test_renewal(case):
    job=str(uuid4())
    (t.EX/job).mkdir()
    req,approval,response=case
    p=t.paths("request",job)
    p[0].write_bytes(req)
    def run(mode,*data):
        out=BytesIO()
        t.serve(t.MODES[mode],frames(t.canonical(dict(mode=mode,token=job)),*data),out)
        return out.getvalue()
    assert run("request")==frames(req).getvalue()
    p[2].write_bytes(response)
    assert run("issue",req,approval,b"GET")==frames(t.digest(req+approval).encode(),response).getvalue()
    assert run("import",approval,response)==frames(t.digest(approval+response).encode()).getvalue()
    with pytest.raises(ValueError):
        run("issue",req,read("proof-one")["proof"].encode(),b"GET")
    with pytest.raises(ValueError):
        run("import",approval,response.replace(b"BEGIN",b"XEGIN"))


@pytest.mark.parametrize("bad",[b"-----BEGIN PRIVATE KEY-----",b"AGE-SECRET-KEY-1",b"x"*65537,b""],ids=["pem","age","oversize","empty"])
def test_no_private_or_oversize(bad):
    with pytest.raises(ValueError):
        t.receive(BytesIO(base64.b64encode(bad)+b"\n"))


def test_mismatch(case):
    nonce=t.parse(read("root")["packet"].encode())["request"]["nonce"]
    for token in ("../operator.pk8",nonce+".ack","a"*63):
        with pytest.raises(ValueError):
            t.paths("bootstrap",token)
    packet,ack=t.paths("bootstrap",nonce)
    packet.write_bytes(read("root")["packet"].encode())
    for role in ("node2","node3"):
        with pytest.raises(ValueError):
            t.serve(role,frames(t.canonical(dict(mode="bootstrap",token=nonce)),read("issuer-reply")["ack"].encode()),BytesIO())
    assert not ack.exists()
    ack.write_bytes(b"different")
    with pytest.raises(ValueError):
        t.save(ack,b"replacement")
    assert ack.read_bytes()==b"different"


def test_client_renewal(case,monkeypatch):
    token=str(uuid4())
    (t.EX/token).mkdir()
    p=t.paths("request",token)
    req,proof,response=case
    opens=[]
    def step(mode,inputs,outputs,answers):
        @contextmanager
        def link(host):
            opens.append(host)
            sent=BytesIO()
            yield frames(*inputs),sent
            assert sent.getvalue()==frames(t.canonical(dict(mode=mode,token=token)),*outputs).getvalue()
        monkeypatch.setattr(t,"connection",link)
        it=iter(answers)
        monkeypatch.setattr("builtins.input",lambda _:next(it))
        t.client(mode,token)
    step("request",[req],[],[t.digest(req)])
    assert p[0].read_bytes()==req
    p[1].write_bytes(proof)
    step("issue",[t.digest(req+proof).encode(),response],[req,proof,b"GET"],["GET",t.digest(response)])
    assert p[2].read_bytes()==response
    step("import",[t.digest(proof+response).encode()],[proof,response],[])
    assert opens==["node3","node2","node3"]


def test_wrong_digest_writes_nothing(case,monkeypatch):
    token=str(uuid4())
    (t.EX/token).mkdir()
    @contextmanager
    def link(host):
        yield frames(case[0]),BytesIO()
    monkeypatch.setattr(t,"connection",link)
    monkeypatch.setattr("builtins.input",lambda _:"f"*64)
    with pytest.raises(ValueError):
        t.client("request",token)
    assert not list((t.EX/token).iterdir())


def test_no_link(case):
    import os
    p=t.EX/"request.json"
    p.write_bytes(case[0])
    os.link(p,t.EX/"second")
    with pytest.raises(ValueError):
        t.read(p)
