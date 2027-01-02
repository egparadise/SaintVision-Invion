from before91 import approved,scope_check,lifetime
from datetime import datetime,timezone,timedelta
from pathlib import Path
import hashlib,tempfile
def reject(fn,*args):
    try:fn(*args)
    except (ValueError,FileNotFoundError):return
    raise AssertionError('accepted')
with tempfile.TemporaryDirectory() as tmp:
    f=Path(tmp)/'grant'
    b=b'{"complete":true}'
    pin=hashlib.sha256(b).hexdigest()
    reject(approved,f,pin,Path.read_bytes)
    f.write_bytes(b[:-1]);reject(approved,f,pin,Path.read_bytes)
    f.write_bytes(b);reject(approved,f,'a'*64,Path.read_bytes)
    assert approved(f,pin,Path.read_bytes)==b
s=dict(systemIdentifier='1',database='sample',tenant='t',epoch='v')
scope_check(s,s)
for k in s:reject(scope_check,dict(s,**{k:'other'}),s)
now=datetime.now(timezone.utc);end=now+timedelta(hours=48)
lifetime(now,now,[end],end,172800,0,1)
reject(lifetime,now,now,[],end,172800,0,1)
reject(lifetime,now,now,[end],end,172800,0,2)
reject(lifetime,now,now,[end],end,172800,1,1)
reject(lifetime,now+timedelta(seconds=1),now,[end],end,172800,0,1)
reject(lifetime,now,now,[end,end+timedelta(seconds=1)],end,172800,0,2)
print('S3_DECISIONS_OK')
