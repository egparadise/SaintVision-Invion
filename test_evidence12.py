import hashlib, importlib.util, json, tempfile, time, unittest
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
if __name__=="__main__":unittest.main()
