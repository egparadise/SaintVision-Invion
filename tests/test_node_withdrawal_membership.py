from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from node_withdrawal_membership import replacement, survivors, verify_recovery_binding


class Membership(unittest.TestCase):
    def setUp(self):
        self.fleet = {f"node{i}": "nod_" + str(i)*26 for i in range(1, 6)}

    def test_second_failure_and_minimum(self):
        first = {"node3": self.fleet["node3"]}
        pair = {**first, "node2": self.fleet["node2"]}
        triple = {**pair, "node4": self.fleet["node4"]}
        self.assertEqual(len(survivors(self.fleet, pair, predecessor=first)), 3)
        self.assertEqual(len(survivors(self.fleet, triple, predecessor=pair)), 2)
        for bad in (first, {"node4": self.fleet["node4"]}, {**triple, "node1": self.fleet["node1"]}):
            with self.assertRaises(ValueError):
                survivors(self.fleet, bad, predecessor=first)

    def test_fresh_identity_can_fill_each_middle_slot(self):
        for slot in ("node2", "node3", "node4"):
            with self.subTest(slot=slot):
                removed = {slot:self.fleet[slot]}
                rest = survivors(self.fleet, removed)
                with self.assertRaises(ValueError):
                    replacement(rest, slot, self.fleet[slot], set(removed.values()))
                self.assertEqual(replacement(rest, slot, "nod_"+"9"*26, set(removed.values()))[slot],
                                 "nod_"+"9"*26)

    def test_binding_refuses_uncommitted_membership_or_stale_channel(self):
        removed = {"node3":self.fleet["node3"]}
        rest = survivors(self.fleet, removed)
        versions = dict.fromkeys(rest.values(), 2)
        row = dict(tenant="fixture", epoch="test", originalCommitSha256="1"*64, approvalSha256="2"*64,
                   receiptSha256="3"*64, previousReceiptSha256=None, generation=1,
                   removedSlot="node3", removedNodeId=self.fleet["node3"],
                   remaining=[dict(slot=s, nodeId=n, channelVersion=2) for s,n in sorted(rest.items())])
        self.assertEqual(verify_recovery_binding([row], self.fleet, versions), rest)
        for changed in (dict(row, previousReceiptSha256="4"*64),dict(row, remaining=row["remaining"][1:])):
            with self.assertRaises(ValueError):
                verify_recovery_binding([changed], self.fleet, versions)
        with self.assertRaises(ValueError):
            verify_recovery_binding([row], self.fleet, dict.fromkeys(rest.values(), 3))



if __name__ == "__main__":
    unittest.main()
