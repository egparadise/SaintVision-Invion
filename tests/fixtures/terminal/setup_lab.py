import json, secrets, uuid, datetime as dt, ipaddress, os, base64
from pathlib import Path
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import hashes,serialization
from cryptography.x509.oid import NameOID
d=Path(__file__).resolve().parent
k=rsa.generate_private_key(public_exponent=65537,key_size=2048)
n=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,"localhost")])
now=dt.datetime.now(dt.timezone.utc)
c=x509.CertificateBuilder().subject_name(n).issuer_name(n).public_key(k.public_key()).serial_number(x509.random_serial_number()).not_valid_before(now-dt.timedelta(minutes=3)).not_valid_after(now+dt.timedelta(hours=6)).add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1")),x509.DNSName("localhost")]),critical=False).sign(k,hashes.SHA256())
(d/'lab.crt').write_bytes(c.public_bytes(serialization.Encoding.PEM))
(d/'lab.key').write_bytes(k.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
def mapper(name,typ,other):
 return dict(name=name,protocol="openid-connect",protocolMapper=typ,config={"access.token.claim":"true","id.token.claim":"false",**other})
maps=[mapper("sub","oidc-sub-mapper",{}),mapper('aud','oidc-audience-mapper',{'included.client.audience':'sv-api'}),
      mapper('client-id','oidc-hardcoded-claim-mapper',{'claim.name':'client_id','claim.value':'sv-portal','jsonType.label':'String'}),
      mapper('time','oidc-usersessionmodel-note-mapper',{'user.session.note':'AUTH_TIME','claim.name':'auth_time','jsonType.label':'long'}),
      mapper('amr','oidc-amr-mapper',{'lightweight.claim':'false'})]
client=dict(clientId="sv-portal",protocol="openid-connect",enabled=True,publicClient=True,standardFlowEnabled=True,directAccessGrantsEnabled=False,implicitFlowEnabled=False,fullScopeAllowed=False,redirectUris=["http://127.0.0.1:3005/callback"],attributes={"pkce.code.challenge.method":"S256","access.token.header.type.rfc9068":"true"},protocolMappers=maps,defaultClientScopes=['inv.api'])
people=[dict(id=str(uuid.uuid4()),name='lab'+str(i),password=secrets.token_urlsafe(20),otp=secrets.token_hex(10)) for i in range(3)]
(d/'synthetic.json').write_text(json.dumps(people))
users=[dict(id=u['id'],username=u['name'],enabled=True,firstName='Lab',lastName='Operator',email=u['name']+'@example.invalid',emailVerified=True,credentials=[dict(type="password",value=u["password"],temporary=False),dict(type='otp',secretData=json.dumps({'value':u['otp']}),credentialData=json.dumps(dict(subType='totp',digits=6,counter=0,period=30,algorithm='HmacSHA1')))]) for u in people]
flow=dict(alias='lab-browser',providerId='basic-flow',topLevel=True,builtIn=False,authenticationExecutions=[dict(authenticator=a,authenticatorConfig=r,requirement='REQUIRED',priority=i*10,authenticatorFlow=False,userSetupAllowed=False) for i,(a,r) in enumerate([('auth-username-password-form','pwd'),('auth-otp-form','otp')],1)])
realm=dict(realm='ac12b',enabled=True,sslRequired='all',clients=[client,dict(clientId='sv-api',enabled=True,bearerOnly=True)],clientScopes=[dict(name='inv.api',protocol='openid-connect',attributes={'include.in.token.scope':'true'})],users=users,authenticationFlows=[flow],browserFlow=flow['alias'],authenticatorConfig=[dict(alias=r,config={'default.reference.value':r,'default.reference.maxAge':'300'}) for r in ['pwd','otp']])
dest=d/'keycloak-26.4.7/data/import'
dest.mkdir(exist_ok=True,parents=True)
(dest/'ac12b-realm.json').write_text(json.dumps(realm))
