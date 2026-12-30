"""Name the desktop-browser run whose report may stand for one commit.

Reads ``gh run list --json databaseId,headSha,status,conclusion,createdAt`` on standard input and
prints ``<run id>``, or nothing. Only the newest finished run counts, and only when it succeeded
on exactly this commit: the lane uploads its report even when a later check fails, and an older
success does not outlive a newer failure.
"""

from __future__ import annotations

import json
import re
import sys


def select(runs: list[dict], sha: str) -> int | None:
    finished = [run for run in runs if run["headSha"] == sha and run["status"] == "completed"]
    if not finished:
        return None
    newest = max(finished, key=lambda run: (run["createdAt"], run["databaseId"]))
    return newest["databaseId"] if newest["conclusion"] == "success" else None


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or not re.fullmatch(r"[0-9a-f]{40}", argv[0]):
        print("REFUSED: give the full commit", file=sys.stderr)
        return 2
    found = select(json.load(sys.stdin), argv[0])
    if found is not None:
        print(found)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
