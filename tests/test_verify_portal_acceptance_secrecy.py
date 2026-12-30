"""Leak harness scanner: folders are always descended and partial/encoded copies are found (synthetic values)."""
from __future__ import annotations

import os
from pathlib import Path
import time
import types

from tools import verify_portal_acceptance_secrecy as harness

TOKEN = ("eyJhbGciOiJSUzI1NiIsImtpZCI6InN5bnRoZXRpYyJ9.eyJpc3MiOiJodHRwczovL2lkcC5leGFtcGxlLnRlc3QiLCJzdWIiOiJzeW50aGV0aWMifQ"
         ".c3ludGhldGljLXNpZ25hdHVyZS1ieXRlcy0wMTIzNDU2Nzg5")
CODE = "c3ludGhldGljLWF1dGhvcml6YXRpb24tY29kZQ"


def make_old(path, seconds=3600):
    past = time.time() - seconds
    os.utime(path, (past, past))


def test_walk_descends_folders_that_existed_before_the_run(tmp_path):
    outer = tmp_path / "existing_dir"
    nested = outer / "nested"
    nested.mkdir(parents=True)
    old_file = nested / "old.txt"
    old_file.write_text("before", encoding="utf-8")
    untouched = nested / "untouched.txt"
    untouched.write_text("before", encoding="utf-8")
    for p in (old_file, untouched, nested, outer):
        make_old(p)
    since = time.time()
    old_file.write_text("modified during the run", encoding="utf-8")
    deeper = nested / "deeper"
    deeper.mkdir()
    (deeper / "new.txt").write_text("new during the run", encoding="utf-8")
    for p in (deeper, nested, outer):
        make_old(p)  # parent folders keep old times, as on a real disk where only the direct parent changes
    found = {p.relative_to(tmp_path).as_posix() for p in harness.walk_files(tmp_path, [], since)}
    assert found == {"existing_dir/nested/old.txt", "existing_dir/nested/deeper/new.txt"}


def test_walk_skips_listed_folders(tmp_path):
    (tmp_path / "skip").mkdir()
    (tmp_path / "skip" / "a.txt").write_text("x", encoding="utf-8")
    (tmp_path / "keep.txt").write_text("x", encoding="utf-8")
    found = harness.walk_files(tmp_path, [tmp_path / "skip"], time.time() - 60)
    assert [p.name for p in found] == ["keep.txt"]


def test_watcher_finds_partial_and_encoded_copies(tmp_path, monkeypatch):
    header, payload, _sig = TOKEN.split(".")
    monkeypatch.setattr(harness, "command_lines", lambda: ["chrome.exe --flag", "node driver " + TOKEN[:24]])
    since = time.time()
    (tmp_path / "profile").mkdir()
    (tmp_path / "profile" / "utf16.bin").write_bytes(("x" + payload + "y").encode("utf-16-le"))
    (tmp_path / "altered.txt").write_text(f"{header}.{payload}.AAAA", encoding="utf-8")
    (tmp_path / "encoded.txt").write_text("%3Fcode%3D" + CODE, encoding="utf-8")
    (tmp_path / "clean.txt").write_text("status 200", encoding="utf-8")
    make_old(tmp_path / "profile")
    watcher = harness.Watcher(lambda: [TOKEN, CODE], [(tmp_path, [])], since=since)
    watcher.scan_once()
    where = sorted(f["where"] for f in watcher.findings)
    assert len(where) == 4
    assert where[0].startswith("file") and any("utf16.bin" in w for w in where)
    assert any("altered.txt" in w for w in where) and any("encoded.txt" in w for w in where)
    assert any(w.startswith("process command line") for w in where)
    assert not any("clean.txt" in w for w in where)


def test_positive_controls_need_partial_matching(tmp_path, monkeypatch):
    monkeypatch.setattr(harness, "command_lines", lambda: ["python -c sleep Bearer " + harness.CONTROL_SECRET[:24]])
    watcher = harness.Watcher(lambda: [], [(tmp_path, [])], since=time.time())
    assert harness.positive_controls(watcher, tmp_path) == {"file": True, "commandLine": True}
    assert watcher.findings == []


def test_secret_exception_wrapper_puts_the_token_in_the_message():
    # The harness case is only meaningful if the wrapper's exception really carries the secret.
    slept = []
    namespace = {"time": types.SimpleNamespace(sleep=slept.append)}
    body = harness.SECRET_EXCEPTION_WRAPPER.split("def leaky_session", 1)[1].split("tool.Api.session", 1)[0]
    exec("import urllib.parse\ndef leaky_session" + body, namespace)  # noqa: S102 - constant test text
    try:
        namespace["leaky_session"](None, TOKEN)
    except RuntimeError as exc:
        message = str(exc)
    assert TOKEN in message and TOKEN[:40] in message and TOKEN.split(".")[1] in message
    assert slept == [5]  # waits so the open browser profile is sampled before the tool fails


# --- hardening regressions (fail on 1d02b390, pass after hardening) --------------------------

def _clean_cases(**overrides) -> dict[str, dict]:
    base_boundary = {"argvHasNoCredential": True, "environmentHasNoCredential": True}

    def mk(name, exit_code, status, *, checks=None, error=None, logout=None, secrets=4):
        return {
            "case": name,
            "toolExit": exit_code,
            "toolStatus": status,
            "toolChecks": checks or {},
            "toolError": error,
            "toolLogoutStep": logout,
            "toolBoundary": base_boundary,
            "secretsIssued": secrets,
            "filesRead": 10,
            "filesUnreadable": 0,
            "dirsUnreadable": 0,
            "filesOversized": 0,
            "browserProfileFilesRead": 5,
            "findingsDuringRun": [],
            "findingsAfterRun": [],
            "jwtShapedTextInOutputs": [],
            "positiveControlsDetected": {"file": True, "commandLine": True},
        }

    cases = {
        "success": mk("success", 0, "PASS", secrets=12),
        "failure": mk("failure", 1, "FAIL", checks={"login": False}),
        "timeout": mk("timeout", 1, "FAIL", error={"name": "timeout", "stage": "login"}, secrets=1),
        "secret-exception": mk("secret-exception", 1, "FAIL", error={"name": "internal-error", "stage": "login"},
                               secrets=4),
        "logout-error": mk("logout-error", 1, "FAIL", checks={"login": True, "logout": False},
                           logout={"idpLogoutStatus": 400, "backAtPortalLogin": False}),
        "logout-stalled": mk("logout-stalled", 1, "FAIL", checks={"login": True, "logout": False},
                             logout={"idpLogoutStatus": 200, "backAtPortalLogin": False}),
    }
    for key, patch in overrides.items():
        cases[key].update(patch)
    return cases


def _clean_system_temp(**overrides) -> dict:
    base = {
        "status": "PASS",
        "filesChecked": 20,
        "filesUnreadable": 0,
        "toolFilesUnreadable": 0,
        "toolUnreadableNames": [],
        "otherFilesUnreadable": 0,
        "toolDirsUnreadable": 0,
        "otherDirsUnreadable": 0,
        "toolFilesOversized": 0,
        "otherFilesOversized": 0,
        "findings": [],
        "controlFound": True,
    }
    base.update(overrides)
    return base


def test_unreadable_tool_file_fails_closed(tmp_path, monkeypatch):
    locked = tmp_path / "playwright_chromiumdev_profile-abc" / "locked.db"
    locked.parent.mkdir()
    locked.write_text(TOKEN, encoding="utf-8")
    since = time.time() - 5

    orig = harness.read_file_bytes

    def fail_locked(path: Path) -> bytes:
        if path.name == "locked.db":
            raise PermissionError("locked by browser")
        return orig(path)

    monkeypatch.setattr(harness, "read_file_bytes", fail_locked)
    watcher = harness.Watcher(lambda: [TOKEN], [(tmp_path, [])], since=since)
    watcher.scan_files()
    assert len(watcher.files_unreadable_unresolved) == 1

    cases = _clean_cases(success={"filesUnreadable": len(watcher.files_unreadable_unresolved)})
    status, checks, summary, rc = harness.evaluate_report(cases, _clean_system_temp())
    assert status == "FAIL" and rc == 1
    assert checks["allToolFilesReadable"] is False
    assert summary["toolFilesUnreadable"] == 1


def test_unreadable_external_system_temp_marks_unverified_with_count(tmp_path, monkeypatch):
    temp_root = tmp_path / "sys_temp"
    out_dir = tmp_path / "out"
    temp_root.mkdir()
    out_dir.mkdir()
    other_locked = temp_root / "other-app.lock"
    other_locked.write_text("unrelated", encoding="utf-8")
    since = time.time() - 5

    orig = harness.read_file_bytes

    def fail_other(path: Path) -> bytes:
        if path.name == "other-app.lock":
            raise PermissionError("locked by another program")
        return orig(path)

    monkeypatch.setattr(harness, "read_file_bytes", fail_other)
    sys_temp = harness.system_temp_after([TOKEN], since, out_dir, temp_root=temp_root)
    assert sys_temp["status"] == "UNVERIFIED"
    assert sys_temp["otherFilesUnreadable"] == 1
    assert sys_temp["toolFilesUnreadable"] == 0
    assert sys_temp["controlFound"] is True

    status, checks, summary, rc = harness.evaluate_report(_clean_cases(), sys_temp)
    assert status == "UNVERIFIED" and rc == 2
    assert checks["allToolFilesReadable"] is True
    assert checks["systemTempFullyScanned"] is False
    assert summary["otherSystemTempFilesUnreadable"] == 1
    assert summary["systemTempStatus"] == "UNVERIFIED"


def test_unreadable_tool_file_in_system_temp_fails_closed(tmp_path, monkeypatch):
    temp_root = tmp_path / "sys_temp"
    out_dir = tmp_path / "out"
    pw_dir = temp_root / "playwright_chromiumdev_profile-leftover"
    pw_dir.mkdir(parents=True)
    out_dir.mkdir()
    locked_pw = pw_dir / "Cookies"
    locked_pw.write_text("data", encoding="utf-8")
    since = time.time() - 5

    orig = harness.read_file_bytes

    def fail_pw(path: Path) -> bytes:
        if path.name == "Cookies":
            raise PermissionError("locked playwright file")
        return orig(path)

    monkeypatch.setattr(harness, "read_file_bytes", fail_pw)
    sys_temp = harness.system_temp_after([TOKEN], since, out_dir, temp_root=temp_root)
    assert sys_temp["status"] == "FAIL"
    assert sys_temp["toolFilesUnreadable"] == 1
    assert sys_temp["toolUnreadableNames"] == ["Cookies"]

    status, checks, summary, rc = harness.evaluate_report(_clean_cases(), sys_temp)
    assert status == "FAIL" and rc == 1
    assert checks["allToolFilesReadable"] is False
    assert summary["toolFilesUnreadable"] == 1


def test_transient_lock_resolved_on_later_read_clears_unresolved(tmp_path, monkeypatch):
    target = tmp_path / "profile.dat"
    target.write_text("clean", encoding="utf-8")
    since = time.time() - 5
    orig = harness.read_file_bytes
    attempts = {"n": 0}

    def flaky(path: Path) -> bytes:
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise PermissionError("temporarily locked")
        return orig(path)

    monkeypatch.setattr(harness, "read_file_bytes", flaky)
    watcher = harness.Watcher(lambda: [TOKEN], [(tmp_path, [])], since=since)
    watcher.scan_files()
    assert len(watcher.files_unreadable_unresolved) == 1
    watcher.scan_files()
    assert len(watcher.files_unreadable_unresolved) == 0
    assert len(watcher.files_unreadable) == 1


def test_walk_files_records_unreadable_dirs_and_oversized_files(tmp_path, monkeypatch):
    blocked_dir = tmp_path / "locked_dir"
    blocked_dir.mkdir()
    big_file = tmp_path / "huge.bin"
    big_file.write_bytes(b"0123456789")
    orig_scandir = os.scandir

    def fake_scandir(path):
        if Path(path) == blocked_dir:
            raise PermissionError("cannot list dir")
        return orig_scandir(path)

    monkeypatch.setattr(os, "scandir", fake_scandir)
    monkeypatch.setattr(harness, "MAX_FILE_BYTES", 5)
    bad_dirs: set[str] = set()
    over: set[str] = set()
    found = harness.walk_files(tmp_path, [], time.time() - 60, unreadable_dirs=bad_dirs, oversized=over)
    assert found == []
    assert str(blocked_dir) in bad_dirs
    assert str(big_file) in over


def test_all_clean_and_zero_unreadable_passes():
    status, checks, summary, rc = harness.evaluate_report(_clean_cases(), _clean_system_temp())
    assert status == "PASS" and rc == 0
    assert all(checks.values())
    assert summary["toolFilesUnreadable"] == 0
    assert summary["otherSystemTempFilesUnreadable"] == 0
