"""Run the unmodified harness and retain its own failure line numbers only."""
import json
import os
from pathlib import Path
import sys
import runpy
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


def run_renewal(program):
    """Retain code locations when the renewal CLI maps an exception to exit 2."""
    target = Path(program).resolve(strict=True)
    if target != Path.cwd() / "tests/five_fleet_renew_stage.py":
        raise ValueError("unexpected stage program")

    def report(frame, event, arg):
        if event == "exception":
            for entry in traceback.extract_tb(arg[2]):
                source = Path(entry.filename).resolve()
                if source.is_relative_to(Path.cwd()):
                    print(f'  File "{source}", line {entry.lineno}, in stage', file=sys.stderr)
        return report

    def select(frame, event, arg):
        if frame.f_code.co_filename == str(target) and frame.f_code.co_name == "run":
            return report
        return None

    sys.argv = [str(target)]
    sys.path[0] = str(target.parent)
    sys.settrace(select)
    try:
        runpy.run_path(str(target), run_name="__main__")
    finally:
        sys.settrace(None)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--renewal":
        run_renewal(sys.argv[2])
        raise SystemExit(0)
    sys.setprofile(record_failure)
    try:
        status = harness.main()
    finally:
        sys.setprofile(None)
    raise SystemExit(status)
