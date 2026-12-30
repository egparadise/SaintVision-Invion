"""Installed only in the disposable two-host image. Record source coordinates on refusal."""
import json
import os
from pathlib import Path
import sys


def capture(frame, event, value):
    if event != "exception":
        return capture
    trace = value[2]
    locations = []
    while trace is not None:
        name = Path(trace.tb_frame.f_code.co_filename).name
        if name in {"node_first_release_cli.py", "node_first_release_lineage.py", "node_finalization_release.py",
                    "node_fixed_backup.py", "node_transition_approval.py", "node_transition_closure.py"}:
            locations.append([name, trace.tb_lineno])
        trace = trace.tb_next
    if locations:
        fd = os.open("/tmp/issuer-coordinates.json", os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as out:
            json.dump(locations, out)
    return capture


def select(frame, event, value):
    if (event == "call" and frame.f_code.co_name == "main" and
            Path(frame.f_code.co_filename).name == "node_first_release_cli.py"):
        return capture


if Path(sys.argv[0]).name == "node_first_release_cli.py":
    sys.settrace(select)
