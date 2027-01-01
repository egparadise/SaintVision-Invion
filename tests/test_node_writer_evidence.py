"""Disposable process and database answers. Never open Docker or the operator's key folder."""
import json
from pathlib import Path
import sys
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"tools"))
import node_writer_evidence as evidence
import node_writer_window as window
import node_bootstrap_windows as windows
import node_fixed_backup as backup
import node_transition_approval as approval


@pytest.fixture
def stopped(tmp_path, monkeypatch):
    tenant, epoch = str(uuid4()), str(uuid4())
    names = {evidence.API: "exited", evidence.WORKER: "exited", evidence.OBSERVER: "exited",
             "saintvision-postgres": "running", "saintvision-minio": "running"}
    def inspect(name):
        return [approval.digest(name.encode()), names[name], 0, False, False,
                "2026-01-01T00:00:00Z", "2026-01-01T01:00:00Z", 0, "unless-stopped"]
    def run(*args, **kwargs):
        if args[0].endswith("pgrep"):
            return
        if args[0].endswith("systemctl"):
            return "LoadState=loaded\nActiveState=inactive\nUnitFileState=disabled"
        assert "ls" in args
        return "\n".join(k+"|"+v for k,v in names.items())
    monkeypatch.setattr(evidence, "run", run)
    monkeypatch.setattr(evidence, "TRUST", tmp_path)
    monkeypatch.setattr(window, "inspect_stopped", inspect)
    for module in (evidence, windows, approval, backup):
        monkeypatch.setattr(module, "secure", lambda p,**kw:p)
    return names,tenant,epoch


@pytest.mark.parametrize("name",[evidence.API,evidence.WORKER,evidence.OBSERVER,evidence.LIMITED])
@pytest.mark.parametrize("status",["running","restarting","paused","created"])
def test_refuse_any_live_writer(stopped,name,status):
    names,_,epoch = stopped
    names[name] = status
    with pytest.raises(ValueError):
        evidence.inventory(epoch)


def test_missing_observer_needs_independent_inventory(stopped):
    names,_,epoch = stopped
    del names[evidence.OBSERVER]
    with pytest.raises(ValueError):
        evidence.inventory(epoch)


def test_limited_server_history(stopped,tmp_path):
    names,_,epoch = stopped
    assert len(evidence.inventory(epoch)) == 3
    folder = tmp_path/"approval-only"
    folder.mkdir()
    with pytest.raises(ValueError):
        evidence.inventory(epoch)
    names[evidence.LIMITED] = "exited"
    row = window.inspect_stopped(evidence.LIMITED)
    start = row.copy()
    start[1] = "running"
    start[3] = True
    record = dict(started=start,stopped=row,operation=str(uuid4()),purpose="fixture")
    path = folder/"latest.json"
    path.write_text(json.dumps(record))
    assert len(evidence.inventory(epoch)) == 4
    path.write_text(json.dumps(dict(record, started=[start[0], "exited", *start[2:]])))
    with pytest.raises(ValueError, match="stop history"):
        evidence.inventory(epoch)
    for wrong in (None, row[:-1], ["f"*64]+row[1:]):
        path.write_text(json.dumps(dict(record,stopped=wrong)))
        with pytest.raises(ValueError):
            evidence.inventory(epoch)


def test_auxiliary_active_or_unreadable(stopped,monkeypatch):
    real = evidence.run
    for result in ("", "LoadState=loaded\nActiveState=active\nUnitFileState=static",
                   "LoadState=loaded\nActiveState=inactive\nUnitFileState=enabled"):
        monkeypatch.setattr(evidence, "run", lambda *a, **kw: result if "show" in a else real(*a,**kw))
        with pytest.raises(ValueError):
            evidence.auxiliary()


def test_pc5_encrypted_key_and_exact_signature(stopped,tmp_path,monkeypatch):
    from cryptography.hazmat.primitives.serialization import load_pem_private_key
    import secrets
    _,tenant,epoch = stopped
    monkeypatch.setattr(windows, "TRUST", tmp_path)
    home = tmp_path/"writer-operator"
    home.mkdir()
    phrase = secrets.token_bytes(32)
    monkeypatch.setattr(evidence,"password",lambda:phrase)
    pin = evidence.pc5("keygen",None)
    encrypted = (home/"operator.pk8").read_bytes()
    with pytest.raises(TypeError):
        load_pem_private_key(encrypted,password=None)
    assert pin == (home/"operator.spki-sha256").read_text().strip()
    with pytest.raises(ValueError):
        evidence.pc5("keygen",None)
    folder = home/"writer-windows"/tenant/epoch
    folder.mkdir(parents=True)
    transfer = tmp_path/"transfer"
    transfer.mkdir()
    doc = dict(purpose=window.PURPOSE, tenant=tenant, epoch=epoch, writers=evidence.inventory(epoch),
               logins=["runtime"], expires=(evidence.datetime.now(evidence.timezone.utc)+
               evidence.timedelta(minutes=30)).isoformat())
    raw = evidence.canonical(doc)
    (transfer/"stopped.json").write_bytes(raw)
    with pytest.raises(ValueError):
        evidence.pc5("sign",transfer,"0"*64)
    monkeypatch.setattr("builtins.input",lambda _: "SIGN")
    monkeypatch.setattr(evidence,"password",lambda: b"wrong")
    with pytest.raises(ValueError):
        evidence.pc5("sign",transfer,approval.digest(raw))
    assert not (transfer/"stopped.sig").exists()
    monkeypatch.setattr(evidence,"password",lambda:phrase)
    evidence.pc5("sign",transfer,approval.digest(raw))
    for name in ("stopped.json","stopped.sig"):
        (folder/name).write_bytes((transfer/name).read_bytes())
    monkeypatch.setattr(evidence,"logins",lambda c:["runtime"])
    assert window.load_window(home,tenant,epoch,object())["writers"] == doc["writers"]
    stopped[0][evidence.LIMITED] = "running"
    with pytest.raises(ValueError):
        window.load_window(home,tenant,epoch,object())


@pytest.mark.skipif(sys.platform != "win32", reason="native NTFS owner and DACL test")
def test_pc5_operator_rejects_additional_system_read(monkeypatch):
    import os
    from pathlib import Path
    import subprocess
    import tempfile

    with tempfile.TemporaryDirectory(dir=Path.home()) as directory:
        folder = Path(directory)
        monkeypatch.setattr(windows, "TRUST", folder)
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        script = r"""
$me=[Security.Principal.WindowsIdentity]::GetCurrent().User
$acl = [Security.AccessControl.DirectorySecurity]::new()
$acl.SetAccessRuleProtection($true,$false)
$acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($me,'FullControl','ContainerInherit,ObjectInherit','None','Allow'))
[IO.Directory]::SetAccessControl($env:SV_CHECK_PATH,$acl)

"""
        env = dict(os.environ, SV_CHECK_PATH=directory)
        subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-Command",
                        "$ErrorActionPreference='Stop'\n" + script], env=env, check=True)
        assert windows.secure(folder,owner_only=True) == folder
        path = folder / "public"
        path.write_bytes(b'fixture')
        assert windows.secure(path,owner_only=True) == path
        subprocess.run(["icacls.exe", str(path), "/grant", "*S-1-5-18:R"], capture_output=True, check=True)
        with pytest.raises(ValueError, match="ACL"):
            windows.secure(path,owner_only=True)
