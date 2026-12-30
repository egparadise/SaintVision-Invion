import hashlib, importlib.util, json, subprocess, tempfile, time, unittest
from pathlib import Path
from unittest.mock import patch

def module():
    spec=importlib.util.spec_from_file_location("field",Path(__file__).with_name("field-actions.py"))
    m=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m

class Evidence(unittest.TestCase):
    def test_actual_bytes_and_signer(self):
        m=module()
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); role="audit-source"; signer="A"*40
            now=time.time()
            data=dict(schema="field-observation/1",role=role,generation="g",start=1,end=2,continuous=True,changes=0,gaps=0,incident="i",entries=[],missing_intervals=[])
            rec=dict(data,issued=now-5,until=now+30)
            c=dict(operator_primary="B"*40,keyring="fixture",objects=d,records={role:dict(file=str(root/"record"),signature="fixture",primary=signer)},generation="g",not_before=0)
            with patch.object(m.subprocess,"check_output",return_value=("[GNUPG:] VALIDSIG "+signer).encode()):
                for case in ("good","empty","changes","scope","operator"):
                    obj=dict(data)
                    if case=="changes":obj["entries"]=[{"kind":"change"}]
                    if case=="scope":obj["generation"]="other"
                    if case=="operator":c["operator_primary"]=signer
                    raw=b"" if case=="empty" else json.dumps(obj).encode()
                    h=hashlib.sha256(raw).hexdigest()
                    (root/h).write_bytes(raw);rec["evidence"]=[h];(root/"record").write_text(json.dumps(rec))
                    if case=="good":self.assertEqual(m.signed(c,role)["role"],role)
                    else:
                        with self.subTest(case=case),self.assertRaises(ValueError):m.signed(c,role)
    def test_detached_record_with_actual_verifier(self):
        m=module()
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            def gpg(*args):
                return subprocess.check_output(["gpg","--homedir",d,"--batch",*args],stderr=subprocess.DEVNULL)
            gpg("--passphrase","","--quick-generate-key","Fixture Reviewer <qa@example.invalid>","ed25519","sign","1d")
            key=next(row.split(":")[9] for row in gpg("--with-colons","--fingerprint").decode().splitlines() if row.startswith("fpr:"))
            ring=root/"review.gpg";ring.write_bytes(gpg("--export",key))
            role="stage-L";now=time.time()
            obj=dict(schema="field-observation/1",role=role,generation="g",result="verified")
            raw=json.dumps(obj).encode();h=hashlib.sha256(raw).hexdigest();(root/h).write_bytes(raw)
            record=root/"rec";record.write_text(json.dumps(dict(obj,evidence=[h],issued=now-2,until=now+60)))
            signature=root/"rec.sig";gpg("--output",str(signature),"--detach-sign",str(record))
            cfg=dict(operator_primary="B"*40,keyring=str(ring),objects=d,records={role:dict(file=str(record),signature=str(signature),primary=key)},generation="g",not_before=0)
            self.assertIn("signed attestation",m.execute(cfg,"stage",["L"])["basis"])
            (root/h).write_bytes(b"{}")
            with self.assertRaises(ValueError):m.execute(cfg,"stage",["L"])
            (root/h).write_bytes(raw);cfg["operator_primary"]=key
            with self.assertRaises(ValueError):m.execute(cfg,"stage",["L"])
if __name__=="__main__":unittest.main()
