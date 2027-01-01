"""CI-only function names. Do not record arguments or local values."""
import atexit
import os
import sys

if os.getenv("TRACE_DIR") and hasattr(sys, "monitoring"):
    seen = set()
    mon = sys.monitoring

    def record(code, offset):
        path = code.co_filename
        if "/tools/" in path or "/deploy/lan/" in path:
            seen.add(os.path.basename(path) + " " + str(code.co_firstlineno) + " " + code.co_qualname)
        return mon.DISABLE

    @atexit.register
    def report():
        mon.set_events(4, 0)
        with open(os.path.join(os.environ["TRACE_DIR"], str(os.getpid())+".txt"),"w") as out:
            for item in sorted(seen):
                print(item, file=out)

    mon.use_tool_id(4,"field-calls")
    mon.register_callback(4,mon.events.PY_START,record)
    mon.register_callback(4,mon.events.PY_RESUME,record)
    mon.set_events(4,mon.events.PY_START | mon.events.PY_RESUME)
