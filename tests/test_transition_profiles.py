import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

import pytest
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import NameOID

R3 = Path(__file__).resolve().parents[1] / "contracts/proposed/fleet5-node-ca-r3"
sys.path.insert(0,str(R3))
import ceremony
import expiry
from prepare_leaf import reservation_set


def test_repository_plan_contains_only_reproducible_synthetic_fleet_values():
    plan = json.loads((R3 / "plan.json").read_text())
    assert (plan["state"], plan["activation"]) == ("HOLD", "NOT_AUTHORIZED")
    assert plan["tenant"] == "00000000-0000-4000-8000-000000000001"
    assert plan["epoch"] == "00000000-0000-4000-8000-000000000002"
    assert plan["unmappedRow"] == "nod_" + "9" * 26
    for node in plan["rotation"] + plan["enrollment"]:
        slot = node["pc"]
        assert node["ip"] == f"192.0.2.{slot}"
        if slot in (2, 3, 4):
            assert node["id"] == "nod_" + str(slot) * 26
            assert node["pin"] == hashlib.sha256(f"synthetic-r3-fixture/node-{slot}".encode()).hexdigest()
        else:
            assert node["id"] is None
    assert plan["previousControl"] == hashlib.sha256(b"synthetic-r3-fixture/control").hexdigest()
    assert plan["newAuthorityPin"] is None


@pytest.mark.parametrize("sign,days,valid", [(True,365,True),(False,365,False),(True,366,False)])
def test_ca_profile(sign,days,valid):
    key = Ed25519PrivateKey.generate()
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,"fixture")])
    start = datetime.now(timezone.utc)-timedelta(minutes=1)
    cert = (x509.CertificateBuilder().public_key(key.public_key()).subject_name(name).issuer_name(name)
            .serial_number(1).not_valid_before(start).not_valid_after(start+timedelta(days=days))
            .add_extension(x509.BasicConstraints(True,1),True)
            .add_extension(x509.KeyUsage(False,False,False,False,False,sign,True,None,None),True)
            .sign(key,None))
    if valid:
        ceremony.validate_ca(cert,1,datetime.now(timezone.utc))
    else:
        with pytest.raises(ValueError):
            ceremony.validate_ca(cert,1,datetime.now(timezone.utc))


def test_duplicates_across_reservations():
    plan = json.loads((R3/"plan.json").read_text())
    def h(s): return hashlib.sha256(s.encode()).hexdigest()
    rows = [dict(pc=e["pc"],ip=e["ip"],tenant=plan["tenant"],epoch=plan["epoch"],
                 nodeId="nod_"+str(e["pc"])*26,csrSHA256=h(str(e["pc"])),
                 spkiSHA256=h(e["ip"])) for e in plan["enrollment"]]
    assert set(reservation_set(rows,plan)) == {1,5}
    for key in ("nodeId","spkiSHA256","csrSHA256","ip"):
        with pytest.raises(ValueError):
            reservation_set([rows[0],dict(rows[1],**{key:rows[0][key]})],plan)


def test_missing_fleet_is_critical(monkeypatch,tmp_path):
    inventory = tmp_path/"fixture.json"
    inventory.write_text("{}")
    monkeypatch.setattr(sys,"argv",["expiry","--chain","unused","--inventory",str(inventory),
                                   "--leaf","CP","unused","--policy-expiry","2030-01-01T00:00:00Z"])
    assert expiry.main() == 2

@pytest.mark.parametrize("case", ["no-signing-usage","overlong-root","duplicate-id"])
def test_offline_issuance_entrypoints_reject_invalid_inputs(tmp_path,case):
    import subprocess
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    def sha(raw):
        return hashlib.sha256(raw).hexdigest()

    def public_file(name,raw):
        path=tmp_path/name
        path.write_bytes(raw)
        return path

    def request(key,name):
        return (x509.CertificateSigningRequestBuilder()
                .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,name)]))
                .sign(key,None).public_bytes(serialization.Encoding.PEM))

    def reject(script,arguments,reason):
        result=subprocess.run([sys.executable,str(R3/script),*map(str,arguments)],cwd=tmp_path,
                              stdin=subprocess.DEVNULL,capture_output=True,text=True)
        assert result.returncode!=0
        assert result.stderr.rstrip().endswith("ValueError: "+reason)
        assert not (tmp_path/"issued.pem").exists()

    root_key,issuer_key,leaf_key=[Ed25519PrivateKey.generate() for _ in range(3)]
    now=datetime.now(timezone.utc).replace(microsecond=0)-timedelta(minutes=1)
    def ca(key,name,signing_key,issuer,depth,days,can_sign):
        subject=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,name)])
        return (x509.CertificateBuilder().public_key(key.public_key()).subject_name(subject)
                .issuer_name(issuer.subject if issuer else subject).serial_number(x509.random_serial_number())
                .not_valid_before(now).not_valid_after(now+timedelta(days=days))
                .add_extension(x509.BasicConstraints(True,depth),True)
                .add_extension(x509.KeyUsage(False,False,False,False,False,can_sign,True,None,None),True)
                .sign(signing_key,None))
    root=ca(root_key,"fixture root",root_key,None,1,366 if case=="overlong-root" else 365,case!="no-signing-usage")
    issuer=ca(issuer_key,"SaintVision node issuer",root_key,root,0,180,True)
    root_pem=root.public_bytes(serialization.Encoding.PEM)
    public_file("root.pem",root_pem)
    issuer_request=public_file("issuer.csr",request(issuer_key,"SaintVision node issuer"))
    if case!="duplicate-id":
        reject("ceremony.py",["sign-issuer",tmp_path,issuer_request,sha(issuer_request.read_bytes()),
                              sha(root.public_bytes(serialization.Encoding.DER)),tmp_path/"issued.pem"],
               "Unexpected CA profile or lifetime")
    # Use an isolated authorized fixture so each rejection reaches its intended check.
    plan=json.loads((R3/"plan.json").read_bytes())
    plan.update(state="APPROVED", activation="AUTHORIZED", deferredEnrollment=[])
    plan_path=public_file("synthetic-plan.json",json.dumps(plan).encode())
    rows=[]
    for item in plan["enrollment"]:
        slot=item["pc"]
        key=leaf_key if slot==1 else Ed25519PrivateKey.generate()
        node="nod_"+str(1 if case=="duplicate-id" else slot)*26
        csr=public_file(str(slot)+".csr",request(key,node))
        rows.append(dict(pc=slot,ip=item["ip"],nodeId=node,tenant=plan["tenant"],epoch=plan["epoch"],
                         csrSHA256=sha(csr.read_bytes()),spkiSHA256=sha(key.public_key().public_bytes(
                             serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo))))
    reservations=public_file("reservations.json",json.dumps(rows).encode())
    chain=public_file("chain.pem",issuer.public_bytes(serialization.Encoding.PEM)+root_pem)
    reject("prepare_leaf.py",["1",tmp_path/"1.csr",chain,tmp_path/"key-not-provisioned",tmp_path/"issued.pem",
                              sha(chain.read_bytes()),"--plan",plan_path,"--approved-plan-sha256",sha(plan_path.read_bytes()),
                              "--reservation",reservations,"--approved-reservation-sha256",sha(reservations.read_bytes())],
           "Reservation collision" if case=="duplicate-id" else "Unexpected CA profile or lifetime")
