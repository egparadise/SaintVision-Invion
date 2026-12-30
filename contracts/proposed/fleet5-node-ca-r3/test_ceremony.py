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
import issuance_gate as gate
from uuid import uuid4
import ceremony
import expiry
import prepare_leaf

def main(d):
    root,issuer,chain=d/"usb",d/"vault",d/"chain.pem"
    password=secrets.token_urlsafe(32)
    operator=Ed25519PrivateKey.generate()
    trust=d/"independent"
    trust.mkdir()
    (trust/"operator.pub").write_bytes(operator.public_key().public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo))
    (trust/"operator.spki-sha256").write_text(gate.spki(operator.public_key()))
    ref=str(uuid4())
    ceremony_keys={}
    def grant(action,bindings):
        raw=json.dumps(dict(state="APPROVED",activation="AUTHORIZED",purpose=gate.DOMAIN[:-1].decode(),approvalRef=ref,
                            expires=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat(),action=action,bindings=bindings,keyPins=ceremony_keys)).encode()
        (trust/"issuance-grant.json").write_bytes(raw)
        (trust/"issuance-grant.sig").write_bytes(operator.sign(gate.DOMAIN+raw))
    with patch.object(gate,"TRUST",trust),patch.object(gate,"installed",lambda name:trust/name),patch("getpass.getpass",return_value=password):
        grant("root",{"directory":str(root.resolve())})
        ceremony.create_request(root,"root")
        grant("issuer",{"directory":str(issuer.resolve())})
        ceremony.create_request(issuer,"issuer")
        root_cert=x509.load_pem_x509_certificate((root/"root.pem").read_bytes())
        csr=issuer/"request.pem"
        ceremony_keys.update({r:gate.spki(Ed25519PrivateKey.generate().public_key()) for r in ("login","policy","CP","1","2","3","4","5")})
        ceremony_keys.update(root=gate.spki(root_cert.public_key()),issuer=gate.spki(x509.load_pem_x509_csr(csr.read_bytes()).public_key()),
                             approval=gate.spki(operator.public_key()))
        grant("sign-issuer",dict(request=gate.sha(csr.read_bytes()),root=gate.sha(root_cert.public_bytes(serialization.Encoding.DER)),
                                 issuer=gate.spki(x509.load_pem_x509_csr(csr.read_bytes()).public_key())))
        ceremony.sign_issuer(root,csr,hashlib.sha256(csr.read_bytes()).hexdigest(),
            hashlib.sha256(root_cert.public_bytes(serialization.Encoding.DER)).hexdigest(),chain)
        for p in (root,issuer):
            raw=(p/"encrypted.key").read_bytes()
            assert b"BEGIN ENCRYPTED PRIVATE KEY" in raw
            try: serialization.load_pem_private_key(raw,b"incorrect")
            except ValueError: pass
            else: raise AssertionError("Incorrect passphrase accepted")
        node_id="nod_11111111111111111111111111"
        nodekey=Ed25519PrivateKey.generate()
        ncsr=x509.CertificateSigningRequestBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,node_id)])).sign(nodekey,None)
        public=d/"node.csr";public.write_bytes(ncsr.public_bytes(serialization.Encoding.PEM))
        plan=json.loads((prepare_leaf.HERE/"plan.json").read_text(encoding="utf-8-sig"))
        plan["enrollment"][0]["ip"]="127.0.0.1"
        plan["tenant"]="fixture";plan["epoch"]="fixture"
        keys={k:gate.spki(Ed25519PrivateKey.generate().public_key()) for k in ("login","policy","CP","2","3","4","5")}
        keys.update({"1":gate.spki(nodekey.public_key()),"approval":gate.spki(operator.public_key()),
                     "root":gate.spki(root_cert.public_key()),"issuer":gate.spki(x509.load_pem_x509_csr(csr.read_bytes()).public_key())})
        plan.update(state="APPROVED",activation="AUTHORIZED",approvalRef=ref,newAuthorityPin=gate.sha(chain.read_bytes()),keyPins=keys)
        (d/"plan.json").write_text(json.dumps(plan))
        reservation=d/"reservation.json"
        row=dict(pc=1,ip="127.0.0.1",nodeId=node_id,tenant="fixture",epoch="fixture",
                 csrSHA256=hashlib.sha256(public.read_bytes()).hexdigest(),
                 spkiSHA256=hashlib.sha256(nodekey.public_key().public_bytes(serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo)).hexdigest())
        reservation.write_text(json.dumps([row,dict(row,pc=5,ip=plan["enrollment"][1]["ip"],nodeId="nod_"+"5"*26,csrSHA256="a"*64,spkiSHA256="b"*64)]))
        args=SimpleNamespace(plan=d/"plan.json",approved_plan_sha256=hashlib.sha256((d/"plan.json").read_bytes()).hexdigest(),slot="1",csr=public,chain=chain,issuer_key=issuer/"encrypted.key",output=d/"leaf.pem",
            approved_chain_sha256=hashlib.sha256(chain.read_bytes()).hexdigest(),reservation=reservation,
            approved_reservation_sha256=hashlib.sha256(reservation.read_bytes()).hexdigest())
        grant("leaf",dict(plan=args.approved_plan_sha256,reservations=args.approved_reservation_sha256,slot="1",chain=args.approved_chain_sha256))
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
            leaves, inventory = {}, {}
            issuer_key=serialization.load_pem_private_key((issuer/"encrypted.key").read_bytes(),password.encode())
            issuer_cert=x509.load_pem_x509_certificates(chain.read_bytes())[0]
            for role in expiry.ROLES:
                uri="spiffe://fixture.invalid/"+role
                cert=prepare_leaf.issue(issuer_key,issuer_cert,Ed25519PrivateKey.generate().public_key(),uri)
                target=d/("role-"+role+".pem"); target.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
                leaves[role]=target; inventory[role]=dict(uri=uri,pin=prepare_leaf.fingerprint(cert))
            for horizon,status in [(96,0),(72,1),(24,2)]:
                policies={}
                for role in expiry.ROLES-{"CP"}:
                    raw=json.dumps(dict(expiresAt=(now+timedelta(hours=horizon)).isoformat())).encode()
                    path=d/("policy-"+role)
                    path.write_bytes(raw)
                    policies[role]=path
                    inventory[role]["policy"]=gate.sha(raw)
                assert expiry.check(chain,leaves,inventory,policies,now)==status
    print("PASS encrypted custody, issuer chain, approved CSR, wrong slot refusal, lifetime cap, three alert levels")

if __name__=="__main__":
    with tempfile.TemporaryDirectory(prefix="sv-offline-fixture-") as name:
        main(Path(name))
