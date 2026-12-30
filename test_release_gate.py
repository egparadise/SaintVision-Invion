import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from release_gate import ADDITIONS, CHECKS, verify


def h(s):
    return hashlib.sha256(s.encode()).hexdigest()


class GateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root/"records").mkdir()
        self.old = dict(backup=h("backup"),database=h("original"),
                        protected={h("row"):h("unchanged")},observer={})
        self.expected = {k:h(k) for k in ADDITIONS}
        self.new = dict(backup=h("backup"),database=h("candidate"),
                        protected=self.old["protected"].copy(),observer=self.expected.copy())
        self.checks = {}
        for key in CHECKS:
            raw = ("fixture "+key).encode()
            record = hashlib.sha256(raw).hexdigest()
            (self.root/"records"/record).write_bytes(raw)
            self.checks[key] = dict(result="PASS",record=record)

    def write(self,name,obj):
        raw = json.dumps(obj).encode()
        (self.root/(name+".json")).write_bytes(raw)
        return hashlib.sha256(raw).hexdigest()

    def seal(self):
        old = self.write("source",self.old)
        new = self.write("candidate",self.new)
        proof = self.write("validation",dict(backup=h("backup"),source=old,candidate=new,checks=self.checks))
        return self.write("approval",dict(version=1,backup=h("backup"),database=h("candidate"),
                                         source=old,candidate=new,validation=proof,approvedAdditions=self.expected))

    def run_gate(self):
        verify(self.root,self.seal(),h("candidate"))

    def test_approved_candidate(self):
        self.run_gate()

    def test_foreign_change(self):
        self.new["protected"][h("row")] = h("other")
        with self.assertRaises(ValueError): self.run_gate()

    def test_missing_row(self):
        self.new["protected"].clear()
        with self.assertRaises(ValueError): self.run_gate()

    def test_unapproved_mapping(self):
        self.new["observer"]["client-mappers"] = h("other permissions")
        with self.assertRaises(ValueError): self.run_gate()

    def test_unexpected_object(self):
        self.new["observer"]["extra"] = h("extra")
        with self.assertRaises(ValueError): self.run_gate()

    def test_incomplete_evidence(self):
        del self.checks["source-fenced"]
        with self.assertRaises(ValueError): self.run_gate()

    def test_failed_reverse_login(self):
        self.checks["restore-original-login"]["result"]="FAIL"
        with self.assertRaises(ValueError): self.run_gate()

    def test_wrong_source(self):
        self.new["backup"] = h("another backup")
        with self.assertRaises(ValueError): self.run_gate()

    def test_original_cannot_be_published_as_candidate(self):
        with self.assertRaises(ValueError): verify(self.root,self.seal(),self.old["database"])

    def test_missing_record(self):
        (self.root/"records"/self.checks["source-fenced"]["record"]).unlink()
        with self.assertRaises(OSError): self.run_gate()

    def test_changed_approval(self):
        pin=self.seal()
        (self.root/"approval.json").write_bytes(b"{}")
        with self.assertRaises(ValueError): verify(self.root,pin,h("candidate"))
