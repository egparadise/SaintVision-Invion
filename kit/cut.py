import os,sys,subprocess
from pathlib import Path
from job_channels import hosted
import field
hosted()
if sys.argv[1]=='child':
    op=sys.argv[2]
    folder=field.W if op=='trial' else field.BASE
    target=folder/('frozen' if op=='trial' else 'r8.sha256')
    flush=field.flushdir
    def interrupt(p):
        if p==folder and target.exists():os._exit(86)
        flush(p)
    field.flushdir=interrupt
    field.main(op)
    sys.exit(2)
assert sys.argv[1] in ('trial','package')
p=subprocess.run([sys.executable,'-B',__file__,'child',sys.argv[1]],capture_output=True)
if p.returncode!=86:
    import re
    print('CUT_REFUSED',p.returncode,re.findall(r'field.py.*, line (\d+)',p.stderr.decode())[-5:])
    sys.exit(2)
print('CUT_OK')
