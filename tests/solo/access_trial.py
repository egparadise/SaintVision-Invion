"""Hosted synthetic authorization and NodeTLSClient trust checks only."""
import http.client,json,ssl,socket,threading,uuid,time,jwt
from datetime import datetime,timedelta,timezone
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import ed25519
from cryptography.hazmat.primitives.serialization import Encoding,PrivateFormat,NoEncryption
from inv.node_transport import NodeTLSClient
from db_stages import safe

def exercise(c,key,kid,log):
    safe(c)
    now=int(time.time())
    user=jwt.encode(dict(iss=c['issuer'],aud='sv-api',client_id='sv-portal',jti=uuid.uuid4().hex,scope='inv.api',sub='ordinary-fixture',iat=now,exp=now+120),key,algorithm='RS256',headers=dict(kid=kid,typ='at+jwt'))
    for auth,expected in [({},401),({'Authorization':'Bearer '+user},403)]:
        conn=http.client.HTTPConnection('127.0.0.1',8080,timeout=5)
        try:
            conn.request('POST','/v1/operations/kill-switch',json.dumps(dict(expectedVersion=1,reasonCode='maintenance',approvalId=str(uuid.uuid4()))),{'Content-Type':'application/json','Idempotency-Key':str(uuid.uuid4()),**auth})
            r=conn.getresponse()
            log('HTTP_ROLE_STATUS',r.status)
            assert r.status==expected and (expected!=403 or b'AUTH-0062' in r.read())
        finally:conn.close()
    home=c['private']/'s3'
    now=datetime.now(timezone.utc)
    # Same end entity served twice. First verify it under its own retired test CA.
    ca=ed25519.Ed25519PrivateKey.generate()
    entity=ed25519.Ed25519PrivateKey.generate()
    def cert(is_ca,k):
        def name(s):return x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME,s)])
        b=(x509.CertificateBuilder().issuer_name(name('previous')).subject_name(name('previous' if is_ca else 'localhost'))
           .not_valid_before(now-timedelta(minutes=5)).not_valid_after(now+timedelta(days=1))
           .serial_number(x509.random_serial_number()).public_key(k.public_key())
           .add_extension(x509.BasicConstraints(is_ca,0 if is_ca else None),True)
           .add_extension(x509.SubjectKeyIdentifier.from_public_key(k.public_key()),False)
           .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca.public_key()),False)
           .add_extension(x509.KeyUsage(not is_ca,False,False,False,False,is_ca,is_ca,None,None),True))
        if not is_ca:
            b=b.add_extension(x509.SubjectAlternativeName([x509.DNSName('localhost')]),False).add_extension(x509.ExtendedKeyUsage([x509.ExtendedKeyUsageOID.SERVER_AUTH]),False)
        return b.sign(ca,None).public_bytes(Encoding.PEM)
    root=home/'retired-test.crt'
    root.write_bytes(cert(True,ca))
    server=home/'previous-test.pem'
    server.write_bytes(cert(False,entity)+entity.private_bytes(Encoding.PEM,PrivateFormat.PKCS8,NoEncryption()))
    srv=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    srv.load_cert_chain(server)
    with socket.socket() as listener:
        listener.bind(('127.0.0.1',0));listener.listen(2);listener.settimeout(8)
        def serve():
            for _ in range(2):
                with listener.accept()[0] as client:
                    client.settimeout(5)
                    try:srv.wrap_socket(client,server_side=True).close()
                    except ssl.SSLError:pass
        th=threading.Thread(target=serve,daemon=True);th.start()
        for trusted in (root,c['private']/'root.pem'):
            client=NodeTLSClient(ca_file=trusted,certificate_file=home/'CP.pem',key_file=home/'CP/control-key.pem')
            with socket.create_connection(listener.getsockname(),timeout=5) as sock:
                try:client.context.wrap_socket(sock,server_hostname='localhost').close()
                except ssl.SSLCertVerificationError as e:
                    assert trusted!=root and e.verify_code in (20,21)
                    log('RETIRED_NODE_CERT_REFUSED')
                else:assert trusted==root
        th.join(10)
        assert not th.is_alive()
