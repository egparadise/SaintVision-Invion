"""File review preserves the exact approved metadata even when previews are omitted."""

import base64
import hashlib

from inv.resume_changes import changes, TEXT_BYTES, DIFF_BYTES, RESPONSE_TEXT_BYTES
from inv.contracts import validate_contract


def snapshot(items):
    return {
        "directories": [],
        "files": [
            dict(
                path=path,
                sha256=hashlib.sha256(data).hexdigest(),
                sizeBytes=len(data),
                dataBase64=base64.b64encode(data).decode(),
                executable=mode,
            )
            for path, (data, mode) in items.items()
        ],
    }, {path: data for path, (data, _) in items.items()}


def test_sorted_changes_include_mode_and_final_newline():
    old = snapshot({"gone": (b"gone", False), "mode": (b"x", False), "line": (b"line", False)})
    new = snapshot({"new": (b"new", False), "mode": (b"x", True), "line": (b"line\n", False)})
    assert changes(old, old) == {"files": [], "directories": []}
    rows = changes(old, new)["files"]
    for item in rows:
        validate_contract("ResumeFileChange", item)
    gone, line, mode, added = rows
    assert gone["change"] == "removed" and gone["after"] is None
    assert added["change"] == "added" and added["before"] is None
    assert mode["change"] == "modified" and mode["after"]["executable"]
    assert not mode["before"]["executable"] and mode["textDiff"] == ""
    assert "No newline" in line["textDiff"] and "+line" in line["textDiff"]


def test_omitted_content_keeps_size_and_digest():
    for data, binary in [(b"abc\x00", True), (b"\xff", True), (b"x" * (TEXT_BYTES + 1), False)]:
        (row,) = changes(snapshot({}), snapshot({"x": (data, False)}))["files"]
        assert row["truncated"] and "textDiff" not in row
        side = row["after"]
        assert side["binary"] is binary and side["truncated"]
        assert "dataBase64" not in side and side["sizeBytes"] == len(data)
        assert side["sha256"] == hashlib.sha256(data).hexdigest()


def test_preview_budget_never_removes_paths():
    rows = changes(snapshot({}), snapshot({str(i): (b"a" * TEXT_BYTES, False) for i in range(16)}))[
        "files"
    ]
    assert len(rows) == 16 and rows[-1]["truncated"] and not rows[0]["truncated"]
    assert all(len(row.get("textDiff", "").encode()) <= DIFF_BYTES for row in rows)
    assert (
        sum(
            len(row.get("textDiff", "").encode())
            + len(base64.b64decode(row["after"].get("dataBase64", "")))
            for row in rows
        )
        <= RESPONSE_TEXT_BYTES
    )


def test_editor_preserves_empty_directory_as_approval_change():
    from inv.ids import new_id
    from inv.workspace_editor import edited_snapshot
    from inv.workspace_files import canonical, decode_snapshot

    workspace = new_id("wsp")
    original = canonical(
        dict(
            format="workspace-snapshot:1",
            workspaceId=workspace,
            **snapshot({"main.py": (b"pass", False)})[0],
        )
    )
    add = dict(path="extra/x", expectedSha256=None, dataBase64="eA==", executable=False)
    remove = dict(add, expectedSha256=hashlib.sha256(b"x").hexdigest(), dataBase64=None)
    interim = edited_snapshot(original, workspace, [add])
    edited = edited_snapshot(interim, workspace, [remove])
    assert original != edited
    old, new = (decode_snapshot(data, workspace) for data in (original, edited))
    for first, second, kind in [(old, new, "added"), (new, old, "removed")]:
        diff = changes(first, second)
        assert diff == {"files": [], "directories": [{"path": "extra", "change": kind}]}
        validate_contract("ResumeDirectoryChange", diff["directories"][0])
