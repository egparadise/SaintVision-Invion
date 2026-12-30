import copy
import hashlib
import json
import unittest
from test_release_gate import GateTests, h
from release_gate import verify

class ReviewCases(unittest.TestCase):
    def setUp(self):
        self.fixture=GateTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
    def reject(self,change):
        f=self.fixture
        pin=f.seal()
        approval=json.loads((f.root/"approval.json").read_bytes())
        change(f,approval)
        with self.assertRaises(ValueError):
            verify(f.root,f.write("approval",approval),h("candidate"))
    def test_source_observer(self):
        self.fixture.old["observer"]={"old":h("old")}
        self.reject(lambda f,a:None)
    def test_binding(self):
        def alter(f,a):
            val=json.loads((f.root/"validation.json").read_bytes())
            val["source"]=h("different")
            a["validation"]=f.write("validation",val)
        self.reject(alter)
    def test_duplicate_key(self):
        f=self.fixture
        f.seal()
        path=f.root/"approval.json"
        raw=b'{"version":1,'+path.read_bytes()[1:]
        path.write_bytes(raw)
        with self.assertRaises(ValueError):
            verify(f.root,hashlib.sha256(raw).hexdigest(),h("candidate"))
    def test_version(self):
        self.reject(lambda f,a:a.update(version=True))
    def test_inventory_keys(self):
        self.fixture.old["extra"]=1
        self.reject(lambda f,a:None)
    def test_empty_protected(self):
        self.fixture.old["protected"]={}
        self.fixture.new["protected"]={}
        self.reject(lambda f,a:None)
    def test_addition_keys(self):
        self.fixture.expected.pop("client-role")
        self.fixture.new["observer"]=self.fixture.expected.copy()
        self.reject(lambda f,a:None)

