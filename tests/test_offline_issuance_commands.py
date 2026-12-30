"""Exercise actual ceremony CLI parsers with one altered public condition at a time."""
import hashlib
import json
import os
import sys
from datetime import datetime,timedelta,timezone
from pathlib import Path
from uuid import uuid4

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import NameOID

R3=Path(__file__).resolve().parents[1]/"contracts/proposed/fleet5-node-ca-r3"
sys.path.insert(0,str(R3))
import ceremony
import expiry
import issuance_gate as gate
import prepare_leaf as leaf

pem=serialization.Encoding.PEM
der=serialization.Encoding.DER
sha=gate.sha
new_key=Ed25519PrivateKey.generate
protected_path=gate.installed


class Fixture:
    def __init__(self,base,patch):
        self.base=base
        self.now=datetime.now(timezone.utc).replace(microsecond=0)
        self.patch=patch
        self.keys={role:new_key() for role in ("root","issuer","approval","login","policy","CP","1","2","3","4","5")}
        self.password=b"synthetic-test-only-separate-key"
        self.trust=base/"independent"
        self.trust.mkdir()
        patch.setattr(gate,"TRUST",self.trust)
        patch.setattr(gate,"installed",lambda name:self.trust/name)
        patch.setattr("getpass.getpass",lambda *_:self.password.decode())
        key=self.keys["approval"].public_key()
        (self.trust/"operator.pub").write_bytes(key.public_bytes(pem,serialization.PublicFormat.SubjectPublicKeyInfo))
        (self.trust/"operator.spki-sha256").write_text(gate.spki(key))
        self.plan=json.loads((R3/"plan.json").read_bytes())
        self.reference=str(uuid4())
        self.plan.update(state="APPROVED",activation="AUTHORIZED",approvalRef=self.reference,
                         keyPins={r:gate.spki(k.public_key()) for r,k in self.keys.items()})
        self.root=self.ca("root",1)
        self.issuer=self.ca("issuer",0)
        self.output=base/"issued.pem"
        self.root_path=self.file("root.pem",self.root.public_bytes(pem))
        self.issuer_csr=self.csr("issuer","SaintVision node issuer")
        self.root_key=self.private("encrypted.key","root")
        self.issuer_key=self.private("issuer.key","issuer")
        self.chain=self.file("chain.pem",self.issuer.public_bytes(pem)+self.root.public_bytes(pem))
        self.plan["newAuthorityPin"]=sha(self.chain.read_bytes())
        self.ids={r:"nod_"+r*26 for r in ("1","2","3","4","5")}
        self.ids["CP"]="control-plane"
        self.csrs={r:self.csr(r,self.ids[r]) for r in self.ids}
        self.leaves={}
        self.inventory={}
        self.policies={}
        self.rows=[]
        for role,nid in self.ids.items():
            cert=self.issue(role)
            self.leaves[role]=self.file(role+".pem",cert.public_bytes(pem))
            self.inventory[role]=dict(pin=leaf.fingerprint(cert),uri=self.uri(role))
            if role!="CP":
                self.policy(role,self.now+timedelta(days=5))
            if role in ("1","5"):
                self.rows.append(dict(pc=int(role),ip="192.0.2."+role,nodeId=nid,tenant=self.plan["tenant"],
                                 epoch=self.plan["epoch"],csrSHA256=sha(self.csrs[role].read_bytes()),
                                 spkiSHA256=gate.spki(self.keys[role].public_key())))
            elif role!="CP":
                next(n for n in self.plan["rotation"] if n["pc"]==int(role))["pin"]=leaf.fingerprint(cert)
        self.plan["previousControl"]=self.inventory["CP"]["pin"]

    def file(self,name,raw):
        p=self.base/name;p.write_bytes(raw);return p

    def private(self,name,role):
        return self.file(name,self.keys[role].private_bytes(pem,serialization.PrivateFormat.PKCS8,
                                                            serialization.BestAvailableEncryption(self.password)))

    def csr(self,role,name,key=None):
        key=key or self.keys[role]
        req=x509.CertificateSigningRequestBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,name)])).sign(key,None)
        return self.file(role+".csr",req.public_bytes(pem))

    def ca(self,role,depth,*,days=180,sign=True,crl=True):
        key=self.keys[role]; name=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,role)])
        issuer=self.root.subject if role=="issuer" else name
        return (x509.CertificateBuilder().subject_name(name).issuer_name(issuer).serial_number(x509.random_serial_number())
                .public_key(key.public_key()).not_valid_before(self.now-timedelta(minutes=1)).not_valid_after(self.now+timedelta(days=days,minutes=-1))
                .add_extension(x509.BasicConstraints(True,depth),True)
                .add_extension(x509.KeyUsage(False,False,False,False,False,sign,crl,None,None),True).sign(self.keys["root"],None))

    def uri(self,role):
        suffix="control-plane" if role=="CP" else "node/"+self.ids[role]
        return f'spiffe://saintvision.ai/tenant/{self.plan["tenant"]}/{suffix}/epoch/{self.plan["epoch"]}'

    def issue(self,role,*,when=None,key=None,ca=None,signer=None,days=None):
        return leaf.issue(signer or self.keys["issuer"],ca or self.issuer,(key or self.keys[role]).public_key(),
                          self.uri(role),address=None if role=="CP" else "192.0.2."+role,
                          now=when or self.now,valid_for=timedelta(days=days or 6,minutes=-5))

    def policy(self,role,end):
        self.policies[role]=self.file(role+".json",json.dumps(dict(expiresAt=end.isoformat())).encode())
        self.inventory[role]["policy"]=sha(self.policies[role].read_bytes())

    def grant(self,action,bindings):
        raw=json.dumps(dict(purpose=gate.DOMAIN[:-1].decode(),state="APPROVED",activation="AUTHORIZED",action=action,
                            deferredEnrollment=self.plan.get("deferredEnrollment",[]),keyPins=self.plan["keyPins"],bindings=bindings,approvalRef=self.reference,expires=(self.now+timedelta(hours=1)).isoformat())).encode()
        (self.trust/"issuance-grant.json").write_bytes(raw)
        (self.trust/"issuance-grant.sig").write_bytes(self.keys["approval"].sign(gate.DOMAIN+raw))

    def invoke(self,fn,args):
        self.patch.setattr(sys,"argv",["command",*map(str,args)])
        return fn()

    def sign_args(self):
        root=x509.load_pem_x509_certificate(self.root_path.read_bytes())
        csr=x509.load_pem_x509_csr(self.issuer_csr.read_bytes())
        bindings=dict(request=sha(self.issuer_csr.read_bytes()),root=sha(root.public_bytes(der)),issuer=gate.spki(csr.public_key()))
        self.grant("sign-issuer",bindings)
        return ["sign-issuer",self.base,self.issuer_csr,bindings["request"],bindings["root"],self.output]

    def leaf_args(self,slot):
        plan=self.file("private-plan",json.dumps(self.plan).encode())
        reservations=self.file("reservations",json.dumps(self.rows).encode())
        bindings=dict(plan=sha(plan.read_bytes()),chain=sha(self.chain.read_bytes()),
                      reservations=sha(reservations.read_bytes()) if slot in ("1","5") else None,slot=slot)
        self.grant("leaf",bindings)
        args=[slot,self.csrs[slot],self.chain,self.issuer_key,self.output,bindings["chain"],"--plan",plan,
              "--approved-plan-sha256",bindings["plan"]]
        if bindings["reservations"]:
            args+=["--reservation",reservations,"--approved-reservation-sha256",bindings["reservations"]]
        else:
            args+=["--old-leaf",self.leaves[slot]]
        return args

    def alert_args(self):
        raw=json.dumps(dict(chain=sha(self.chain.read_bytes()),roles=self.inventory)).encode()
        path=self.file("inventory",raw)
        (self.trust/"expiry-inventory.sha256").write_text(sha(raw))
        args=["--chain",self.chain,"--inventory",path]
        for role,path in self.leaves.items(): args+=["--leaf",role,path]
        for role,path in self.policies.items(): args+=["--policy",role,path]
        return args


@pytest.fixture
def f(tmp_path,monkeypatch):
    return Fixture(tmp_path,monkeypatch)


@pytest.mark.parametrize("case,error",[
    ("request-pin","Approved issuer request digest differs"),("root-pin","Approved root pin differs"),
    ("custody","Root custody mismatch"),("crl","Unexpected CA profile"),("ca-days","Unexpected CA profile"),
    ("same-key","Root and issuing keys must differ"),("key-cert-sign","Unexpected CA profile"),
])
def test_sign_issuer_denies(f,case,error):
    if case in ("crl","ca-days","key-cert-sign"):
        f.root_path.write_bytes(f.ca("root",1,crl=case!="crl",sign=case!="key-cert-sign",days=366 if case=="ca-days" else 180).public_bytes(pem))
    if case=="custody": f.private("encrypted.key","approval")
    if case=="same-key": f.csr("issuer","SaintVision node issuer",f.keys["root"])
    args=f.sign_args()
    if case=="request-pin": args[3]="0"*64
    if case=="root-pin": args[4]="0"*64
    with pytest.raises(ValueError,match=error): f.invoke(ceremony.main,args)
    assert not f.output.exists()
    assert not list(f.base.glob("issued-*"))


def test_duplicate_issuer_request(f):
    args=f.sign_args()
    f.invoke(ceremony.main,args)
    second=f.base/"duplicate.pem"
    with pytest.raises(ValueError,match="Issuing public key already reserved"): f.invoke(ceremony.main,[*args[:-1],second])
    assert not second.exists()


@pytest.mark.parametrize("case,error",[
    ("hold","Issuance is on HOLD"),("plan-hash","Private plan differs"),("old-pin","Historical certificate pin differs"),
    ("continuity","Historical public key differs"),("both","Historical certificate pin differs"),("chain-pin","Approved authority differs"),
    ("reservations","Reservation digest differs"),("csr","Reservation does not match"),("spki","Reserved public key differs"),
    ("issuer-key","Issuing key mismatch"),("issuer-window","Authority outside lifecycle window"),
    ("issuer-containment","Issuer exceeds root validity"),
    ("pathlen","Unexpected CA profile"),("duplicate","Reservation collision"),("wrong-chain-in-plan","Approved plan authority differs"),
    ("role-overlap","Issuance role key mismatch"),("lifetime","Approved leaf lifetime exceeds program contract"),
])
def test_prepare_leaf_denies(f,case,error):
    slot="2" if case in ("old-pin","continuity","both") else "1"
    if case=="lifetime": f.plan["leafMaxSeconds"]=518401
    if case=="hold": f.plan["state"]="HOLD"
    if case=="old-pin": f.plan["rotation"][0]["pin"]="0"*64
    if case=="both": f.leaves["2"]=f.leaves["3"]
    if case=="continuity": f.csr(slot,f.ids[slot],new_key())
    if case=="csr": f.rows[0]["csrSHA256"]="0"*64
    if case=="spki": f.rows[0]["spkiSHA256"]="0"*64
    if case=="issuer-key": f.private("issuer.key","approval")
    if case in ("issuer-window","pathlen","issuer-containment"):
        ca=f.ca("issuer",1 if case=="pathlen" else 0,days={"issuer-window":44,"issuer-containment":181}.get(case,180))
        f.chain.write_bytes(ca.public_bytes(pem)+f.root.public_bytes(pem))
        f.plan["newAuthorityPin"]=sha(f.chain.read_bytes())
    if case=="duplicate": f.rows[1]["nodeId"]=f.rows[0]["nodeId"]
    if case=="wrong-chain-in-plan": f.plan["newAuthorityPin"]="0"*64
    if case=="role-overlap": f.plan["keyPins"]["login"]=f.plan["keyPins"]["issuer"]
    args=f.leaf_args(slot)
    if case=="plan-hash": args[args.index("--approved-plan-sha256")+1]="0"*64
    if case=="chain-pin": args[5]="0"*64
    if case=="reservations": args[-1]="0"*64
    with pytest.raises(ValueError,match=error): f.invoke(leaf.main,args)
    assert not f.output.exists()


def test_leaf_duration_including_backdate(f):
    f.invoke(leaf.main,f.leaf_args("1"))
    cert=x509.load_pem_x509_certificates(f.output.read_bytes())[0]
    assert (cert.not_valid_after_utc-cert.not_valid_before_utc)==timedelta(hours=72)


@pytest.mark.parametrize("case,error",[
    ("pin","Leaf pin differs"),("uri","Leaf identity differs"),("missing","Incomplete fleet"),
    ("inventory","Installed inventory pin differs"),("future","Leaf outside validity"),
    ("unrelated","Leaf issuer differs"),("repeat-root","Repeated CA key"),("policy","Installed policy digest differs"),
])
def test_expiry_denies(f,case,error,capsys):
    if case=="pin": f.inventory["2"]["pin"]="0"*64
    if case=="uri": f.inventory["2"]["uri"]+="x"
    if case=="missing": del f.leaves["2"]
    if case in ("future","unrelated"):
        cert=(f.issue("2",when=f.now+timedelta(days=2)) if case=="future" else
              f.issue("2",ca=f.root,signer=f.keys["root"]))
        f.leaves["2"].write_bytes(cert.public_bytes(pem))
        f.inventory["2"]["pin"]=leaf.fingerprint(cert)
    if case=="repeat-root": f.chain.write_bytes(f.root.public_bytes(pem)*2)
    if case=="policy": f.policies["2"].write_bytes(b"{}")
    args=f.alert_args()
    if case=="inventory": (f.trust/"expiry-inventory.sha256").write_text("0"*64)
    assert f.invoke(expiry.main,args)==2
    assert error in capsys.readouterr().err
    assert not f.output.exists()


@pytest.mark.parametrize("item,days,level",[("CA",89,1),("CA",59,2),("leaf",2,1),("leaf",0.75,2),
                                           ("policy",2,1),("policy",0.75,2)])
def test_expiry_threshold(f,item,days,level,capsys):
    if item=="CA":
        f.issuer=f.ca("issuer",0,days=days)
        f.chain.write_bytes(f.issuer.public_bytes(pem)+f.root.public_bytes(pem))
    elif item=="leaf":
        cert=f.issue("CP",days=days)
        f.leaves["CP"].write_bytes(cert.public_bytes(pem))
        f.inventory["CP"]["pin"]=leaf.fingerprint(cert)
    else:
        f.policy("2",f.now+timedelta(days=days))
    assert f.invoke(expiry.main,f.alert_args())==level
    label={"CA":"CA","leaf":"CP","policy":"policy-2"}[item]
    assert label+" "+("WARN" if level==1 else "CRITICAL") in capsys.readouterr().out
    assert not f.output.exists()


def test_healthy_complete_inventory(f):
    assert f.invoke(expiry.main,f.alert_args())==0


def test_isolated_client_identity_refusal(f):
    import subprocess
    result=subprocess.run([sys.executable,str(R3/"rehearse.py")],capture_output=True,text=True)
    assert result.returncode==0,result.stderr
    assert "PASS reject client identity: peer binding refused" in result.stdout
    assert not f.output.exists()


@pytest.mark.parametrize("borrowed",["issuer","root","2"])
def test_new_device_cannot_borrow_a_registered_key(f,borrowed):
    key=f.keys[borrowed]
    f.csr("1",f.ids["1"],key)
    f.rows[0].update(csrSHA256=sha(f.csrs["1"].read_bytes()),spkiSHA256=gate.spki(key.public_key()))
    with pytest.raises(ValueError,match="Issuance role key mismatch"): f.invoke(leaf.main,f.leaf_args("1"))
    assert not f.output.exists()


def test_activation_required_independently_of_state(f):
    f.plan["activation"]="NOT_AUTHORIZED"
    with pytest.raises(ValueError,match="Issuance is on HOLD"): f.invoke(leaf.main,f.leaf_args("2"))
    assert not f.output.exists()


@pytest.mark.parametrize("case,error", [
    ("signature", "Independent issuance signature rejected"),
    ("expires", "Independent issuance approval expired"),
    ("bindings", "Independent issuance bindings mismatch"),
    ("action", "Independent issuance action mismatch"),
    ("reference", "Invalid issuance approval reference"),
    ("pin", "Installed approval key mismatch"),
    ("purpose", "Independent issuance purpose mismatch"),
    ("issuer-role", "Issuance role key mismatch"),
    ("leaf-authority", "Issuance role key mismatch"),
])
def test_independent_grant_at_command(f,case,error):
    sign = case == "issuer-role"
    args = f.sign_args() if sign else f.leaf_args("1")
    if case == "leaf-authority":
        f.plan["keyPins"]["issuer"] = gate.spki(new_key().public_key())
        args = f.leaf_args("1")
    grant_file = f.trust/"issuance-grant.json"
    grant = json.loads(grant_file.read_bytes())
    if case == "expires": grant["expires"] = (f.now-timedelta(seconds=1)).isoformat()
    if case == "bindings": grant["bindings"]["slot"] = "5"
    if case == "action": grant["action"] = "sign-issuer"
    if case == "reference": grant["approvalRef"] = "invalid"
    if case == "purpose": grant["purpose"] += "/other"
    if case == "issuer-role": grant["keyPins"]["root"] = gate.spki(new_key().public_key())
    data=json.dumps(grant).encode()
    grant_file.write_bytes(data)
    key = new_key() if case=="signature" else f.keys["approval"]
    (f.trust/"issuance-grant.sig").write_bytes(key.sign(gate.DOMAIN+data))
    if case=="pin": (f.trust/"operator.spki-sha256").write_text("0"*64)
    with pytest.raises(ValueError,match=error):
        f.invoke(ceremony.main if sign else leaf.main,args)
    assert not f.output.exists()
    assert not list(f.base.glob("issued-*"))


def test_generation_binds_new_directory(f):
    destination=f.base/"fresh"
    f.grant("root",{"directory":str((f.base/"other").resolve())})
    with pytest.raises(ValueError,match="Independent issuance bindings mismatch"):
        f.invoke(ceremony.main,["root",destination])
    assert not destination.exists()


@pytest.mark.parametrize("case,error", [
    ("chain","Installed authority differs"),
    ("profile","Unexpected CA profile"),
    ("policy-end","Policy outlives leaf"),
])
def test_expiry_rejects_bad_authority_or_policy(f,case,error,capsys):
    if case=="policy-end":
        f.policy("2",f.now+timedelta(days=7))
    if case=="profile":
        f.chain.write_bytes(f.ca("issuer",0,sign=False).public_bytes(pem)+f.root.public_bytes(pem))
    args=f.alert_args()
    if case=="chain":
        inventory=f.base/"inventory"
        data=json.loads(inventory.read_bytes())
        data["chain"]="0"*64
        raw=json.dumps(data).encode()
        inventory.write_bytes(raw)
        (f.trust/"expiry-inventory.sha256").write_text(sha(raw))
    assert f.invoke(expiry.main,args)==2
    assert error in capsys.readouterr().err
    assert not f.output.exists()

@pytest.mark.skipif(sys.platform != "linux" or not (
                    os.environ.get("DISPOSABLE_ISSUANCE_RUNNER") == "1" or
                    (os.environ.get("GITHUB_ACTIONS") == "true" and
                     os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted")),
                    reason="requires a disposable Linux runner for protected-file ownership")
def test_command_rejects_nonroot_trust_file(f):
    import os
    import subprocess
    # A real root-owned directory under /etc on the disposable CI runner.
    path=Path("/etc")/("sv-fixture-"+str(uuid4()))
    args=f.leaf_args("1")
    paths=list(f.trust.iterdir())
    subprocess.run(["sudo","install","-d","-m","0755",path],check=True)
    try:
        for public in paths:
            subprocess.run(["sudo","install","-m","0644",public,path/public.name],check=True)
        f.patch.setattr(gate,"TRUST",path)
        f.patch.setattr(gate,"installed",protected_path)
        owner=os.getuid() or 65534
        subprocess.run(["sudo","chown",str(owner),path/"operator.pub"],check=True)
        with pytest.raises(ValueError,match="Insecure issuance approval installation"):
            f.invoke(leaf.main,args)
        assert not f.output.exists()
    finally:
        for public in paths:
            subprocess.run(["sudo","unlink",path/public.name],check=False)
        subprocess.run(["sudo","rmdir",path],check=True)

def test_offline_four_can_issue_before_fifth_device_exists(f):
    f.plan["deferredEnrollment"]=["5"]
    f.plan["keyPins"]["5"]=None
    f.rows[1].update(csrSHA256=None,spkiSHA256=None)
    f.invoke(leaf.main,f.leaf_args("1"))
    assert x509.load_pem_x509_certificate(f.output.read_bytes()).public_key()==f.keys["1"].public_key()
    f.output=f.base/"fifth.pem"
    with pytest.raises(ValueError,match="Deferred device cannot receive a certificate"):
        f.invoke(leaf.main,f.leaf_args("5"))
    assert not f.output.exists()


def test_deferral_requires_independent_grant(f):
    f.plan["deferredEnrollment"]=["5"]
    f.plan["keyPins"]["5"]=None
    f.rows[1].update(csrSHA256=None,spkiSHA256=None)
    args=f.leaf_args("1")
    path=f.trust/"issuance-grant.json"
    grant=json.loads(path.read_bytes())
    del grant["deferredEnrollment"]
    raw=json.dumps(grant).encode()
    path.write_bytes(raw)
    (f.trust/"issuance-grant.sig").write_bytes(f.keys["approval"].sign(gate.DOMAIN+raw))
    with pytest.raises(ValueError,match="Deferred enrollment approval differs"):
        f.invoke(leaf.main,args)
    assert not f.output.exists()


def test_grant_and_plan_must_name_same_approval(f):
    args=f.leaf_args("1")
    path=f.trust/"issuance-grant.json"
    grant=json.loads(path.read_bytes())
    grant["approvalRef"]=str(uuid4())
    raw=json.dumps(grant).encode()
    path.write_bytes(raw)
    (f.trust/"issuance-grant.sig").write_bytes(f.keys["approval"].sign(gate.DOMAIN+raw))
    with pytest.raises(ValueError,match="Plan approval reference differs"):
        f.invoke(leaf.main,args)
    assert not f.output.exists()


def test_issued_leaf_must_have_requested_usage(f,monkeypatch):
    # Inject a defective issuer result: only EKU differs from the requested node
    # profile. The real CLI must validate that result before publishing the PEM.
    from cryptography.x509.oid import ExtendedKeyUsageOID
    issue=leaf.issue
    def wrong_usage(key,issuer,public,uri,**kwargs):
        cert=issue(key,issuer,public,uri,**kwargs)
        builder=(x509.CertificateBuilder().issuer_name(cert.issuer).subject_name(cert.subject)
                 .public_key(public).serial_number(cert.serial_number)
                 .not_valid_before(cert.not_valid_before_utc).not_valid_after(cert.not_valid_after_utc))
        for ext in cert.extensions:
            value=x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]) if isinstance(ext.value,x509.ExtendedKeyUsage) else ext.value
            builder=builder.add_extension(value,ext.critical)
        return builder.sign(key,None)
    monkeypatch.setattr(leaf,"issue",wrong_usage)
    with pytest.raises(ValueError,match="Issued leaf usage differs"):
        f.invoke(leaf.main,f.leaf_args("2"))
    assert not f.output.exists()


@pytest.mark.parametrize("revision", [1, 2])
def test_legacy_authority_plan_cannot_authorize_issuance(f, revision):
    args = f.leaf_args("2")
    plan = Path(args[args.index("--plan") + 1])
    plan.write_text(json.dumps({"schema": "legacy-authority-plan", "revision": revision,
                                "status": "HOLD", "activation": "NOT_AUTHORIZED", "fixture": True}))
    pin = sha(plan.read_bytes())
    args[args.index("--approved-plan-sha256") + 1] = pin
    f.grant("leaf", dict(plan=pin, chain=sha(f.chain.read_bytes()), reservations=None, slot="2"))
    with pytest.raises(ValueError, match="Reviewed R3 issuance plan required"):
        f.invoke(leaf.main, args)
    assert not f.output.exists()
