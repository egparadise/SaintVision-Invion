"""Run the unchanged PC3 shell in a Linux PTY, with an isolated synthetic installation."""
import os,sys,re,tempfile,json,hashlib,select,time,errno,fcntl
from pathlib import Path

block=Path(__file__).resolve().with_name('NB-320.bash')
with tempfile.TemporaryDirectory() as tmp:
    top=Path(tmp)
    tools=top/'tools'
    tools.mkdir()
    (top/'layout-state').write_text(tmp)
    (top/'renewal-package').write_text(tmp)
    (top/'leaf-rotation.lock.mutex').touch()
    (tools/'node_transition_approval.py').write_text(r'''
from pathlib import Path
import hashlib,re
TRUST=Path(__file__).parent.parent
NODE=re.compile(r'nod_[0-9A-HJKMNP-TV-Z]{26}\Z')
def unique(p):return dict(p)
def digest(b):return hashlib.sha256(b).hexdigest()
def secure(p):return TRUST/'scope.json' if p==Path('/etc/saintvision/sv-approval/scope.json') else p
def require(ok,msg):
    if not ok:raise ValueError(msg)
''')
    (tools/'node_renewal_survivors.py').write_text('''
def history(conn,state):
    return {state["gone"]:({"removedNodeId":state["gone"]},"approved",None if state["open"] else {"proof":1})}
def validate_inventory(conn,pilot,path,state,records):return state["live"]
''')
    (tools/'lan_pilot.py').write_text('''
import json
def _canonical_json(a):return json.dumps(a).encode()
def load(p):
    global state
    state=json.loads((p/'db.json').read_text())
    return state
def configured_nodes(s):return [{"nodeId":v,"credentialRevoked":v==s["gone"]} for v in [*s["live"],s["gone"]]]
class psycopg:
    class connect:
        def __init__(self,*a,**kw):self.done=False
        def __enter__(self):return self
        def __exit__(self,*a):assert self.done
        def execute(self,q,params):return self
        def fetchall(self):return [(v,) for v in state["live"]]
        def rollback(self):self.done=True
''')
    (tools/'build_normal_renewal_pilot.py').write_text('RESULT='+repr(hashlib.sha256((tools/'lan_pilot.py').read_bytes()).hexdigest()))
    nodes={'node'+str(i):'nod_'+str(i)*26 for i in range(1,6)}
    (top/'scope.json').write_text(json.dumps(dict(nodes=nodes,tenant='tenant',epoch='epoch')))
    for slot,case in [(s,'ok') for s in nodes]+[('node2','open'),('node3','changed'),('node4','busy'),('node5','wrong')]:
        node=nodes[slot]
        db=dict(tenantId='tenant',epoch='epoch',gone=node,adminDSN='dummy',live=sorted(set(nodes.values())-{node}),open=case=='open')
        (top/'db.json').write_text(json.dumps(db))
        with (top/'leaf-rotation.lock.mutex').open('rb') as guard:
            if case=='busy': fcntl.flock(guard,fcntl.LOCK_EX)
            pid,fd=os.forkpty()
            if pid==0:
                os.environ.update(REPO=tmp,PYTHON_BIN=sys.executable)
                os.execl('/bin/bash','bash','-c',"""start() { set -euo pipefail; exec </dev/null; trap 'echo "종료 코드 $?"' EXIT; }
id() { echo 0; }
source "$1" """,'clock',str(block))
            out=b''
            typed=sent=False
            while True:
                if not select.select([fd],[],[],8)[0]:
                    os.kill(pid,9)
                    raise RuntimeError(out)
                try:part=os.read(fd,8192)
                except OSError as e:
                    if e.errno==errno.EIO:break
                    raise
                if not part:break
                out+=part
                if not typed and '노드 ID를 입력하세요'.encode() in out:
                    os.write(fd,(node+'\n').encode())
                    typed=True
                ticket=re.search(rb'CLOCK_ROSTER (node[1-5]) (nod_\w+) ([0-9a-f]{32}) ([0-9a-f]{32})',out)
                if ticket and not sent:
                    text=' '.join([slot,node,ticket[3].decode(),*nodes.values()])
                    assert ticket[4].decode()==hashlib.sha256(text.encode()).hexdigest()[:32]
                    reply=hashlib.sha256(('checked '+text).encode()).hexdigest()[:32]
                    if case=='changed':(top/'db.json').write_text(json.dumps(dict(db,open=True)))
                    if case=='wrong':reply='bad'
                    os.write(fd,('CLOCK_RETURN '+reply+'\n').encode())
                    sent=True
            os.close(fd)
            _,status=os.waitpid(pid,0)
            assert (status==0)==(case=='ok')==(('CLOCK_OK 4 '+slot+' '+node).encode() in out),out
            if case in ('open','busy'):assert b'CLOCK_ROSTER' not in out,out
            assert not list(top.rglob('__pycache__'))
            print('PTY_PASS',slot,case)
