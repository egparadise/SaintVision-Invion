"""Execute the approved PC5 prompts on the isolated Linux PC5 engine."""
import base64,re,shlex
from pathlib import Path
from s9_s13 import PC5, PY, SLOTS, need, pin, public_line, one, HEX
import time
PS='/opt/microsoft/powershell/7/pwsh'
SIGN='8a4e33962ebdf5bde7bff60dc683cbcfd13e57bff0e2927635fb7fefd7a7d2e6'
def only(raw,key,value):
    need(raw.count(key)==1,'PC5 interface changed')
    return raw.replace(key,value)
def quote(val):
    val=str(val)
    need(val and not re.search(r"[\r\n\x00'<>]",val),'invalid PC5 input')
    return "'"+val+"'"
def render(raw,fields):
    pending=dict(fields)
    def replace(m):return '$'+m[1]+' = '+quote(pending.pop(m[1]))
    raw=re.sub(r"(?m)^\$(\w+) = '<[^'\n]+>'$",replace,raw)
    need(not pending and "'<" not in raw,'unfilled PC5 block')
    raw=only(raw,r"Join-Path $env:ProgramFiles 'Docker\Docker\resources\bin\docker.exe'","'/usr/bin/docker'")
    raw=only(raw,'--host=npipe:////./pipe/dockerDesktopLinuxEngine','--host=unix:///var/run/docker.sock')
    if 'tool' in fields:
        # Keep the reviewed boot_sign.py bytes. Use the same Linux ownership adapter as S11.
        code=base64.b64encode(PC5.encode()).decode()
        raw=only(raw,'& $python -I -B $tool ',f"""& $python -I -B -c 'import base64;exec(base64.b64decode("{code}"))' external $tool """)
    return raw

def run5(x,n,fields,marker,steps=()):
    script=render(x.b[n,1],fields)
    data=base64.b64encode(script.encode('utf-16le')).decode()
    body='cd '+shlex.quote(str(x.repo5))+' || exit 1\numask 077\np=\n'
    body+=''.join('p+='+data[i:i+1800]+'\n' for i in range(0,len(data),1800))
    x.c['db_log']('CHECK_PC5_BOOT_CALL',n,fields.get('step',fields.get('slot')))
    output=x.talk('pc5',body+PS+' -NoProfile -NoLogo -EncodedCommand "$p"',steps,marker)
    need(output.splitlines().count(marker)==1,'PC5 result')
    return output

