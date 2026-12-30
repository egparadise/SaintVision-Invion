"""Crash the synthetic operator process immediately after a real child command commits."""
import dis
import os
from pathlib import Path
import runpy
import signal
import sys


def run():
    boundary, program, *args = sys.argv[1:]
    target = Path(program).resolve()
    if boundary not in {"enrollment", "handover"} or target.name != "node_fleet_handover.py":
        raise ValueError("unsupported interruption target")
    def trace(frame, event, value):
        if (event == "return" and frame.f_code.co_name == "command" and frame.f_code.co_filename == str(target)
                and dis.opname[frame.f_code.co_code[frame.f_lasti]] in ("RETURN_VALUE", "RETURN_CONST")):
            argv = [str(a) for a in frame.f_locals["argv"]]
            enrollment = Path(argv[0]).name == "node_transition.py" and argv[1:2] == ["enroll"]
            handover = Path(argv[0]).name == "lan_pilot.py" and "prepare-authorized-batch" in argv
            if (boundary == "enrollment" and enrollment) or (boundary == "handover" and handover):
                os.kill(os.getpid(), signal.SIGKILL)
        return trace
    sys.argv = [str(target), *args]
    sys.path.insert(0, str(target.parent))
    sys.settrace(trace)
    runpy.run_path(str(target), run_name="__main__")
    raise AssertionError("operator command exited without the required interruption")


if __name__ == "__main__":
    run()
