"""Run only in a throwaway Linux runner. Real local plans, locks, signatures and published files."""
import io, os, sys, time, tempfile
from pathlib import Path
from uuid import uuid4
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from types import SimpleNamespace
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding
sys.path.insert(0,str(Path("product/fieldtrial").resolve()))
import renewal_step as app
assert app.BASE==Path("product").resolve()
import renewal_endpoint as ep
from node_fleet_preflight import sign
from renewal_step import canonical,digest,relay

def deny(fn):
    try:fn()
    except ValueError:return
    raise AssertionError("not refused")

def trial(base):
    ids={s:"nod_"+str(i)*26 for i,s in enumerate(relay.SLOTS,1)}
    now=datetime.now(timezone.utc)
    bundle=base/"bundle"
    bundle.mkdir()
    key=Ed25519PrivateKey.generate()
    name=x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME,"fixture")])
    cert=(x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
          .serial_number(1).not_valid_before(now-timedelta(hours=1)).not_valid_after(now+timedelta(days=1))
          .sign(key,None).public_bytes(Encoding.PEM))
    nodes=[]
    for node in list(ids.values())[:4]:
        d=bundle/"nodes"/node
        d.mkdir(parents=True)
        raw=canonical(dict(nodeId=node))
        (d/"rotation.json").write_bytes(raw)
        (d/"control-cert.pem").write_bytes(cert)
        nodes.append(dict(nodeId=node,proposalDigest=digest(raw)))
    manifest=canonical(dict(nodes=nodes,createdAt=now.isoformat(),overlapExpiresAt=(now+timedelta(hours=6)).isoformat()))
    h=digest(manifest)
    (bundle/"batch.json").write_bytes(manifest)
    (base/"layout-state").write_text(str(base))
    (base/"leaf-rotation-batch.json").write_bytes(canonical(dict(batchDigest=h,phase="prepared",bundlePath=str(bundle))))
    for s,n in list(ids.items())[:4]:
        for role in ("worker","issue"):
            d=base/h/"install"/s/role
            d.mkdir(parents=True)
            plan={"node":n,"dsn-file":"/etc/saintvision/stop-permit/worker.dsn","bundle":str(bundle/"nodes"/n),
                  "renewal-batch":str(bundle/"batch.json"),"fleet-check":str(d/"fleet-check.json")}
            (d/"plan.json").write_bytes(canonical(plan))
            (d/"scope.json").write_bytes(canonical(dict(batch=h,publication="install",attempt=str(uuid4()))))
    holds=[]
    phases={}
    def control(p,q,op):
        if op=="status":return dict(phase=phases.get(p["node"]))
        assert op=="hold"
        holds.append(p["node"])
        phases[p["node"]]="restarting"
        return "restarting"
    def cmd(role,slot,raw=b""):
        with patch.object(sys,"stdin",SimpleNamespace(buffer=io.BytesIO(raw))):
            app.linux(role,slot,h,"install",ids[slot])
    read=app.read
    def reader(p):
        return canonical(dict(nodes=ids)) if str(p)=="/etc/saintvision/sv-approval/scope.json" else read(p)
    with patch.object(app,"ROOT",base), patch.object(ep,"ROOT",base), patch.object(app,"TRUST",base), \
         patch.object(app,"read",reader),patch.object(ep,"control",control):
        deny(lambda:cmd("begin","node2"))
        assert not holds
        phases[ids["node1"]]="verified"
        cmd("begin","node2")
        cmd("begin","node2")
        assert holds==[ids["node2"]]
        def permit(age):
            return canonical(sign(key,dict(kind="install",issued=time.time()-age,count=4,remaining=3,
                                       proposal=nodes[1]["proposalDigest"],closure=False)))
        deny(lambda:cmd("put","node2",permit(62)))
        deny(lambda:cmd("put","node1",permit(0)))
        current=permit(0)
        cmd("put","node2",current)
        cmd("put","node2",current)
        assert read(base/h/"install/node2/worker/fleet-check.json")==current
        print("PASS PC3 predecessor blocked before hold, one hold after retry, signed permit publication, expiry and slot")
if __name__=="__main__":
    assert os.environ["DISPOSABLE_STEP"]=="yes" and os.geteuid()==0
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/root") as d:trial(Path(d))
