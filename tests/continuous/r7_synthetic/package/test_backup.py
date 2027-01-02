import contextlib, pathlib, signal, subprocess, tempfile, unittest
from unittest.mock import Mock,patch
import backup as b, watch
class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=pathlib.Path(self.tmp.name)
        self.rt=b.Runtime(dict.fromkeys(("ca","api_ready","api_container","api_jwks_path"),"synthetic"),"config","src","ro",self.root)
        self.rt.state=self.root
        self.rt.timer=Mock(name="timer");self.rt.timer.name="sv-idp-cold-"+"a"*32
        self.rt.snapshot=Mock(return_value="baseline")
        self.rt.finish=Mock()
        (self.root/"stop-issued").touch()
    def test_early_signal_and_timer(self):
        for stage in ("stop","copy","hash","restart","timer","ok"):
            with self.subTest(stage=stage):
                self.rt.stop=lambda: signal.raise_signal(signal.SIGINT) if stage=="stop" else None
                def cp(deadline,cancel):
                    if stage in ("copy","hash"):signal.raise_signal(signal.SIGINT)
                    if stage=="timer":(self.root/"fired").touch()
                self.rt.copy=cp
                self.rt.recover=Mock(side_effect=lambda *args:signal.raise_signal(signal.SIGINT) if stage=="restart" else None)
                if stage=="ok":b.perform(self.rt);self.rt.finish.assert_called_once()
                else:
                    with self.assertRaises(watch.Failure) as e:b.perform(self.rt)
                    self.assertEqual(e.exception.code,1);self.rt.finish.assert_not_called()
                self.rt.recover.assert_called_once()
                (self.root/"fired").unlink(missing_ok=True)
    def test_timer_inactive(self):
        self.rt.timer.arm.side_effect=ValueError()
        self.rt.stop=Mock()
        with self.assertRaises(ValueError):b.perform(self.rt)
        self.rt.stop.assert_not_called()
    def test_transient(self):
        self.rt.snapshot=Mock(side_effect=[KeyError(),TypeError(),OSError(),StopIteration(),ValueError(),subprocess.TimeoutExpired("t",1),"baseline","baseline"])
        with patch.object(watch,"control"),patch.object(b.time,"sleep"):
            self.rt.recover("baseline",b.CLOCK()+10)
        self.assertEqual(self.rt.snapshot.call_count,8)
    def test_status(self):
        for state,writer,code in (("exited true 1",[],13),("exited false 137",[],13),("running false 0",["wrong"],11)):
            with patch.object(b,"inspect",return_value=state),patch.object(b,"writers",return_value=writer),patch.object(b,"run") as cmd:
                with self.assertRaises(watch.Failure) as e:watch.locked_control(b,self.root,"start")
                self.assertEqual(e.exception.code,code);cmd.assert_not_called()
    def test_double_start(self):
        (self.root/"stop-issued").write_text("old")
        with patch.object(watch,"eligible",side_effect=["exited","running"]),patch.object(b,"inspect",return_value="new"),patch.object(b,"run") as cmd:
            watch.locked_control(b,self.root,"start");watch.locked_control(b,self.root,"start")
            cmd.assert_called_once()
    def test_stream_checks(self):
        stage=self.root/"job";stage.mkdir()
        config=dict(backup_dir=str(self.root))
        with patch.object(watch,"state_path",lambda stage:stage),patch.object(b,"checked_config",return_value=config),patch.object(b.os,"geteuid",create=True,return_value=0),patch.object(b,"writers",return_value=[]),patch.object(b,"run",return_value=b"ro,private"),patch.object(b,"copy_worker") as stream:
            with self.assertRaises(ValueError):b.stream_entry("ro",str(stage),"config")
            (stage/"stop-issued").touch()
            b.stream_entry("ro",str(stage),"config")
            stream.assert_called_once_with("ro",str(stage),config)
            (stage/"fired").touch()
            with self.assertRaises(ValueError):b.stream_entry("ro",str(stage),"config")
    def test_uncertain_stop_still_checks_recovery(self):
        (self.root/"stop-issued").unlink()
        self.rt.stop=Mock(side_effect=ValueError())
        self.rt.recover=Mock()
        with self.assertRaises(watch.Failure) as e:b.perform(self.rt)
        self.assertEqual(e.exception.code,1)
        self.rt.recover.assert_called_once()
    def test_classify(self):
        for state,code in (("running",12),("exited",10)):
            self.rt.stop=Mock();self.rt.copy=Mock();self.rt.recover=Mock(side_effect=TimeoutError())
            with patch.object(watch,"eligible",return_value=state),self.assertRaises(watch.Failure) as e:b.perform(self.rt)
            self.assertEqual(e.exception.code,code);self.rt.finish.assert_not_called()
    def test_blank(self):
        with self.assertRaises(ValueError):b.checked_config("approval.json")
if __name__=="__main__":unittest.main(verbosity=2)

