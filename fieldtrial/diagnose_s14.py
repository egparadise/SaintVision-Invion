"""Disposable CI only. Report fault locations without command arguments or frame contents."""
import re
import sys
import traceback
import subprocess
from pathlib import Path
import s14

try:
    s14.NORMAL = Path("/root/relay/normal")
    s14.main()
except Exception as exc:
    print("refused",type(exc).__name__,file=sys.stderr)
    for f in traceback.extract_tb(exc.__traceback__):
        print(f'File "/{Path(f.filename).name}", line {f.lineno}',file=sys.stderr)
    if isinstance(exc,subprocess.CalledProcessError):
        for name,line in re.findall(rb'File ".*?/([a-z_]+.py)", line ([0-9]+)',exc.stderr):
            print(f'File "/{name.decode()}", line {int(line)}',file=sys.stderr)
    sys.exit(1)
