import copy, json, os, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
import s2_narrow as n
import s2_loopback as s


class Tests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.folder = Path(d.name)
        self.obj = dict(id="a"*36, clientId=s.PORTAL, protocol="openid-connect",
                        publicClient=True, standardFlowEnabled=True, enabled=True,
                        redirectUris=[s.OLD+"/*"], webOrigins=[s.OLD],
                        attributes={"pkce.code.challenge.method":"S256"}, extra={"untouched":True})
        self.audit = []
        self.scope = ["realm", s.ORIGIN, "owner", "container", "rid"]
        self.approval = False

    def read(self, path, *args):
        if path=="clients" and args[-1]=="clientId="+s.APPROVAL:
            return [{}] if self.approval else []
        return copy.deepcopy([self.obj] if path=="clients" else self.obj)

    def update(self, path, body):
        self.assertEqual(path, "clients/"+self.obj["id"])
        self.assertEqual(set(body), {"redirectUris"})
        self.assertTrue((self.folder/"redirect-before.json").exists())
        self.audit.append(body)
        self.obj.update(body)

    def step(self, mode, idle=lambda _: "seen", evidence=lambda *a: None):
        def save(path, obj, fd):
            with path.open("x") as f: json.dump(obj,f)
        with patch.object(s,"save",save), patch.object(s,"load",lambda p: json.loads(p.read_bytes())):
            return n.transition(s,mode,self.read,self.update,self.scope,self.folder,0,evidence,idle)

    def test_roundtrip(self):
        self.obj["attributes"][s.LOGOUT]=s.OLD
        old=copy.deepcopy(self.obj)
        self.step("read")
        self.step("narrow")
        self.step("narrow")
        self.assertEqual(self.obj,dict(old,redirectUris=[s.OLD+"/callback"]))
        self.step("restore")
        self.step("restore")
        self.assertEqual(self.obj,old)
        self.assertEqual(len(self.audit),2)

    def test_recheck(self):
        self.step("narrow")
        (self.folder/"portal-before.json").write_text("{}")
        self.step("read-restore", idle=lambda _: "later")
        self.assertEqual(len(self.audit),1)
        def evidence(digest, summary, mode):
            if summary!="later":raise ValueError
        with self.assertRaises(ValueError):
            self.step("restore",idle=lambda _: "changed",evidence=evidence)
        values=iter(["later","changed"])
        with self.assertRaises(ValueError):
            self.step("restore",idle=lambda _:next(values),evidence=evidence)
        self.assertEqual(len(self.audit),1)
        self.step("restore",idle=lambda _:"later",evidence=evidence)
        self.assertEqual(len(self.audit),2)

    def test_s17(self):
        self.step("narrow")
        before=s.subset(self.obj)
        (self.folder/"portal-before.json").write_text(json.dumps(dict(scope=self.scope,portal=self.obj["id"],before=before)))
        self.obj.update(s.extend(before))
        self.step("s17")
        self.obj["redirectUris"].append(s.OLD+"/*")
        with self.assertRaises(ValueError):self.step("s17")

    def test_changed(self):
        self.step("narrow")
        self.obj["extra"]["untouched"]=False
        with self.assertRaises(ValueError):self.step("restore")
        self.assertEqual(len(self.audit),1)

    def test_changed_before_write(self):
        def drift(*a):self.obj["extra"]["untouched"]=False
        with self.assertRaises(ValueError):self.step("narrow", evidence=drift)
        self.assertFalse(self.audit)

    def test_sessions(self):
        def busy(*a):raise ValueError
        with self.assertRaises(ValueError):self.step("narrow",idle=busy)
        self.assertFalse(self.audit)

    def test_approval(self):
        self.approval=True
        with self.assertRaises((KeyError,ValueError)):self.step("narrow")
        self.assertFalse(self.audit)

    def test_exact(self):
        self.obj["redirectUris"]=[s.OLD+"/callback"]
        self.step("read")
        with self.assertRaises(ValueError):self.step("narrow")
        self.assertFalse(self.audit)

    def test_unexpected(self):
        old=copy.deepcopy(self.obj)
        for change in (dict(redirectUris=[]),dict(redirectUris=[s.OLD+"/*",s.OLD+"/callback"]),
                       dict(redirectUris=["http://portal.sv.lan/*"]),dict(redirectUris=[s.ORIGIN+"/*"]),
                       dict(webOrigins=["*"]),dict(rootUrl="https://other.invalid"),dict(enabled=False),
                       *[dict(attributes={**old["attributes"],s.LOGOUT:u}) for u in ("*","+",s.OLD+"/*",s.ORIGIN)]):
            with self.subTest(change=change):
                self.obj={**old,**change}
                with self.assertRaises(ValueError):self.step("narrow")
        self.assertFalse(self.audit)


if __name__=="__main__":unittest.main()
