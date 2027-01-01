"""Signed host observations never retry the standard layout after a failed fixed check."""
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
import node_fixed_host as host


def test_damaged_binding_still_selects_fixed_path(tmp_path):
    assert not host.marked(tmp_path)
    (tmp_path/"fixed-host.sig").write_bytes(b"damaged")
    assert host.marked(tmp_path)
    with pytest.raises(ValueError,match="unsupported signed fixed layout"):
        host.dispatch(SimpleNamespace(command="repair-current",worker_root=tmp_path))


def test_signed_observation_compares_runtime_twice(tmp_path,monkeypatch):
    import json
    from types import ModuleType

    phase=ModuleType("peer_policy_phase")
    phase.strict=json.loads
    nonces = []
    def verify(proof,cert,scope,*,nonce):
        assert cert == b"synthetic certificate" and scope["nodeId"] == "synthetic"
        nonces.append(nonce)
    phase.verify_floor=verify
    monkeypatch.setitem(sys.modules,"peer_policy_phase",phase)
    cert=tmp_path/"node-cert.pem"
    cert.write_bytes(b"synthetic certificate")
    binding={"node":"synthetic","tenant":"fixture","epoch":"scope","generation":7,"executable":"d"*64,
             "container":"b"*64,"configSource":str(tmp_path)}
    running=dict(running=True,restarting=False,status="running",started="first")
    views=[]
    def inspect(*args):
        return views.pop(0)
    monkeypatch.setattr(host,"inspect_target",inspect)
    monkeypatch.setattr(host,"secure",lambda path:path)
    proof=dict(servingPID=1,journalUID=1000,servingExecutableSHA256=binding["executable"])
    def exec_node(args,**kw):
        assert args[args.index("--fixed-layout-generation")+1]=="7"
        assert args[args.index("--tls-key")+1]=="/config/node-key.pem"
        return subprocess.CompletedProcess(args,0,json.dumps(proof).encode())
    monkeypatch.setattr(host.subprocess,"run",exec_node)
    views.extend([(binding,running)]*4)
    assert host.observe(tmp_path,"e"*64) == proof
    assert len(nonces) == 2 and nonces[0] != nonces[1] and nonces[1] == "e"*64
    views.extend([(binding,running),(binding,dict(running,started="other"))])
    with pytest.raises(ValueError,match="changed during observation"):
        host.observe(tmp_path,"e"*64)
    monkeypatch.setattr(host.subprocess,"run",lambda *a,**k:subprocess.CompletedProcess([],1,b""))
    views.append((binding,running))
    with pytest.raises(ValueError,match="fixed floor observation failed"):
        host.observe(tmp_path,"e"*64)


@pytest.mark.parametrize("observations, expected_error", [
    ([b"old", b"new", b"new"], None), ([b"other"], "unexpected journal floor"),
    ([b"old", b"old"], "did not publish expected floor"),
])
def test_restart_waits_only_for_exact_floor_publication(monkeypatch, observations, expected_error):
    import node_fixed_runtime as runtime
    values = iter(observations)
    from node_fixed_files import time
    clock = iter([0, 0.1, 0.2, 0.3] if expected_error is None else [0.0, 0.1, 2.1])
    monkeypatch.setattr(runtime, "journal_floor", lambda binding, **kw: (next(values), 1))
    monkeypatch.setattr(time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(time, "sleep", lambda duration: None)
    if expected_error is None:
        runtime.wait_for_published_floor({}, b"old", b"new")
    else:
        with pytest.raises(ValueError, match=expected_error):
            runtime.wait_for_published_floor({}, b"old", b"new")


@pytest.mark.parametrize("boundary", ["before-rename", "after-rename", "unknown", "node-exited"])
def test_fixed_restart_observes_boundary_without_repeating_actions(monkeypatch, boundary, tmp_path):
    import node_fixed_runtime as runtime
    if sys.platform == "win32":
        # This action-order fixture replaces Docker; real flock runs on Linux.
        import contextlib
        import node_host_container
        monkeypatch.setattr(node_host_container, "boot_lock", lambda root: contextlib.nullcontext())
    policy = b'{"version":4}'
    old, new = b"pre-start floor", runtime.expected_floor(policy)
    binding = {"container": "synthetic"}
    states = iter(["running", "exited", "exited" if boundary == "node-exited" else "running"])
    def inspect(root):
        state = next(states)
        return binding, {"status":state, "running":state=="running", "restarting":False}
    monkeypatch.setattr(runtime,"inspect_target",inspect)
    actions = []
    monkeypatch.setattr(runtime,"docker_action",lambda action,cid: actions.append((action,cid)))
    monkeypatch.setattr(runtime,"read",lambda b,n: policy)
    values = [old]
    if boundary == "before-rename":
        values.append(old)
    if boundary in ("before-rename","after-rename"):
        values.extend([new,new])
    if boundary == "unknown":
        values.append(b"unexpected")
    def floor(b, *, with_identity=False):
        raw = values.pop(0)
        return (raw, 1) if with_identity else raw
    monkeypatch.setattr(runtime,"journal_floor",floor)
    if boundary in ("unknown","node-exited"):
        with pytest.raises(ValueError):
            runtime.restart(tmp_path)
    else:
        runtime.restart(tmp_path)
    assert not values and actions == [("stop","synthetic"),("start","synthetic")]


@pytest.mark.parametrize("failure", [FileNotFoundError,PermissionError])
def test_missing_mount_or_unknown_observer_errors_end_first_start(monkeypatch,failure):
    import node_fixed_runtime as runtime
    calls = []
    def floor(binding, **kw):
        calls.append(binding)
        raise failure()
    monkeypatch.setattr(runtime,"journal_floor",floor)
    with pytest.raises(failure):
        runtime.wait_for_published_floor({},None,b"expected")
    assert len(calls)==1


def test_first_floor_can_appear_only_after_approved_empty_journal(monkeypatch):
    import node_fixed_runtime as runtime
    samples = [runtime.MissingJournalFloor(), b"expected", b"expected"]
    def floor(binding, **kw):
        item = samples.pop(0)
        if isinstance(item,Exception):
            raise item
        return item, 1
    monkeypatch.setattr(runtime,"journal_floor",floor)
    runtime.wait_for_published_floor({},None,b"expected")
    assert not samples
    samples.append(runtime.MissingJournalFloor())
    with pytest.raises(runtime.MissingJournalFloor):
        runtime.wait_for_published_floor({},b"previous",b"expected")


@pytest.mark.parametrize("kind", ["stopped","settled"])
@pytest.mark.parametrize("phase", ["before-rename","after-rename","changing","missing"])
def test_checked_credential_sets_need_two_matching_observations(monkeypatch,kind,phase):
    import node_fixed_runtime as runtime
    # Stopped and settled reads cannot attach an unexplained change to a restart.
    versions = {"before-rename":[1,1],"after-rename":[2,2],"changing":[1,2],"missing":[None]}[phase]
    reads = []
    def sample():
        value=versions[len(reads)]
        reads.append(value)
        if value is None:
            raise FileNotFoundError
        return value
    if kind == "stopped":
        def stopped(root,expected):
            value=sample()
            return value, {"policy":value}
        monkeypatch.setattr(runtime,"_stopped_sample",stopped)
        measure=lambda: runtime.stopped_entries("root","context")
    else:
        monkeypatch.setattr(runtime,"NAMES",("policy",))
        monkeypatch.setattr(runtime,"inspect_target",lambda root: ({},{}))
        monkeypatch.setattr(runtime,"read",lambda binding,name: sample())
        measure=lambda: runtime.credential_archive("root")[1]
    if phase == "changing":
        with pytest.raises(ValueError,match="two consecutive reads differ"):
            measure()
    elif phase == "missing":
        with pytest.raises(FileNotFoundError):
            measure()
    else:
        assert measure()=={"policy":versions[-1]}
    assert reads==versions


def test_restart_after_first_completion_requires_authority(tmp_path, monkeypatch):
    import node_fixed_runtime as runtime
    (tmp_path / "first-fixed-finalized.json").touch()
    monkeypatch.setattr(runtime, "_challenge", None)
    monkeypatch.setattr(runtime, "inspect_target", lambda root: (
        {"container": "synthetic"}, {"running": True, "restarting": False}
    ))
    monkeypatch.setattr(runtime, "docker_action", lambda *args: pytest.fail("unexpected stop"))
    with pytest.raises(ValueError, match="fresh CP response"):
        runtime.restart(tmp_path)


def test_only_public_batch_timeout_coordinates_survive(tmp_path, capsys):
    from transition_failure_location import child_location, locations
    root = Path(__file__).resolve().parents[1]
    private = tmp_path / "stderr.txt"
    lines = ["node2 stage-leaf-rotation-batch db-before marker=0",
             "db-sample postgres pilot=901"]
    private.write_text("\n".join(lines + ["db-sample postgres pilot=901 details",
                                         "db-sample private pilot=10"]), encoding="ascii")
    child_location("three-renew", private, root)
    locations(capsys.readouterr().err.splitlines(), root)
    assert capsys.readouterr().out.splitlines()[:2] == lines


def test_fleet_child_public_categories(tmp_path, capsys):
    from transition_failure_location import child_location, locations
    from fleet_child import report
    root = Path(__file__).resolve().parents[1]
    report("install", "floor-pending")
    report("restore", "timeout")
    report("not-a-stage", "exit")
    report("worker", "not-a-reason")
    private = tmp_path / "private"
    private.write_text(capsys.readouterr().err + "fleet-child install exit extra\n"
                       "fleet-child worker private\nfleet-child private exit\n", encoding="ascii")
    child_location("five-renew", private, root)
    locations(capsys.readouterr().err.splitlines(), root)
    assert capsys.readouterr().out.splitlines() == [
        "fleet-child install floor-pending", "fleet-child restore timeout",
        "child-stage five-renew UnknownFailure",
    ]


def test_worker_install_diagnostic(tmp_path, capsys):
    import subprocess
    import sys
    from transition_failure_location import child_location, locations
    root = Path(__file__).resolve().parents[1]
    script = tmp_path / "worker_leaf_rotation.py"
    script.write_text("from peer_policy_phase import check\ndef main():\n    check()\nmain()\n")
    (tmp_path / "peer_policy_phase.py").write_text(
        "def check():\n    raise ValueError('Peer policy expiry is unsafe before active publication')\n")
    result = subprocess.run([sys.executable, str(root / "tests/renewal_worker_diagnostics.py"),
                             str(script), "install"], capture_output=True, text=True)
    assert result.returncode != 0
    private = tmp_path / "private"
    private.write_text("\n".join(line for line in result.stderr.splitlines()
                                 if line.startswith(("fleet-child ", "worker-frame "))))
    child_location("five-renew", private, root)
    locations(capsys.readouterr().err.splitlines(), root)
    assert capsys.readouterr().out.splitlines() == [
        "fleet-child install policy-expiry", "child-stage five-renew UnknownFailure",
        "worker_leaf_rotation.py:3", "peer_policy_phase.py:2",
    ]


def test_renewal_refusal_redacts_untrusted_fields(tmp_path, capsys):
    from transition_failure_location import child_location, locations, report_refusal
    root = Path(__file__).resolve().parents[1]
    private = tmp_path / "private"
    exc = ValueError("secret details")
    exc.sqlstate = "42501"
    report_refusal(exc, "publish")
    exc.sqlstate = "untrusted"
    report_refusal(exc, "observe-floor")
    private.write_text(capsys.readouterr().err + "renewal-refused hold ValueError secret\n"
                       "renewal-refused publish ValueError 42501 extra\n"
                       "renewal-refused hidden ValueError 42501\n"
                       "renewal-refused hold Secret 42501\n", encoding="ascii")
    child_location("four-renew", private, root)
    locations(capsys.readouterr().err.splitlines(), root)
    assert capsys.readouterr().out.splitlines() == [
        "renewal-refused publish ValueError 42501",
        "renewal-refused observe-floor ValueError unknown",
        "child-stage four-renew ValueError",
    ]

    # A failed replacement renewal used to drop the entire child traceback.
    # Keep only repository coordinates and the public exception class.
    source = root / "tests" / "five_fleet_stop.py"
    private.write_text(
        f'Traceback (most recent call last):\n  File "{source}", line 151, in publication\n'
        '  File "/private/secret.py", line 22, in unrelated\n'
        'ValueError: private deployment information\n', encoding="utf-8")
    child_location("five-rerenew", private, root)
    locations(capsys.readouterr().err.splitlines(), root)
    assert capsys.readouterr().out.splitlines() == [
        "child-stage five-rerenew ValueError", "five_fleet_stop.py:151",
    ]



@pytest.mark.parametrize("case", ["approved", "lower", "higher", "wrong-hash", "second", "old-content", "ctime", "length"])
@pytest.mark.skipif(sys.platform != "linux", reason="Linux descriptor and atomic rename semantics")
def test_exact_journal_publication(tmp_path, monkeypatch, case, capsys):
    import os
    import node_fixed_runtime as runtime
    import node_fixed_files as files
    from contextlib import contextmanager

    # Use real descriptors and rename while the prior file is still open.
    # Only map the disposable runner's uid to the packaged service uid.
    class Local:
        def __getattr__(self, name):
            return getattr(os, name)

        def mapped(self, info):
            fields = {k: getattr(info, k) for k in ("st_mode", "st_dev", "st_ino", "st_nlink", "st_ctime_ns", "st_size", "st_gid")}
            return SimpleNamespace(st_uid=1000, **fields)

        def fstat(self, fd):
            return self.mapped(os.fstat(fd))

        def stat(self, name, **kw):
            nonlocal reads
            if name == ".peer-policy":
                reads += 1
                if reads == 1 and case == "ctime":
                    os.utime(floor, ns=(1, 1))
                elif reads == 1 and case == "length":
                    floor.write_bytes(b"x")
                elif reads == 1 or case == "second":
                    replacement = floor.with_name("next")
                    replacement.write_bytes(new)
                    replacement.chmod(0o600)
                    os.replace(replacement, floor)
            return self.mapped(os.stat(name, **kw))

    @contextmanager
    def directory(binding, role):
        fd = os.open(tmp_path, os.O_DIRECTORY | os.O_RDONLY)
        try:
            yield fd
        finally:
            os.close(fd)

    old = runtime.expected_floor(b'{"version":2}')
    expected = runtime.expected_floor(b'{"version":3}')
    new = {"lower": runtime.expected_floor(b'{"version":1}'),
           "higher": runtime.expected_floor(b'{"version":4}'),
           "wrong-hash": runtime.expected_floor(b'{"version":3 }')}.get(case, expected)
    floor = tmp_path / "journal" / ".peer-policy"
    floor.parent.mkdir(mode=0o700)
    floor.write_bytes(b"other" if case == "old-content" else old)
    floor.chmod(0o600)
    reads = 0
    local = Local()
    monkeypatch.setattr(files, "os", local)
    monkeypatch.setattr(runtime, "os", local)
    monkeypatch.setattr(runtime, "directory", directory)
    if case == "approved":
        runtime.wait_for_published_floor({}, old, expected)
        assert reads == 3
    else:
        with pytest.raises(ValueError):
            runtime.wait_for_published_floor({}, old, expected)
        assert reads <= 2
    reason = {"old-content":"prior", "second":"repeat", "ctime":"ctime", "length":"length"}.get(case, "target")
    assert capsys.readouterr().err.splitlines() == ([] if case == "approved" else ["worker-observer floor-" + reason])


@pytest.mark.skipif(sys.platform != "linux", reason="Linux open descriptor semantics")
@pytest.mark.parametrize("phase", [
    "lookup", "opened", "first-stat", "reading", "read", "name-stat", "final-stat",
    "prior", "mode", "owner", "links", "missing", "new-mode", "target", "version",
    "other-file", "replaced-again",
])
def test_exact_journal_publication_boundaries(tmp_path, monkeypatch, capsys, phase):
    from contextlib import contextmanager
    import os
    import node_fixed_files as files
    import node_fixed_runtime as runtime

    previous = runtime.expected_floor(b'{"version":2}')
    expected = runtime.expected_floor(b'{"version":3}')
    if phase == "version":
        previous = expected
    journal = tmp_path / "journal"
    journal.mkdir(mode=0o700)
    name = "identity.json" if phase == "other-file" else ".peer-policy"
    path = journal / name
    path.write_bytes(b"other" if phase == "prior" else previous)
    path.chmod(0o640 if phase == "mode" else 0o600)
    if phase == "links":
        os.link(path, journal / "other")
    old = path.stat()
    opens = 0

    def publish():
        if phase == "missing":
            path.unlink()
            return
        temp = journal / "next"
        temp.write_bytes(previous if phase == "target" else expected)
        temp.chmod(0o640 if phase == "new-mode" else 0o600)
        os.replace(temp, path)

    class Local:
        stats = 0

        def __getattr__(self, key):
            return getattr(os, key)

        def mapped(self, info):
            fields = {key: getattr(info, key) for key in
                      ("st_mode", "st_dev", "st_ino", "st_nlink", "st_ctime_ns", "st_size", "st_gid")}
            uid = 0 if phase == "owner" and os.path.samestat(old, info) else 1000
            return SimpleNamespace(st_uid=uid, **fields)

        def open(self, entry, *args, **kw):
            nonlocal opens
            if entry == name:
                opens += 1
                if opens == 1 and phase == "lookup":
                    publish()
            fd = os.open(entry, *args, **kw)
            if entry == name and opens == 1 and phase in {
                "opened", "prior", "mode", "owner", "missing", "new-mode", "target", "version", "other-file"
            }:
                publish()
            if entry == name and phase == "replaced-again":
                publish()
            return fd

        def fstat(self, fd):
            info = os.fstat(fd)
            if os.path.samestat(info, old):
                self.stats += 1
                if (self.stats, phase) in {(1,"first-stat"), (2,"final-stat")}:
                    publish()
            return self.mapped(info)

        def stat(self, entry, **kw):
            if entry == name and opens == 1 and phase == "read":
                publish()
            info = os.stat(entry, **kw)
            if entry == name and opens == 1 and phase == "name-stat" and os.path.samestat(old, info):
                publish()
            return self.mapped(info)

        def fdopen(self, fd, *args, **kw):
            stream = os.fdopen(fd, *args, **kw)
            if phase != "reading" or opens != 1:
                return stream

            class Split:
                def __enter__(self):
                    return self

                def read(self, size):
                    head = stream.read(1)
                    publish()
                    return head + stream.read(size-1)

                def __exit__(self, *args):
                    stream.close()
            return Split()

    @contextmanager
    def directory(binding, role):
        fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            yield fd
        finally:
            os.close(fd)

    local = Local()
    monkeypatch.setattr(files, "os", local)
    monkeypatch.setattr(runtime, "os", local)
    monkeypatch.setattr(runtime, "directory", directory)
    if phase == "other-file":
        fd = os.open(journal, os.O_RDONLY | os.O_DIRECTORY)
        try:
            with pytest.raises(ValueError, match="unsafe fixed credential"):
                files.checked_file(fd, name)
        finally:
            os.close(fd)
        return
    if phase in {"lookup", "opened", "first-stat", "reading", "read", "name-stat", "final-stat"}:
        runtime.wait_for_published_floor({}, previous, expected)
        assert opens == (2 if phase == "lookup" else 3)
        assert not capsys.readouterr().err
    else:
        with pytest.raises(ValueError):
            runtime.wait_for_published_floor({}, previous, expected)
        reason = {"new-mode":"mode", "replaced-again":"repeat"}.get(phase, phase)
        assert capsys.readouterr().err.splitlines() == ["worker-observer floor-" + reason]
        assert opens <= 2


@pytest.mark.parametrize("boundary,expected", [
    ("stopped", 43), ("replaced", 42), ("old-policy", None), ("other-proposal", None),
    ("duplicate-active", ValueError), ("duplicate-journal", ValueError), ("duplicate-grant", ValueError),
])
def test_missing_recovery_floor(tmp_path, monkeypatch, boundary, expected):
    import json
    from uuid import uuid4
    import node_fixed_files as files

    home = tmp_path / "overlap-recovery"
    attempt = str(uuid4())
    folder = home / ("ATTEMPT-" + attempt)
    folder.mkdir(parents=True)
    documents = {
        "active": (home / "active.json", dict(attemptId=attempt, proposal="a" * 64)),
        "journal": (tmp_path / "leaf-rotation.json", dict(
            proposalDigest=("b" if boundary == "other-proposal" else "a") * 64, phase="finalizing")),
        "grant": (folder / "grant.json", dict(finalPolicySha256=host.digest(b"final"))),
    }
    assert host.missing_recovery_floor(tmp_path) is None
    for name, (path, document) in documents.items():
        raw = json.dumps(document)
        if boundary == "duplicate-" + name:
            raw = raw[:-1] + "," + raw[1:]
        path.write_text(raw, encoding="utf-8")
    running = boundary != "stopped"
    state = dict(status="running" if running else "exited", running=running, restarting=False)
    monkeypatch.setattr(host, "secure", lambda path: path)
    monkeypatch.setattr(host, "inspect_target", lambda root: ({}, state))
    monkeypatch.setattr(files, "read", lambda binding, name: b"old" if boundary == "old-policy" else b"final")
    if expected is ValueError:
        with pytest.raises(ValueError, match="duplicate field"):
            host.missing_recovery_floor(tmp_path)
    else:
        assert host.missing_recovery_floor(tmp_path) == expected
