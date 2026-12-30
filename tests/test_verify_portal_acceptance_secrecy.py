"""Leak harness scanner: folders are always descended and partial/encoded copies are found (synthetic values)."""
from __future__ import annotations

import os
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
