"""Disposable material and local peer for the Desktop probe. No daemon socket."""
from datetime import datetime, timedelta, timezone
import http.client
from ipaddress import ip_address
import json
import os
from pathlib import Path
import secrets
import ssl
import sys
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization as ser
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID as EKU

from node_transition_approval import HEX, require
from pc5_material import canonical, check, digest, spki, verify

ROOT = Path("/trial")
PEM = ser.Encoding.PEM


def private(key):
    return key.private_bytes(PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption())


def generate(node_image, manager, port, token):
    require(not list(ROOT.iterdir()), "not an empty disposable volume")
    (ROOT/"probe").write_text(token)
    for sub in ("input", "operator", "peer"):
        (ROOT/sub).mkdir(mode=0o700)
    now = datetime.now(timezone.utc)
    end = now + timedelta(hours=1)
    node = "nod_" + "5"*26
    tenant, epoch = str(uuid4()), str(uuid4())
    uri = f"spiffe://saintvision.ai/tenant/{tenant}/"
    root, issuer, key, peer, operator = [Ed25519PrivateKey.generate() for _ in range(5)]

    def cert(name, subject, authority, parent=None, depth=None, role=None):
        cn = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
        c = (x509.CertificateBuilder().subject_name(cn).issuer_name(parent.subject if parent else cn)
             .public_key(subject.public_key()).serial_number(x509.random_serial_number())
             .not_valid_before(now-timedelta(minutes=1)).not_valid_after(end)
             .add_extension(x509.BasicConstraints(depth is not None, depth), True)
             .add_extension(x509.SubjectKeyIdentifier.from_public_key(subject.public_key()),False)
             .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(authority.public_key()),False))
        if role:
            identity = "node/"+node if role == EKU.SERVER_AUTH else "control-plane"
            c = (c.add_extension(x509.KeyUsage(True,False,False,False,False,False,False,None,None),True)
                 .add_extension(x509.ExtendedKeyUsage([role]),False)
                 .add_extension(x509.SubjectAlternativeName([x509.UniformResourceIdentifier(uri+identity+"/epoch/"+epoch),
                                                            x509.IPAddress(ip_address("127.0.0.1"))]),False))
        return c.sign(authority,None)

    anchor = cert("probe root",root,root,depth=1)
    ca = cert("probe CA",issuer,root,anchor,depth=0)
    client = cert("probe peer",peer,issuer,ca,role=EKU.CLIENT_AUTH)
    chain = ca.public_bytes(PEM)+anchor.public_bytes(PEM)
    (ROOT/"peer/ca.pem").write_bytes(chain)
    (ROOT/"peer/key.pem").write_bytes(private(peer))
    (ROOT/"peer/cert.pem").write_bytes(client.public_bytes(PEM)+ca.public_bytes(PEM))
    (ROOT/"operator/operator.pub").write_bytes(operator.public_key().public_bytes(PEM,ser.PublicFormat.SubjectPublicKeyInfo))
    policy = canonical(dict(nodeId=node,tenantId=tenant,recoveryEpoch=epoch,expiresAt=end.isoformat(),
                            version=1,clientFingerprints=[client.fingerprint(hashes.SHA256()).hex()]))
    signer = Ed25519PrivateKey.generate().public_key()
    args = None
    pins = []
    for index in (0,1):
        if index:
            root,issuer=Ed25519PrivateKey.generate(),Ed25519PrivateKey.generate()
            anchor=cert("new probe root",root,root,depth=1)
            ca=cert("new probe CA",issuer,root,anchor,depth=0)
            chain=ca.public_bytes(PEM)+anchor.public_bytes(PEM)
            client=cert("new probe peer",peer,issuer,ca,role=EKU.CLIENT_AUTH)
            (ROOT/"peer/next-ca.pem").write_bytes(chain)
            (ROOT/"peer/next-cert.pem").write_bytes(client.public_bytes(PEM)+ca.public_bytes(PEM))
            policy=canonical(dict(nodeId=node,tenantId=tenant,recoveryEpoch=epoch,expiresAt=end.isoformat(),
                                  version=2,clientFingerprints=[client.fingerprint(hashes.SHA256()).hex()]))
            (ROOT/"next-policy.json").write_bytes(policy)
        leaf = cert("probe node",key,issuer,ca,role=EKU.SERVER_AUTH)
        pins.append(leaf.fingerprint(hashes.SHA256()).hex())
        row = dict(id=node,leaf=pins[-1],spki=spki(key.public_key()),policy=digest(policy),
                   endpoint="https://127.0.0.1:"+port)
        doc = canonical(dict(tenant=tenant,epoch=epoch,expires=end.isoformat(),members={"node5":row},
                             caDigest=digest(chain),signerSpki=spki(signer)))
        files = {"founding.json":doc,"ca.pem":chain,"node-cert.pem":leaf.public_bytes(PEM),
                 "node-key.pem":private(key),"peer-policy.json":policy,"signer.pub":signer.public_bytes_raw()}
        values = [node,digest(doc),node_image,manager,"lan-test-v1","/probe","-"]
        plan = json.loads(check(files,*values))
        if index==0:
            args = values
            for name, data in files.items():
                (ROOT/"input"/name).write_bytes(data)
        else:
            (ROOT/"replacement.pem").write_bytes(files["node-cert.pem"])
            (ROOT/"replacement.json").write_bytes(doc)
    record = dict(args=args,pins=pins,command=plan["command"],operator=spki(operator.public_key()),tenant=tenant,
                  epoch=epoch,node=node,token=token,next=digest(doc))
    (ROOT/"record").write_bytes(canonical(record))
    (ROOT/"signature").write_bytes(operator.sign(canonical(record)))
    print(json.dumps(record))


def validate(token, index, change=False):
    record = json.loads((ROOT/"record").read_bytes())
    require(record["token"]==token, "wrong trial")
    trust = ROOT/"etc/node-transition-approval"
    pub = ser.load_pem_public_key((trust/"operator.pub").read_bytes())
    require(spki(pub)==record["operator"]==(trust/"operator.spki-sha256").read_text(), "wrong operator")
    pub.verify((ROOT/"signature").read_bytes(),canonical(record))
    conf = ROOT/"config"
    files = {name:(ROOT/"input"/name).read_bytes() for name in
             ("founding.json","node-key.pem","node-cert.pem","peer-policy.json","ca.pem","signer.pub")}
    args = list(record["args"])
    if index:
        files["founding.json"]=(ROOT/"replacement.json").read_bytes()
        files["node-cert.pem"]=(ROOT/"replacement.pem").read_bytes()
        args[1]=record["next"]
        files["ca.pem"]=(ROOT/"peer/next-ca.pem").read_bytes()
        files["peer-policy.json"]=(ROOT/"next-policy.json").read_bytes()
    plan = check(files,*args)
    verify(trust/"create-founding.json",plan,0,0o600)
    verify(conf/"node-key.pem",files["node-key.pem"],1000,0o400)
    for name, src in (("state/peer-policy.json","peer-policy.json"),("client-ca.pem","ca.pem"),
                      ("launch-signer.pub","signer.pub"),("node-cert.pem","node-cert.pem")):
        if change:
            verify(conf/name,(ROOT/"input"/src).read_bytes(),0,0o444)
            tmp = (conf/name).with_suffix(".tmp")
            with tmp.open("xb") as f:
                f.write(files[src])
                os.fchmod(f.fileno(),0o444)
                os.fsync(f.fileno())
            os.replace(tmp,conf/name)
            fd = os.open((conf/name).parent,os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        verify(conf/name,files[src],0,0o444)
    print("verified")


def heartbeat(pin,phase):
    prefix = "/peer/next-" if phase=="second" else "/peer/"
    if phase=="second":
        previous=ssl.create_default_context(cafile="/peer/ca.pem")
        previous.load_cert_chain("/peer/cert.pem","/peer/key.pem")
        try:
            http.client.HTTPSConnection("127.0.0.1",8443,context=previous,timeout=5).connect()
        except ssl.SSLCertVerificationError:
            pass
        else:
            raise ValueError("retired root accepted")
        stale=ssl.create_default_context(cafile="/peer/next-ca.pem")
        stale.load_cert_chain("/peer/cert.pem","/peer/key.pem")
        denied=http.client.HTTPSConnection("127.0.0.1",8443,context=stale,timeout=5)
        try:
            denied.request("POST","/v1/heartbeats",canonical(dict(nonce=secrets.token_hex(32))),
                           {"Content-Type":"application/json"})
            require(denied.getresponse().status in (401,403), "retired client accepted")
        except ssl.SSLError as error:
            require(error.reason in ("TLSV1_ALERT_UNKNOWN_CA","SSLV3_ALERT_BAD_CERTIFICATE",
                                     "TLSV13_ALERT_CERTIFICATE_REQUIRED","SSLV3_ALERT_HANDSHAKE_FAILURE",
                                     "TLSV1_ALERT_CERTIFICATE_UNKNOWN"),"unexpected TLS failure")
        finally:
            denied.close()
    ctx = ssl.create_default_context(cafile=prefix+"ca.pem")
    ctx.load_cert_chain(prefix+"cert.pem","/peer/key.pem")
    c = http.client.HTTPSConnection("127.0.0.1",8443,context=ctx,timeout=5)
    c.connect()
    require(digest(c.sock.getpeercert(binary_form=True))==pin, "wrong live certificate")
    nonce = secrets.token_hex(32)
    c.request("POST","/v1/heartbeats",canonical(dict(nonce=nonce)),{"Content-Type":"application/json"})
    response = c.getresponse()
    body = json.loads(response.read(4097))
    require(response.status==200 and body["nonce"]==nonce,"no authenticated heartbeat")
    print(json.dumps({k:body[k] for k in ("nodeId","tenantId","recoveryEpoch","observedAt")}))


if __name__=="__main__":
    os.umask(0o077)
    action,token,*extra=sys.argv[1:]
    require(not os.path.lexists("/var/run/docker.sock") and HEX.fullmatch(token), "not isolated")
    if action=="peer":
        heartbeat(token,*extra)
    elif action=="generate":
        generate(*extra,token)
    else:
        require((ROOT/"probe").read_text()==token and action in ("first","rotate","second"),"unrecognized trial")
        validate(token,int(action!="first"),action=="rotate")
