"""Test the offline ceremony, custody recovery, approved CSR and warning thresholds in temp storage."""
import contextlib
import hashlib
import io
import json
import secrets
import tempfile
from datetime import datetime,timedelta,timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import NameOID
import ceremony
import expiry
import prepare_leaf

def main(d):
    root,issuer,chain=d/"usb",d/"vault",d/"chain.pem"
    password=secrets.token_urlsafe(32)
    with patch("getpass.getpass",return_value=password):
        ceremony.create_request(root,"root")
        ceremony.create_request(issuer,"issuer")
        root_cert=x509.load_pem_x509_certificate((root/"root.pem").read_bytes())
        csr=issuer/"request.pem"
        ceremony.sign_issuer(root,csr,hashlib.sha256(csr.read_bytes()).hexdigest(),
            hashlib.sha256(root_cert.public_bytes(serialization.Encoding.DER)).hexdigest(),chain)
        for p in (root,issuer):
            raw=(p/"encrypted.key").read_bytes()
            assert b"BEGIN ENCRYPTED PRIVATE KEY" in raw
            try: serialization.load_pem_private_key(raw,b"incorrect")
            except ValueError: pass
            else: raise AssertionError("Incorrect passphrase accepted")
        node_id="nod_01M6NC3HEDGYP9ZE6DMPBJM2M8"
        nodekey=Ed25519PrivateKey.generate()
        ncsr=x509.CertificateSigningRequestBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,node_id)])).sign(nodekey,None)
        public=d/"node.csr";public.write_bytes(ncsr.public_bytes(serialization.Encoding.PEM))
        plan=json.loads((prepare_leaf.HERE/"plan.json").read_text(encoding="utf-8-sig"))
        plan["enrollment"][0]["ip"]="127.0.0.1"
        plan["tenant"]="fixture";plan["epoch"]="fixture"
        (d/"plan.json").write_text(json.dumps(plan))
        reservation=d/"reservation.json"
        reservation.write_text(json.dumps(dict(pc=1,ip="127.0.0.1",nodeId=node_id,tenant="fixture",epoch="fixture",csrSHA256=hashlib.sha256(public.read_bytes()).hexdigest())))
        args=SimpleNamespace(slot="1",csr=public,chain=chain,issuer_key=issuer/"encrypted.key",output=d/"leaf.pem",
            approved_chain_sha256=hashlib.sha256(chain.read_bytes()).hexdigest(),reservation=reservation,
            approved_reservation_sha256=hashlib.sha256(reservation.read_bytes()).hexdigest())
        with patch.object(prepare_leaf,"HERE",d),contextlib.redirect_stdout(io.StringIO()):
            prepare_leaf.prepare(args)
            args.slot="5"
            try: prepare_leaf.prepare(args)
            except ValueError: pass
            else: raise AssertionError("Wrong reservation accepted")
        leaf=x509.load_pem_x509_certificates(args.output.read_bytes())[0]
        assert (leaf.not_valid_after_utc-leaf.not_valid_before_utc).total_seconds()<=518400
        now=datetime.now(timezone.utc)
        with contextlib.redirect_stdout(io.StringIO()):
            assert expiry.check(chain,[args.output],now+timedelta(hours=48),now)==0
            assert expiry.check(chain,[args.output],now+timedelta(hours=24),now)==1
            assert expiry.check(chain,[args.output],now+timedelta(hours=12),now)==2
    print("PASS encrypted custody, issuer chain, approved CSR, wrong slot refusal, lifetime cap, three alert levels")

if __name__=="__main__":
    with tempfile.TemporaryDirectory(prefix="sv-offline-fixture-") as name:
        main(Path(name))
