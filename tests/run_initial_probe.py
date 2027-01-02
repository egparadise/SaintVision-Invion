from pathlib import Path
import json, os, re, subprocess, sys, tempfile, shutil

node, manager = sys.argv[1:]
linux, desktop = json.loads(Path('tests/record_blocks.json').read_bytes())
base = Path(tempfile.mkdtemp(dir='/var/tmp'))
probe = base/'fieldtrial/node_record_trial.py'
probe.parent.mkdir()
shutil.copy('tests/node_record_trial.py', probe)
root = Path('/srv/saintvision-node')
assert not root.exists()
slot = root/'node1'
real = slot/'config/state/journal'
def docker(*args):
    return subprocess.check_output(['docker', *args], text=True).strip()
assert 'sv-pc5-fixed' not in docker('volume','ls','-q').splitlines()

def exercise(check, pc=False, reject=False):
    block = desktop if pc else linux
    values = ['/usr/bin/python3',str(base),manager,node,check] if pc else ['node1','/usr/bin/python3',str(probe),node,check]
    for value in values:
        block = re.sub(r"='<[^']+>'|= '<[^']+>'", "='"+value+"'", block, count=1)
    file = base/('probe.ps1' if pc else 'probe.sh')
    file.write_text(block)
    result = subprocess.run((['pwsh','-NoProfile','-NonInteractive','-File'] if pc else ['bash'])+[str(file)],text=True,capture_output=True)
    out = result.stdout
    if result.returncode and not reject:
        print(result.stderr[:600], out[:200],flush=True)
    assert not list(Path('/srv').glob('.sv-record-*')) and not list(root.glob('.sv-record-*'))
    assert 'sv-record-trial-' not in docker('volume','ls','-q')
    if reject:
        assert result.returncode and "RECORD_READY" not in out and "RECORD_PREPARED" not in out
        return
    assert result.returncode==0
    if pc: assert "실제 볼륨 장치 번호 미확인" in out
    mark='node5' if pc else 'node1'
    if check=='prepare':
        return re.search('RECORD_PREPARED '+mark+' ([a-f0-9]{64})',out)[1]
    assert 'RECORD_READY '+mark in out

a=exercise('prepare')
b=exercise('prepare',True)
print('both preparation blocks passed',flush=True)
real.mkdir(parents=True,mode=0o700)
os.chown(real,1000,1000)
(slot/'record').mkdir()
(slot/'record/create.json').write_text(json.dumps({'image':node}))
fixed='sv-pc5-fixed'
assert docker('volume','create','--driver','local',fixed)==fixed
volume=Path(json.loads(docker('volume','inspect',fixed))[0]['Mountpoint'])
def meta(p):
    return p.stat().st_mtime_ns, sorted(p.iterdir())
before=meta(real),meta(volume)
exercise(a)
exercise(b,True)
exercise('0'*64,reject=True)
exercise('0'*64,True,True)
assert before==(meta(real),meta(volume))
print('before-start and wrong-proof checks passed; original directories unchanged',flush=True)
subprocess.run(['mount','-t','tmpfs','-o','uid=1000,gid=1000,mode=0700','tmpfs',real],check=True)
try:
    exercise(a,reject=True)
finally:
    subprocess.run(['umount',real],check=True)
print('different device blocked',flush=True)
assert docker('volume','rm',fixed)==fixed
assert docker('volume','create','--driver','local','--opt','type=tmpfs','--opt','device=tmpfs',fixed)==fixed
exercise(b,True,True)
assert docker('volume','rm',fixed)==fixed
print('volume options blocked',flush=True)

# FAT has neither anonymous inodes nor POSIX hard links. Give the node
# its normal owner and mode and require the journal itself to reject it.
fat=base/'fat'
fat.mkdir()
disk=base/'disk'
subprocess.run(['truncate','-s','32M',disk],check=True)
subprocess.run(['mkfs.vfat',disk],check=True)
subprocess.run(['mount','-t','vfat','-o','loop,uid=1000,gid=1000,dmask=0077,fmask=0177',disk,fat],check=True)
try:
    (fat/'journal').mkdir()
    (fat/'key').write_bytes(os.urandom(32))
    fail=subprocess.run(['docker','run','--rm','--pull=never','--user=1000:1000','--network=none','--read-only','--cap-drop=ALL','--security-opt=no-new-privileges','--memory=128m','--cpus=0.5','--pids-limit=64','--mount',f'type=bind,src={fat},dst=/state',node,'--recover','--state','/state/journal','--public-key','/state/key','--tenant','trial','--node','trial','--epoch','trial','--profile','trial','--image','trial','--executable','/probe'],capture_output=True)
    assert fail.returncode!=0 and b'NODE-0013: anonymous journal file unavailable' in fail.stderr,fail.stderr[:200]
    assert not (fat/'journal/identity.json').exists()
    print('FAT: unsupported anonymous file explicitly rejected before publication')
finally:
    subprocess.run(['umount',fat],check=True)

subprocess.run(['mount','-t','vfat','-o','loop,uid=0,gid=0,dmask=0022,fmask=0177',disk,root],check=True)
try:
    exercise('prepare',reject=True)
    print('FAT: field block stopped')
finally:
    subprocess.run(['umount',root],check=True)