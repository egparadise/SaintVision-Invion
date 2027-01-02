from pathlib import Path
import os,sys,uuid,json,types
sys.path.insert(0,str(Path(__file__).parent))
import pin364 as p
def stop(fn):
    try:fn()
    except ValueError:return
    raise AssertionError
os.umask(0o077)
trust=Path('/root/fixture364')
folder=trust/'issuance'/'founding-plan'
folder.mkdir(parents=True)
tenant,epoch,op,other=map(str,[uuid.uuid4() for _ in range(4)])
plan=json.dumps(dict(operation=op,tenant=tenant,epoch=epoch)).encode()
pin=p.sha(plan)
data=json.dumps(dict(operation=op,tenant=tenant,epoch=epoch,planDigest=pin)).encode()
directory=trust/'founding'/op
directory.mkdir(parents=True)
(directory/'plan.json').write_bytes(plan)
api=types.SimpleNamespace(parse=json.loads,inspect=lambda *args:dict(ok=True,phase='complete',errors=[]),plan_operation=lambda c,d:op)
class DB:
    def execute(self,sql,params):
        assert 'SELECT o.batch' in sql and params==(tenant+'/'+epoch,op)
        return self
    def fetchall(self):return [(self.batch,)]
db=DB()
def verify():return p.verify(api,db,data,p.sha(data),trust)
db.batch='0'*64
stop(verify)
db.batch=pin
assert verify()==(tenant,pin)
api.inspect=lambda *args:dict(ok=True,phase='switched',errors=[])
stop(verify)
assert p.publish(folder,tenant,pin)=='PLACED'
assert p.publish(folder,tenant,pin)=='SAME'
stop(lambda:p.publish(folder,tenant,'0'*64))
assert (folder/tenant).read_bytes()==(pin+'\n').encode()
os.link(folder/tenant,folder/other)
stop(lambda:p.publish(folder,tenant,pin))
new=str(uuid.uuid4())
part=folder/('.'+new+'.part')
part.write_bytes(b'short')
stop(lambda:p.publish(folder,new,pin))
assert part.read_bytes()==b'short' and not (folder/new).exists()
part.write_bytes((pin+'\n').encode())
from unittest.mock import patch
with patch('os.fsync',side_effect=OSError):
    try:p.publish(folder,new,pin)
    except OSError:pass
    else:raise AssertionError
assert part.read_bytes()==(pin+'\n').encode() and not (folder/new).exists()
assert p.publish(folder,new,pin)=='PLACED'
assert not part.exists() and (folder/new).read_bytes()==(pin+'\n').encode()
print('PIN_IO_OK')
