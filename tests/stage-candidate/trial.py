"""No production adapters. Exercise each local lane and two unmodified bodies with stand-ins."""
from pathlib import Path
import sys,base64,tempfile,collections,os,subprocess,json
sys.path.insert(0,str(Path(__file__).resolve().parent))
import stage as z,verify
H=verify.H
node='nod_'+'A'*26
data=json.dumps({'node':node,'container':H}).encode()
D=z.registry()
shellruns=0

def native(raw,k):
    global shellruns
    if os.name!='nt' and k=='10a':
        init=r"""
set -eu
id(){ echo 0; }
start(){ set -euo pipefail; exec </dev/null; trap 'echo "종료 코드 $?"' EXIT; }
PY=python3 LAN=/trial ROOT=/trial
save(){ printf '%s' "$TESTDATA" > "$PWD/request.json"; echo "저장: $PWD/request.json"; }
files(){ test -f "$1"; }
"""
        with tempfile.TemporaryDirectory() as cwd:
            p=subprocess.run(['bash','--noprofile','--norc'],cwd=cwd,input=init.encode()+raw,
                             capture_output=True,timeout=10,env=dict(os.environ,TESTDATA=data.decode()))
    elif os.name=='nt' and k=='235c':
        # The test never addresses a real Docker executable.
        cmd=r"""
$ErrorActionPreference='Stop'
if ($PSVersionTable.PSVersion.ToString() -notlike '5.1.*') {throw 'version'}
$env:ProgramFiles=$pwd.Path
function Join-Path { return [IO.Path]::Combine($pwd.Path,'mock.cmd') }
$script=[ScriptBlock]::Create([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String([Console]::ReadLine())))
. $script
if (-not $?) {throw 'failed'}
'RETURNED'
"""
        with tempfile.TemporaryDirectory() as cwd:
            (Path(cwd)/'mock.cmd').write_bytes(b'@echo off\r\n@if NOT "%3"=="ps" exit /b 2\r\n@exit /b 0\r\n')
            p=subprocess.run(['powershell.exe','-NoLogo','-NoProfile','-NonInteractive','-Command',cmd],
                cwd=cwd,input=base64.b64encode(raw)+b'\n',capture_output=True,timeout=15)
            assert p.stdout.endswith(b'RETURNED\r\n'),(p.stdout,p.stderr)
            p.stdout=p.stdout[:-10]
    else:return None
    shellruns+=1
    return p.returncode,p.stdout,p.stderr,True,'utf-8'

class Mock:
    def __init__(self,root):
        self.root=root;self.count=collections.Counter();self.order=[]
    def boundary(self,row):
        self.count['calls']+=1
        self.order.append(row['seq'])
        self.row=row;self.rec=D[row['key']]
        if not self.rec['manual']:
            self.pub,self.human=verify.inputs(row,self.rec)
        return True
    def setup(self,row):return row['setup']
    def recheck(self,row):return True
    def evidence(self,row,name):return True
    def origin(self,row,src):
        p=self.root/'synthetic.json'
        raw=z.encode(dict(registry=z.PIN,seq=row['seq'],pc=row['pc'],source=src,
                          values={k:x['value'] for k,x in self.pub.items() if x['source']==src}))
        p.write_bytes(raw)
        return p,z.digest(raw)
    def ask(self,key):
        self.count['fields']+=1
        return self.human[key]
    def show(self,name,src,value):
        assert name not in self.human
    def permit(self,row):
        self.count['mock_gate']+=1
        return True
    def manual(self,row,raw):
        if raw is None:self.count['original']+=1
        else:self.count['filled']+=1
        return True
    def execute(self,row,raw):
        self.count['contract']+=1
        k=row['key']
        actual=native(raw,k)
        if actual is not None:return actual
        err=b''
        if k=='10a':
            lines=['노드 '+node,'컨테이너 '+H,'BOOT_REQUEST '+base64.b64encode(data).decode(),'BOOT_REQUEST_SHA '+z.digest(data)]
            err='저장: /tmp/demo/request.json\n'.encode()
        elif k=='10b':lines=['만료 2027-01-01T10:00:00Z','BOOT_GRANT e30=','BOOT_GRANT_SHA '+z.digest(b'{}')]
        elif k=='10c':lines=['BOOT_REGISTERED']
        elif k=='235c':lines=['PC5_NODE_OFF']
        elif k in ('236a','236b'):lines=['NODE_BEFORE '+H+' running 2027-01-01T01:01:01Z','INSTALL_WINDOW_OK PC%d 4시간'%row['pc']]
        elif k in ('273a','273b'):lines=['CURRENT_READY node%d %s %s'%(row['pc'],verify.U,H)]
        else:raise ValueError(k)
        if self.rec['shell']=='bash':
            lines.append('종료 코드 0');nl='\n'
        else:nl='\r\n'
        return 0,(nl.join(lines)+nl).encode(),err,True,'utf-8'
    def present(self,row,lines):assert lines
    def proof(self,row):return True

def system_contracts():
    row=next(r for r in z.route() if r['key']=='10c')
    for err in (b'',z.LINKS,z.LINKS+b'?\n',z.LINKS.replace(b'docker',b'other'),z.LINKS.splitlines(True)[0]):
        f=lambda:z.completion(row,{},(0,'BOOT_REGISTERED\n종료 코드 0\n'.encode(),err,True,'utf-8'))
        if err in (b'',z.LINKS):f()
        else:verify.bad(f)
    print('SYSTEMD_STRICT')
    if os.name=='nt':
        row=next(r for r in z.route() if r['key']=='236b')
        for cp,enc in [(949,'cp949'),(65001,'utf-8')]:
            script="[Console]::OutputEncoding=[Text.Encoding]::GetEncoding("+str(cp)+");[Console]::WriteLine('NODE_BEFORE "+H+" running 2027-01-01T00:00:00Z');[Console]::WriteLine('INSTALL_WINDOW_OK PC5 4시간')"
            out=subprocess.check_output(['powershell.exe','-NoProfile','-NonInteractive','-Command',script])
            z.completion(row,{'CONTAINER':H},(0,out,b'',True,enc))
            try:z.completion(row,{'CONTAINER':H},(0,out,b'',True,'utf-8' if cp==949 else 'cp949'))
            except ValueError:pass
            else:raise AssertionError('encoding')
            print('PS_OUTPUT',cp)
    with tempfile.TemporaryDirectory() as tmp:
        h=Mock(Path(tmp))
        h.setup=lambda row:'T0 T1'
        try:z.session('S13',1,Path(tmp),h)
        except RuntimeError:pass
        else:raise AssertionError('T4')
        assert not h.order
        print('WRONG_SETUP_STOP')

def run():
    system_contracts()
    seen=[]
    for phase in ['S13','request','install','close','register']:
        total=collections.Counter()
        with tempfile.TemporaryDirectory() as tmp:
            for pc in range(1,6):
                root=Path(tmp);host=Mock(root)
                z.session(phase,pc,root,host)
                total.update(host.count);seen.extend(host.order)
                assert all(p.stat().st_size==0 for p in (root/(phase+'-pc'+str(pc))).iterdir())
        print('LANES',phase,5,dict(total))
    assert sorted(seen)==list(range(1,len(z.route())+1))
    assert shellruns==(3 if os.name=='nt' else 9)
    print('NATIVE_BODY_WITH_MOCKS',shellruns)
    for phase,pc,seq,signal in [('S13',5,9,'SCREEN_READY'),('S13',5,11,'SCREEN_OFF'),
                                ('request',2,58,'PC2_READY'),('request',2,59,'ISSUE_RETURNED'),
                                ('install',5,71,'FIRST_READY'),('install',1,72,'FIRST_ALIVE'),
                                ('close',3,114,'FIRST_FILES_DONE'),('close',4,99,'ARCHIVED_NODE1'),('close',3,115,'THREE_SERVERS_STOPPED'),('register',5,118,'STORE_LOCAL_OR_UPLOAD_COMPLETE')]:
        with tempfile.TemporaryDirectory() as tmp:
            h=Mock(Path(tmp))
            h.evidence=lambda row,name:name!=signal
            try:z.session(phase,pc,Path(tmp),h)
            except RuntimeError:pass
            else:raise AssertionError(signal)
            assert h.order[-1]==seq and not list(Path(tmp).rglob('%03d.done'%seq))
            print('WAIT_STOP',signal)
    for phase,pc in [('S13',5),('install',1)]:
        with tempfile.TemporaryDirectory() as tmp:
            h=Mock(Path(tmp))
            h.recheck=lambda row:False
            try:z.session(phase,pc,Path(tmp),h)
            except RuntimeError:pass
            else:raise AssertionError('deadline')
            assert h.count['mock_gate']==1 and not list(Path(tmp).rglob('*.started'))
            assert not sum(h.count[i] for i in ('contract','original','filled'))
            print('EXPIRED_ZERO',phase)
    for fault in ('missing','unknown','stderr','early','nonzero','repeat','cancel','card','proof'):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);h=Mock(root)
            if fault=='cancel':h.permit=lambda row:False
            elif fault=='proof':h.proof=lambda row:False
            elif fault=='card':h.origin=lambda row,src:(Path(__file__),'0'*64)
            else:
                def broken(row,raw):
                    x=[0,b'PC5_NODE_OFF\r\n',b'',True,'utf-8']
                    if fault=='early':x[3]=False
                    if fault=='repeat':x[1]*=2
                    if fault=='unknown':x[1]+=b'?\r\n'
                    if fault=='stderr':x[2]=b'?'
                    if fault=='missing':x[1]=b''
                    if fault=='nonzero':x[0]=3
                    return x
                h.execute=broken
            try:z.session('register',5,root,h)
            except RuntimeError as e:assert 'STOP' in str(e)
            else:raise AssertionError(fault)
            n=len(h.order)
            assert n<=3
            try:z.session('register',5,root,h)
            except RuntimeError:pass
            else:raise AssertionError('replay')
            assert len(h.order)==n
            print('REFUSED',fault)
if __name__=='__main__':run()
