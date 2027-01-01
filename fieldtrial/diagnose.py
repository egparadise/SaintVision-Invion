"""Disposable host only. Never emit exception text or arguments."""
import sys
import traceback
from pathlib import Path
try:
    if sys.argv[1] in ("observe","close"):
        import s12
        {"observe":s12.worker, "close":s12.server}[sys.argv[1]]()
    else:
        module = __import__("node_layout_"+sys.argv.pop())
        module.main()
except Exception as exc:
    with open("/root/layout-trial/events","a") as log:
        print(type(exc).__name__,*(Path(x.filename).name+"@"+str(x.lineno) for x in traceback.extract_tb(exc.__traceback__)),file=log)
    sys.exit(1)
