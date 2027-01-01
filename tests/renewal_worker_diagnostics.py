"""Expose only packaged worker source coordinates when its CLI catches a denial."""
import re
import runpy
import sys
from pathlib import Path


def main():
    target = Path(sys.argv[1]).resolve(strict=True)
    if target.name not in {"worker_leaf_rotation.py", "node_contribution_enrollment.py", "lan_pilot.py"}:
        raise ValueError("unexpected diagnostic target")
    sys.argv = [str(target), *sys.argv[2:]]
    from transition_failure_location import CHILD_ERRORS
    from fleet_child import report
    sys.path[0] = str(target.parent)
    def trace(frame, event, arg):
        if event == "exception":
            if isinstance(arg[1], SystemExit):
                return trace
            reason = re.fullmatch(r"fixed floor observation failed [(](docker|arguments|floor|response|unknown)[)]", str(arg[1]))
            if sys.argv[1:2] == ["observe-floor"]:
                kind = type(arg[1]).__name__
                code = reason[1] if reason else "unknown"
                if str(arg[1]) == "fixed serving process is unavailable":
                    code = "not-running"
                print("renewal-refused", "observe-floor",
                      kind if kind in CHILD_ERRORS else "UnknownFailure", code, file=sys.stderr)
            if reason:
                print("worker-observer " + reason[1], file=sys.stderr)
            category = {
                "Peer policy expiry is unsafe before active publication": "policy-expiry",
                "fixed target did not stop": "not-stopped",
                "fixed target failed to start": "not-started",
                "adoption check refused": "adoption",
                "unexpected journal floor during restart": "floor-change",
                "unexpected replacement floor": "floor-change",
                "unexpected displaced floor": "floor-change",
                "stable read deadline exceeded": "floor-pending",
                "signed mount sources differ from the host binding": "host-layout",
            }.get(str(arg[1]))
            if not category:
                category = {"PublicationPending":"floor-pending", "FileNotFoundError":"missing",
                            "PermissionError":"permission", "TimeoutExpired":"timeout"}.get(
                                type(arg[1]).__name__, "invalid")
            report(sys.argv[1], category)
            tb = arg[2]
            while tb:
                path = Path(tb.tb_frame.f_code.co_filename)
                if path.parent in (target.parent, target.parent.parent/"deploy/lan") and re.fullmatch(r"[a-z_][a-z_0-9]*\.py", path.name):
                    print(f"worker-frame {path.name}:{tb.tb_lineno}", file=sys.stderr)
                tb = tb.tb_next
        return trace

    def select(frame, event, arg):
        if frame.f_code.co_name == "main" and frame.f_code.co_filename == str(target):
            return trace
        return None

    sys.settrace(select)
    try:
        runpy.run_path(str(target), run_name="__main__")
    finally:
        sys.settrace(None)


if __name__ == "__main__":
    main()

