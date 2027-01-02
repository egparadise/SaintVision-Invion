"""No services, no privilege, only synthetic answers in these PTYs."""
import os,pty,sys,re,select,signal,time,shlex,tempfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from lab import setup,reg,z,plan,fixture
assert os.geteuid()!=0
class Console:
    def __init__(self,d):
        self.pid,self.fd=pty.fork()
        if not self.pid:
            os.chdir(d)
            os.execve('/bin/bash',['bash','--norc','--noprofile','--noediting','-i'],dict(PS1='SV# ',PS2='',LANG='C.UTF-8',PATH='/usr/bin:/bin',HISTFILE='/dev/null'))
        self.buf=b''
        self.until('SV# ')
        self.cmd('stty -echo; set +H; set +o history')
    def send(self,b):
        if isinstance(b,str):b=b.encode()
        while b:b=b[os.write(self.fd,b):]
    def until(self,end):
        end=end.encode();limit=time.monotonic()+15
        while end not in self.buf:
            if time.monotonic()>limit:raise RuntimeError((end,self.buf[-512:]))
            if select.select([self.fd],[],[],.2)[0]:self.buf+=os.read(self.fd,16384)
        out,_,self.buf=self.buf.partition(end)
        return out.replace(b'\r',b'')
    def cmd(self,s):
        self.send(s+'\n')
        return self.until('SV# ')
    def close(self):
        os.close(self.fd);os.waitpid(self.pid,0)
def compare(d,raw,init='',answer=''):
    assert raw.endswith(b'\n')
    (d/'body').write_bytes(raw)
    got=[]
    for data in [raw,b'source ./body\n']:
        c=Console(d)
        try:
            if init:c.cmd(init)
            c.send(data)
            if answer:
                c.until('ANSWER?')
                c.send(answer+'\n')
            c.send('echo "END_RESULT=$? shell=$- normal=$NORMAL"; trap -p EXIT\n')
            out=c.until('END_RESULT=').replace(b'SV# ',b'')
            got.append((out,b'rc='+c.until('SV# ')))
        finally:c.close()
    assert got[0]==got[1],got
    return got[0]
init="""id(){ echo 0; }; start(){ set -euo pipefail; exec </dev/null; trap 'echo "종료 코드 $?"' EXIT; }; PY=python3; LAN=/trial; ROOT=/trial; save(){ echo '{"node":"fake","container":"sample"}' > request.json; echo "저장: $PWD/request.json"; }; files(){ test -f "$1"; }; ready(){ :; }; REPO=/repo"""
with tempfile.TemporaryDirectory() as temp:
    d=Path(temp)/'kit';pin=setup(d,1,[15])
    got=compare(d,(d/'15.txt').read_bytes(),init)
    assert b'BOOT_REQUEST_SHA' in got[0] and b'rc=0' in got[1]
    assert b'normal=/srv/sv' in compare(d,z.fill(plan[67],reg['T2'],fixture(plan[67])),init)[1]
    assert b'rc=7' in compare(d,b"( set -e; trap 'echo DONE' EXIT; exit 7 )\n")[1]
    assert b'rc=1' in compare(d,b"( set -e; false; echo SHOULD_NOT_RUN )\n")[1]
    assert b'synthetic' in compare(d,b'( printf "ANSWER?"; read -r x; echo "$x"; bash -c "echo CHILD" )\n',answer='synthetic')[0]
    print('PTY_DIRECT_SOURCE_OK 10a T2 exit errexit trap read child',flush=True)
    count=0
    for k,b in reg.items():
        if b['shell']!='bash' or not b['raw'].startswith('( start || exit'):continue
        r=next(x for x in plan if x['key']==k)
        raw=b['raw'].encode() if r['manual'] else z.fill(r,b,fixture(r))
        out,status=compare(d,raw,'start(){ return 17; }')
        assert b'rc=17' in status,(k,status)
        count+=1
    print('PTY_REFUSE_AT_START',count,flush=True)
    for mode in ['ok','no','fail']:
        state=d/mode;state.mkdir()
        c=Console(d)
        try:
            c.cmd(init)
            if mode=='fail':c.cmd('start(){ return 17; }')
            line=f'source ./start.sh 1 lab "$PWD/card.json" {pin} "$PWD/{mode}"'
            c.send(line+'\n')
            c.until('완료 뒤 Enter');c.send('\n');c.until('다른 입력은 중단');c.send('\n')
            if mode!='fail':
                assert b'BOOT_REQUEST_SHA' in c.until('맞으면 YES')
                c.send('YES\n' if mode=='ok' else 'NO\n')

            result=c.until('SV# ')
            assert ('단계 종료'.encode() if mode=='ok' else b'STOP') in result,result
            assert (state/'lab-pc1/15.done').exists()==(mode=='ok')
            assert b'STOP' in c.cmd(line)
        finally:c.close()
    print('PTY_FOREGROUND_OK confirm refuse nonzero no-retry')
    d=Path(temp)/'exports';pin=setup(d,3,[68])
    c=Console(d)
    try:
        c.cmd('REPO=/repo; ready(){ echo STOP; unset STATE; }')
        c.send(f'source ./start.sh 3 lab "$PWD/card.json" {pin} "$PWD"\n')
        c.until('대조한다.')
        c.until('다른 입력은 중단');c.send('\n')
        assert b'STOP NB-T2 ready' in c.until('SV# ')
        assert not (d/'lab-pc3/68.done').exists()
        print('T2_UNSET_STOP_OK')
    finally:c.close()
# Only enter the guarded subshell with a failing start. Do not execute product operations.
import verify_extended as ve
seen=set();stages=set()
with tempfile.TemporaryDirectory() as temp:
    for r in ve.rows:
        if r['kind']!='code' or r['manual']:continue
        b=ve.reg[r['key']]
        if b['shell']!='bash' or not b['raw'].startswith('( start || exit'):continue
        stages.add(r['stage'])
        if r['key'] in seen:continue
        seen.add(r['key'])
        v={t['name']:ve.fixture(t) for t in z.fields(r,b) if t['name'] not in r['fixed']}
        raw=z.fill(r,b,{**v,**r['fixed']})
        assert raw.startswith(b'( start || exit')
        out,status=compare(Path(temp),raw,'start(){ return 17; }')
        assert b'rc=17' in status,(r['key'],status)
print('GUIDED_PTY_REFUSED',len(seen),sorted(stages))
