import contextlib, pathlib, tempfile, unittest
from unittest.mock import Mock,patch
import backup as b, watch
class WatchTests(unittest.TestCase):
    def test_watch_fires_before_or_during_stop(self):
        with tempfile.TemporaryDirectory() as d:
            root=pathlib.Path(d);name=b.SITE["prefix"]+"b"*32
            (root/"owner").write_text(name)
            (root/"watch-config.json").write_text("{}")
            (root/"precheck.sha256").write_text(b.dig(repr("ok").encode()))
            with patch.object(watch,"control") as start,patch.object(b,"public_probes",return_value="ok"),patch("time.sleep"):
                watch.fire(b,root,name)
                self.assertEqual(start.call_count,2)
                self.assertTrue((root/"fired").is_file())
                self.assertTrue((root/"watch-verified").is_file())
    def test_unsettled_stop_and_generation_change(self):
        with tempfile.TemporaryDirectory() as d:
            root=pathlib.Path(d);(root/"stop-issued").write_text("original")
            with patch.object(watch,"eligible",return_value="running"),patch.object(b,"inspect",side_effect=["original","new"]):
                with self.assertRaisesRegex(ValueError,"not settled"):watch.locked_control(b,root,"start")
                watch.locked_control(b,root,"start")

    def test_owner_alert_lifecycle(self):
        with tempfile.TemporaryDirectory() as d,patch.object(watch,"ALERT",pathlib.Path(d)/"alert"):
            watch.owner_alert(12)
            self.assertEqual(watch.ALERT.read_bytes().splitlines(),[watch.MESSAGES[12].encode()])
            watch.archive_alert()
            self.assertFalse(watch.ALERT.exists())
            self.assertEqual(len(list(pathlib.Path(d).glob("alert.previous-*"))),1)
    def test_arm_checks_actual_systemd_state(self):
        import os
        with tempfile.TemporaryDirectory() as d:
            runner=Mock()
            runner.require=b.require
            runner.SITE=b.SITE
            t=watch.Timer(runner,pathlib.Path(d))
            runner.run.side_effect=[str(os.getpid()).encode(),b"",b"",b"waiting"]
            t.arm()
            calls=[c.args for c in runner.run.call_args_list]
            self.assertIn("--on-active=180s",calls[1])
            self.assertNotIn("--collect",calls[1])
            self.assertEqual(calls[2],("systemctl","is-active","--quiet",t.name+".timer"))
            self.assertEqual(calls[3][-1],t.name+".timer")
    def test_poll_and_disarm_only_owned_units(self):
        with tempfile.TemporaryDirectory() as d:
            root=pathlib.Path(d);cmd=Mock()
            cmd.SITE=b.SITE
            t=watch.Timer(cmd,root)
            cmd.run.side_effect=[b"",b"waiting\n",b"loaded",b"",b"inactive",b"not-found",b"inactive"]
            cmd.require=b.require;t.check();t.disarm()
            for call in cmd.run.call_args_list:
                self.assertIn(call.args[-1],(t.name+".service",t.name+".timer"))
            self.assertEqual(sum(c.args[:2]==("systemctl","stop") for c in cmd.run.call_args_list),1)
if __name__=="__main__":unittest.main(verbosity=2)

