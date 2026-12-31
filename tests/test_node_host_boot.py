"""The install grant cannot authorize subsequent boot or bypass local containment."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"tools"))
import node_host_boot as boot
import node_host_container as container


@pytest.mark.parametrize("action", ["isolate", "retire", "pause"])
@pytest.mark.parametrize("before,after", [("old", "new"), ("new", "old")])
def test_waiting_stop_cannot_report_success_after_unit_handoff(tmp_path, monkeypatch, action, before, after):
    from contextlib import contextmanager
    unit = tmp_path / "service"
    root = tmp_path / before
    root.mkdir()
    unit.write_bytes(before.encode())

    @contextmanager
    def delayed_lock(path):
        assert path == root
        unit.write_bytes(after.encode())
        yield

    monkeypatch.setattr(boot, "boot_lock", delayed_lock)
    monkeypatch.setattr(boot, "secure", lambda path: path)
    monkeypatch.setattr(boot, "UNIT_PATH", unit)
    monkeypatch.setattr(boot, "unit", lambda path: path.name.encode())
    monkeypatch.setattr(boot, "system", lambda *args: pytest.fail("stale service action"))
    monkeypatch.setattr(sys, "argv", ["boot", action, "--worker-root", str(root)])
    with pytest.raises(container.BootRefusal, match="stop not confirmed"):
        boot.main()
    assert not list(root.iterdir())


@pytest.mark.parametrize("policy,size,count,driver,accepted", [
    ("no","5m","3","json-file",True), ("always","5m","3","json-file",False),
    ("unless-stopped","5m","3","json-file",False), ("no","50m","3","json-file",False),
    ("no","5m","30","json-file",False), ("no","5m","3","local",False)])
def test_policy_is_independent_of_layout_signature(monkeypatch, policy, size, count, driver, accepted):
    restart = dict(Name=policy,MaximumRetryCount=0)
    logs = dict(Type=driver,Config={"max-size":size,"max-file":count})
    monkeypatch.setattr(container,"docker",lambda *args: json.dumps(restart)+" "+json.dumps(logs))
    if accepted:
        container.check_policy("1"*64)
    else:
        with pytest.raises(ValueError):
            container.check_policy("1"*64)


@pytest.mark.parametrize("state",["running no","exited always","created unless-stopped","restarting no"])
def test_predecessor_never_restarted(state,monkeypatch):
    monkeypatch.setattr(container,"docker",lambda *args: state)
    with pytest.raises(ValueError):
        container.stopped("0"*64)


@pytest.mark.parametrize("marker",["boot-retired","boot-isolated","boot-paused"])
def test_block_before_reading_grant(tmp_path,marker):
    (tmp_path/marker).touch()
    with pytest.raises(ValueError,match="blocked"):
        boot.enable(tmp_path,b"",b"")


def test_missing_work_image_refused(monkeypatch):
    monkeypatch.setattr(container,"docker",lambda *args: "sha256:"+"2"*64)
    with pytest.raises(ValueError):
        container.local_image("sha256:"+"1"*64)


def test_unfinished_renewal_prevents_boot(monkeypatch,tmp_path):
    monkeypatch.setattr(boot,"secure",lambda p:p)
    (tmp_path/"leaf-rotation.json").write_text('{"phase":"finalizing"}')
    with pytest.raises(ValueError,match="unfinished"):
        boot.pin(tmp_path,"0"*64)


@pytest.mark.parametrize("different",["container","layout","policy","host","certificate","previous","expired","old-heartbeat",None])
def test_enable_binds_current_identity(tmp_path,monkeypatch,different):
    now = datetime.now(timezone.utc)
    facts = dict.fromkeys(["container","previous","host","policy","certificate","layout"],"a"*64)
    target = facts.copy()
    if different in target:
        target[different] = "b"*64
    grant = dict(target=target,observed=(now-timedelta(seconds=321 if different=="expired" else 1)).isoformat(),
                 expires=(now+timedelta(seconds=10)).isoformat())
    monkeypatch.setattr(boot,"signed_document",lambda *a:grant)
    started = now-timedelta(seconds=0 if different=="old-heartbeat" else 5)
    monkeypatch.setattr(boot,"pin",lambda *a:(facts,dict(running=True,restarting=False,started=started.isoformat())))
    monkeypatch.setattr(boot,"UNIT_PATH",tmp_path/"unit")
    monkeypatch.setattr(boot,"unit",lambda root:b"unit")
    monkeypatch.setattr(boot,"secure",lambda p:p)
    calls = []
    monkeypatch.setattr(boot,"save",lambda *a:calls.append(a))
    monkeypatch.setattr(boot,"system",lambda *a:calls.append(a))
    if different:
        with pytest.raises(ValueError):
            boot.enable(tmp_path,b"",b"")
        assert not calls
    else:
        boot.enable(tmp_path,b"",b"")
        assert calls[0][0] == tmp_path/"boot-pin.json"
        assert "admittedAt" in json.loads(calls[0][1])
        assert calls[-3] == ("enable","--now",boot.UNIT)


@pytest.mark.parametrize("active,sub,enabled,pid,control,accept", [
    ("inactive","dead","disabled",0,0,True),
    ("failed","failed","disabled",0,0,True),
    ("failed","failed","enabled",0,0,False),
    ("failed","failed","disabled",1,0,False),
    ("failed","failed","disabled",0,1,False),
    ("active","running","disabled",1,0,False),
    ("activating","auto-restart","disabled",0,0,False),
    ("inactive","auto-restart","disabled",0,0,False),
])
def test_reset_only_stopped_failed_unit(monkeypatch,active,sub,enabled,pid,control,accept):
    def output(a,s,e,p,c):
        return f"ActiveState={a}\nSubState={s}\nUnitFileState={e}\nMainPID={p}\nControlPID={c}\n"
    states = iter([output(active,sub,enabled,pid,control),output("inactive","dead","disabled",0,0)])
    calls = []
    monkeypatch.setattr(boot.subprocess,"check_output",lambda *a,**kw:next(states))
    monkeypatch.setattr(boot,"system",lambda *a:calls.append(a))
    if accept:
        boot.verify_disabled()
    else:
        with pytest.raises(ValueError):
            boot.verify_disabled()
    assert calls == ([("reset-failed",boot.UNIT)] if accept and active=="failed" else [])


def test_failed_unit_must_be_rechecked(monkeypatch):
    status = "ActiveState=failed\nSubState=failed\nUnitFileState=disabled\nMainPID=0\nControlPID=0\n"
    monkeypatch.setattr(boot.subprocess,"check_output",lambda *a,**kw:status)
    monkeypatch.setattr(boot,"system",lambda *a:None)
    with pytest.raises(ValueError):
        boot.verify_disabled()
