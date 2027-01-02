"""Local tests use the product schedule, identity and parser, with synthetic scope."""
import sys
from pathlib import Path
from datetime import datetime, timezone, timedelta
from uuid import uuid4
import unittest
import plan47 as tool

repo = Path.cwd()
sys.path[:0] = [str(repo/'tools'), str(repo/'contracts/proposed/fleet5-node-ca-founding')]
import founding_prepare as fp
import node_authority as auth
from node_founding_enroll import first_renewal_window


class Tests(unittest.TestCase):
    def setUp(self):
        self.t = datetime.now(timezone.utc).replace(microsecond=0)
        self.op = str(uuid4())
        scope = dict(operation=self.op, tenant=str(uuid4()), epoch=str(uuid4()))
        aux = fp.canonical(scope)
        end = (self.t + timedelta(hours=71)).isoformat()
        p = dict.fromkeys(fp.gate.FIELDS)
        p.update(**scope, purpose=fp.gate.PURPOSE, approvalMode=auth.SINGLE, approvalModeVersion=1,
                 expires=(self.t+timedelta(hours=4)).isoformat(), use01b={'recordDigest':tool.digest(aux)},
                 renewal=dict(controlExpiry=end,nodeExpiries=dict.fromkeys(fp.gate.SLOTS,end),overlapSeconds=14400))
        self.original = {'plan.json':fp.canonical(p),'legacy.json':aux,'use01b.json':aux}

    def test_schedule(self):
        new,t = tool.expected(fp,auth,self.original,self.t,self.op)
        self.assertEqual(t,self.t)
        old = self.original['plan.json']
        stamp = (t+timedelta(hours=71)).isoformat().encode()
        self.assertEqual(old.count(stamp),6)
        self.assertEqual(new['plan.json'],old.replace(stamp,(t+timedelta(hours=47)).isoformat().encode()))
        times = fp.gate.renewal_times(fp.parse(new['plan.json']),t)
        window = first_renewal_window(times.pop('CP'),times,t,14400)
        self.assertEqual(window['opensAt'],t.isoformat())
        self.assertEqual(window['startBefore'],(t+timedelta(hours=43)).isoformat())
        with self.assertRaises(ValueError):
            tool.expected(fp,auth,new,t,self.op)

    def test_refusals(self):
        for key,val in [('approvalModeVersion',0),('approvalModeVersion',True),('approvalMode',auth.TWO),
                        ('renewal',None),('purpose','wrong')]:
            p = fp.parse(self.original['plan.json'])
            p[key] = val
            with self.assertRaises(ValueError):
                tool.revise(fp.gate,fp.canonical(p),self.t)
        for delta in (-1,14400):
            with self.assertRaises(ValueError):
                tool.expected(fp,auth,self.original,self.t+timedelta(seconds=delta),self.op)
        with self.assertRaises(ValueError):
            tool.expected(fp,auth,self.original,self.t,str(uuid4()))


if __name__=='__main__':
    unittest.main()
