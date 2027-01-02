import sys,time,tempfile,os,subprocess
from pathlib import Path
base=Path(__file__).resolve().parent
sys.path.insert(0,str(base))
import human as h
with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp)
    (root/'state').mkdir()
    raw="( BATCH='<hash>'; echo PASS; exit 0 )\n"
    reg={'140':dict(sha=h.digest(raw.encode()),raw=raw,shell='bash',count=1,slots=[dict(name='BATCH',start=8,end=16,pattern=h.HEX,limit=64)])}
    rows=[dict(seq=i,stage='S14',pc=3,phase='demo',setup='T0',key='140',kind='code',target=0,manual='',action='test',mode='',expected='PASS',stop='stop',word='',wait='',fields=['BATCH'],fixed={},why={'BATCH':'copy'},reuse='BATCH',id='140') for i in (1,2)]
    def save(name,obj):
        data=h.encode(obj);(root/name).write_bytes(data);return h.digest(data)
    plan=save('plan.json',rows)
    pin=save('blocks.json',reg)
    src=(base/'human.py').read_text(encoding='utf8').replace(h.PLAN,plan).replace(h.REG,pin)
    (root/'human.py').write_bytes(src.encode())
    (root/'start.sh').write_bytes((base/'start.sh').read_bytes())
    sc=dict(operation='12345678-1234-4000-8000-123456789abc',expires=int(time.time())+120)
    card=save('card.json',dict(pc=3,phase='demo',plan=plan,scope={'1':sc,'2':sc},rows={'1':{},'2':{}}))
    h.ask=lambda _: 'a'*64
    v=h.prepare(rows[0],reg['140'],{},sc)
    h.ask=lambda _:sys.exit('unexpected re-prompt')
    assert h.prepare(rows[1],reg['140'],{},sc,h.packet)==v
    print('REUSE_OK')
    if os.name=='nt':
        subprocess.run(['powershell.exe','-NoProfile','-Command',"$ErrorActionPreference='Stop'\n[void][scriptblock]::Create((Get-Content -Raw -Encoding UTF8 start.ps1))\n$one,$two='abc|def'.Split('|',2)\nif($one -ne 'abc' -or $two -ne 'def'){throw 'packet'}\n$PSVersionTable.PSVersion.ToString()"],cwd=base,check=True)
    else:
        import pty,select
        pid,fd=pty.fork()
        if not pid:
            os.chdir(root)
            os.execve('/bin/bash',['bash','--norc','--noediting','-i'],dict(PATH='/usr/bin:/bin',PS1='SV# ',HISTFILE='/dev/null',LANG='C.UTF-8'))
        pending=b''
        def until(s):
            global pending
            while s.encode() not in pending:
                assert select.select([fd],[],[],10)[0],pending[-500:]
                pending+=os.read(fd,8192)
            old,_,pending=pending.partition(s.encode())
            return old
        def send(s):os.write(fd,(s+'\n').encode())
        try:
            until('SV# ')
            send('stty -echo')
            until('SV# ')
            for code in (0,7):
                text="( trap 'echo finish' EXIT; exit %d )"%code
                (root/'body').write_text(text+'\n')
                results=[]
                for c in (text,'source ./body','( source ./body )'):
                    send(c+'; echo $?')
                    results.append(until('SV# '))
                assert len(set(results))==1 and str(code).encode() in results[0],results
            print('SUBSHELL_EXIT_OK')
            send('source ./start.sh 3 demo card.json '+card+' "$PWD/state"')
            until('copy');send('a'*64)
            for i in (1,2):
                if i==2:until('재사용')
                until('준비한 창');send('')
                until('PASS');until('YES');send('YES')
            until('단계 종료')
            assert len(list(root.rglob('*.done')))==2
            print('PTY_SAME_WINDOW_OK')
        finally:
            os.close(fd);os.waitpid(pid,0)
def branches(h):
    first=dict(phase='pc5',mode='look')
    back=dict(phase='pc5',mode='back')
    pin='a'*64
    line='PC5_OTHERS '+'1'*64+' '+'2'*64
    def refuse(fn):
        try:fn()
        except (KeyError,ValueError):return
        raise AssertionError('accepted')
    empty=h.observed(first,'PC5_OTHERS_NONE',pin)
    memo=h.observed(first,line,pin)
    assert h.branch(first,empty,pin,{})==h.branch(back,empty,pin,{})=='skip'
    assert h.branch(first,memo,pin,{})==h.branch(back,memo,pin,{'LINE':line})=='run'
    refuse(lambda:h.branch(back,memo,pin,{}))
    refuse(lambda:h.branch(back,memo,pin,{'LINE':line[:-1]+'3'}))
    refuse(lambda:h.branch(back,'',pin,{'LINE':line}))
    refuse(lambda:h.branch(back,memo,'b'*64,{'LINE':line}))
    refuse(lambda:h.observed(first,'none',pin))
    refuse(lambda:h.observed(first,'PC5_OTHERS '+'1'*64+' '+'1'*64,pin))
    for bad in ['none','postgres','pg_me','inv_system','a a','a  b','A']:
        refuse(lambda:h.narrow('256.1.open.pc3','LEDGER',bad))
    assert h.narrow('256.1.open.pc3','LEDGER','owner_a owner_b')
    print('OTHERS_OK none same missing changed token card duplicate LEDGER_OK')
branches(h)
if os.name=='nt':
    with tempfile.TemporaryDirectory() as tmp:
        folder=Path(tmp)
        lines=(base/'start.ps1').read_text('utf8').splitlines(True)
        assert 'IsInputRedirected' in lines[1]
        (folder/'start.ps1').write_bytes((''.join(lines[:1]+lines[2:])).encode())
        (folder/'human.py').write_bytes(b"""import sys,base64,os
op,pc,phase,card,pin,state,n,rc=sys.argv[1:]
if op=='open':print('1 2 3 4')
elif op=='finish':
    assert rc=='0'
    if n=='1':print(phase)
elif op=='prepare':
    if n in ('2','3'):
        assert os.getenv('SV_OTHERS')==phase
        if phase=='empty':
            print('-|SKIP')
            sys.exit(0)
    print('-|'+base64.b64encode(("if($env:SV_OTHERS){throw 'leak'}; 'BODY"+n+"'").encode()).decode())
""")
        for role,expected in [('empty',['BODY1','BODY4']),('list',['BODY1','BODY2','BODY3','BODY4'])]:
            got=subprocess.check_output(['powershell.exe','-NoProfile','-File',str(folder/'start.ps1'),sys.executable,role,'card','pin','state'],cwd=folder)
            assert got.decode('ascii').splitlines()==expected+['STAGE END'],got
        print('PS51_WRAPPER_OK mock empty list no-env')
