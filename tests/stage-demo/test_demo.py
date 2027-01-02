"""Run only synthetic examples in temporary copies; never call a field block."""
import hashlib, os, pathlib, shutil, subprocess, tempfile
P = pathlib.Path(__file__).resolve().parent
win = os.name == 'nt'
ext = 'ps1' if win else 'sh'
runner = 'demo.' + ext
argv = ['powershell.exe','-NoLogo','-NoProfile','-NonInteractive','-File',runner] if win else ['bash','--noprofile','--norc',runner]
folder = '.windows-progress' if win else '.linux-progress'
if win:
    version = subprocess.check_output(['powershell.exe','-NoProfile','-Command','$PSVersionTable.PSVersion.ToString()']).strip()
    assert version.startswith(b'5.1.'),version
    print(version)
else:
    print(os.uname().sysname)
for name in ['ok','card','pin','second','extra','missing','duplicate','error','early','immediate','exit','interrupted']:
    with tempfile.TemporaryDirectory() as temp:
        q = pathlib.Path(temp)
        for src in [runner,'card.txt','one.'+ext,'two.'+ext]:
            shutil.copyfile(P/src, q/src)
        if name in ('card','pin','second'):
            file=q/('card.txt' if name=='card' else ('one.' if name=='pin' else 'two.')+ext)
            file.write_bytes(file.read_bytes()+b'\n')
        # Fault injection only in the disposable harness. Do not change deployed pins.
        if name in ('extra','missing','duplicate','error','early','immediate','exit'):
            source=q/('one.'+ext)
            raw=source.read_bytes()
            faults={'immediate':('exit 0','exit 0'),'early':('exit 0','exit 0'),'extra':('"UNEXPECTED"','echo UNEXPECTED'), 'missing':('$null = 1','true'),
                    'duplicate':('"READY PC3"','echo READY PC3'), 'error':('Write-Warning "UNEXPECTED"','echo UNEXPECTED >&2'),
                    'exit':('throw "UNEXPECTED"','return 7')}
            new=(b'' if name in ('missing','immediate') else raw)+(faults[name][0 if win else 1]+'\n').encode()
            source.write_bytes(new)
            h=lambda b:hashlib.sha256(b).hexdigest().encode()
            (q/runner).write_bytes((q/runner).read_bytes().replace(h(raw),h(new)))
        if name=='interrupted':
            (q/folder).mkdir()
            (q/folder/'one.started').touch()
        def invoke():
            r=subprocess.run(argv,cwd=q,stdin=subprocess.DEVNULL,capture_output=True,timeout=20)
            return r.returncode,r.stdout+r.stderr
        rc,out=invoke()
        if name=='ok':
            assert rc==0 and b'CHECKED PC3' in out and b'DEMO END' in out,(rc,out)
            rc,out=invoke()
            assert rc==0 and b'no replay' in out and b'READY PC3' not in out
        else:
            where=b'card' if name=='card' else b'two' if name=='second' else b'one'
            assert rc!=0 and b'STOP '+where in out and b'UNEXPECTED' not in out and b'DEMO END' not in out,(name,rc,out)
            assert not (q/folder/'two.started').exists()
        assert not any(x.stat().st_size for x in (q/folder).iterdir())
        print('PASS',name)
