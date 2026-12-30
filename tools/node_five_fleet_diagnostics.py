"""Run the unmodified harness and retain its own failure line numbers only."""
import json
import os
from pathlib import Path
import sys
import traceback

import node_five_fleet_harness as harness


def record_failure(frame, event, arg):
    if event != "call" or frame.f_code is not harness.Harness.result.__code__:
        return
    error = frame.f_locals.get("error")
    if error is None:
        return
    lines = [entry.lineno for entry in traceback.extract_tb(error.__traceback__)
             if Path(entry.filename).resolve() == Path(harness.__file__).resolve()]
    with Path(os.environ["HARNESS_FAILURE_LINES"]).open("x", encoding="ascii") as output:
        json.dump(lines, output)


if __name__ == "__main__":
    sys.setprofile(record_failure)
    try:
        status = harness.main()
    finally:
        sys.setprofile(None)
    raise SystemExit(status)
