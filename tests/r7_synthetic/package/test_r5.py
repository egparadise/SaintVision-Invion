import datetime as dt,json,pathlib,subprocess as sp,tempfile,unittest
from unittest.mock import Mock,patch
import backup,restore,watch
class RevisionTests(unittest.TestCase):
    def test_unmount_preserves_primary_and_reports_secondary(self):
        with patch.object(backup,"run",side_effect=OSError()):
            with self.assertRaises(watch.Failure) as e:
                try:raise watch.Failure(13)
                finally:backup.unmount_preserving_error("synthetic")
            self.assertEqual(e.exception.code,13)
            with self.assertRaises(watch.Failure) as e:backup.unmount_preserving_error("synthetic")
            self.assertEqual(e.exception.code,16)
    def test_collected_unit_exit5_requires_inactive_state(self):
        with tempfile.TemporaryDirectory() as d:
            def fake(*cmd,codes=(0,)):
                if "LoadState" in cmd:return b"loaded"
                if "stop" in cmd:
                    if 5 not in codes:raise ValueError()
                    return b""
                return b"inactive"
            b=Mock();b.SITE={"prefix":"fixture-"};b.run=fake;b.require=backup.require
            watch.Timer(b,pathlib.Path(d)).disarm()
            b.run=lambda *cmd,**kw:b"active" if "ActiveState" in cmd else fake(*cmd,**kw)
            with self.assertRaises(ValueError):watch.Timer(b,pathlib.Path(d)).disarm()
    def test_key_types(self):
        fp="A"*40;grip="B"*40
        def r(t):return sp.CompletedProcess([],0,stdout=t)
        for data,mode in [("D - - - P","PASSPHRASE_PINENTRY"),("D - - - C","UNPROTECTED_SECRET"),("T hardware - - -","HARDWARE_PINENTRY")]:
            listing="ssb:::::::::\nfpr:::::::::"+fp+":\ngrp:::::::::"+grip+":"
            with patch.object(sp,"run",side_effect=[r(listing),r("S KEYINFO "+grip+" "+data)]):
                self.assertEqual(restore.key_mode("unused",fp),mode)
        with patch.object(sp,"run",return_value=r("")),self.assertRaisesRegex(ValueError,"SECRET_KEY_UNAVAILABLE"):
            restore.key_mode("unused",fp)
    def test_restore_approval_has_independent_clock(self):
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d)/"restore.json";now=dt.datetime.now(dt.timezone.utc)
            c=dict(operator="synthetic",restore_from=(now-dt.timedelta(minutes=1)).isoformat(),restore_until=(now+dt.timedelta(hours=1)).isoformat(),cipher_medium="a",key_medium="b",recipient_subkey_fpr="A"*40)
            p.write_text(json.dumps(c));self.assertEqual(restore.restore_approval(p),c)
            c["restore_until"]=(now-dt.timedelta(seconds=1)).isoformat();p.write_text(json.dumps(c))
            with self.assertRaises(ValueError):restore.restore_approval(p)
if __name__=="__main__":unittest.main()

