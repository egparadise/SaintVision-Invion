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
