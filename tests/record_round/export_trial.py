"""Exercise a synthetic local export. No connections or services."""
import hashlib, os, pwd, re, shlex, stat, subprocess, tempfile
from pathlib import Path
assert __debug__ and os.getuid()==0
t0=Path('tests/founding_blocks/NB-T0.bash').read_text()
body=Path('tests/record_round/export.bash').read_text()
who=pwd.getpwnam('nobody')
def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()
with tempfile.TemporaryDirectory() as folder:
    d=Path(folder)
    d.chmod(0o711)
    kit,source,parent=[d/n for n in ('kit','source','out')]
    for p in kit,source,parent:p.mkdir(0o700)
    os.chown(parent,who.pw_uid,who.pw_gid)
    originals=[kit/'verify.tar',kit/'pc4_restore.py',kit/'pc4_founding_restore.py',source/'manifest.json',source/'snapshot.dump']
    for p in originals:
        p.write_bytes(os.urandom(1200000 if p.suffix=='.dump' else 32))
        p.chmod(0o600)
    approved=[digest(p) for p in originals]
    def invoke(name,mode='163b',fail=False,**kw):
        out=parent/name
        values=dict(ACCOUNT=who.pw_name,PARENT=parent,OUT=out,KIT=kit,SOURCE=source,MODE=mode)
        values.update(zip(('TAR_SHA','LAUNCHER_SHA','FOUNDING_SHA','MANIFEST_SHA','ARCHIVE_SHA'),approved))
        if mode=='178':values['FOUNDING_SHA']='none'
        values.update(kw)
        script=body
        for key,val in values.items():
            script,n=re.subn("^"+key+"='<[^']+>'$",key+"="+shlex.quote(str(val)),script,flags=re.M)
            assert n==1
        result=subprocess.run(['bash','--noprofile','--norc','-i'],input=(t0+'\n'+script).encode(),capture_output=True,timeout=25,env={'PATH':'/usr/sbin:/usr/bin:/bin','HISTFILE':'/dev/null','LC_ALL':'C.UTF-8','PS1':''})
        result.stdout=result.stdout.decode('utf-8')
        assert [digest(p) for p in originals]==approved and all(p.stat().st_uid==0 for p in originals)
        if fail:
            assert result.returncode and 'BACKUP_OUT_READY' not in result.stdout
            return
        files=[p for p in originals if mode=='163b' or p!=originals[2]]
        assert result.returncode==0 and '종료 코드 0' in result.stdout and f'BACKUP_OUT_READY {mode} {len(files)}' in result.stdout
        assert out.stat().st_uid==who.pw_uid and stat.S_IMODE(out.stat().st_mode)==0o700
        assert len(list(out.iterdir()))==len(files)
        for p in files:
            target=out/p.name
            assert digest(target)==digest(p) and stat.S_IMODE(target.stat().st_mode)==0o600 and target.stat().st_uid==who.pw_uid
            for tag in ['ORIGINAL','COPY']:assert result.stdout.splitlines().count(f'{tag} {digest(p)} {p.name}')==1
        print('EXPORT_OK',mode,len(files),flush=True)
    invoke('first')
    invoke('second','178')
    invoke('first',fail=True)
    invoke('bad-parent',fail=True,PARENT=d)
    invoke('bad-account',fail=True,ACCOUNT='root')
    for key in ['TAR_SHA','LAUNCHER_SHA','FOUNDING_SHA','MANIFEST_SHA','ARCHIVE_SHA']:
        invoke(key,fail=True,**{key:'0'*64})
    bad=parent/'ARCHIVE_SHA'
    assert bad.stat().st_uid==0 and len(list(bad.iterdir()))==4
    for p in bad.iterdir():
        assert p.stat().st_uid==0 and subprocess.run(['runuser','-u','nobody','--','test','-r',p]).returncode==1
    print('EXPORT_DENIED existing parent account five_pins final_mismatch_unreadable source_unchanged',flush=True)
