"""Pause a real disposable issuer at a named boundary; never loaded by the product."""
import os
from pathlib import Path
import runpy
import signal
import sys


def main():
    point,script,*argv=sys.argv[1:]
    if os.environ.get("FIRST_RELEASE_FIXTURE")!="1":
        raise ValueError("disposable test invocation required")
    marker=Path("/vault/pause")
    def trace(frame,event,value):
        name=frame.f_code.co_name
        module=Path(frame.f_code.co_filename).name
        custody=(module=="node_finalization_release.py" and name=="authenticate" and event=="return" and
                 frame.f_locals.get("name")=="control-db.dump")
        record=module=="node_first_release_cli.py" and name=="publish" and event=="return"
        target=frame.f_locals.get("path") if record else None
        boundary=custody if point=="age" else record and (
            (point=="record" and target.parent.name=="first-release-history") or
            (point=="first-output" and target.name=="permit.json"))
        if point=="signed":
            boundary=module=="node_finalization_release.py" and name=="issue" and event=="return" and value is not None
        if boundary:
            sys.settrace(None)
            marker.write_text(str(os.getpid()))
            os.kill(os.getpid(),signal.SIGSTOP)
        return trace
    sys.argv=[script,*argv]
    sys.path.insert(0,str(Path(script).parent))
    sys.settrace(trace)
    runpy.run_path(script,run_name="__main__")


if __name__=="__main__":
    main()
