import json, re, subprocess, tempfile, os
from pathlib import Path

block=json.loads(Path("tests/backup_block.json").read_text())
target=Path("/etc/saintvision/node-transition-approval")
inv=target/"first-release-inventories"
assert not target.parent.exists()
os.umask(0o077)
base=Path(tempfile.mkdtemp(dir="/root"))
folder=base/"backup"
def run(check, reject=False):
    body=re.sub(r"='<[^']+>'",lambda m: "='"+next(values)+"'",block)
    result=subprocess.run(["bash","-c",body],capture_output=True,text=True)
    assert not list(base.glob(".sv-backup-check-*"))
    assert not list(target.glob(".sv-backup-check-*")) and not list(Path('/etc').glob(".sv-backup-check-*"))
    if reject:
        assert result.returncode and "BACKUP_RECORD_" not in result.stdout and "중단" in result.stderr
        return
    assert not result.returncode, (result.stderr,result.stdout)
    return re.search("BACKUP_RECORD_"+("PREPARED" if check=="prepare" else "READY")+" ([0-9a-f]{64})",result.stdout)[1]
def trial(check, reject=False):
    global values
    values=iter([str(folder),check])
    return run(check,reject)
def mount(kind, dest, *args):
    subprocess.run(["mount","-t",kind,*args,str(dest)],check=True)
def unmount(dest):
    subprocess.run(["umount",str(dest)],check=True)
key=trial("prepare")
trial(key,True)
target.mkdir(parents=True,mode=0o700)
trial(key,True)
folder.mkdir(mode=0o700)
old=folder
folder=inv
trial("prepare",True)
folder=old
inv.mkdir(mode=0o700)
(inv/"marker").write_bytes(b"unchanged")
config=target/"founding-backup.json"
def configure(slot, path):
    config.write_text(json.dumps(dict(slot=slot,folder=str(path)),sort_keys=True))
trial(key,True)
configure("node3",folder)
trial(key,True)
configure("node4",base/"other")
trial(key,True)
configure("node4",folder)
config.chmod(0o644)
trial(key,True)
config.chmod(0o600)
config.rename(target/"saved")
config.symlink_to(target/"saved")
trial(key,True)
config.unlink()
(target/"saved").rename(config)
assert trial(key)==key
print("configured path, slot, symlink and mode checks: passed",flush=True)
trial("0"*64,True)
assert not list(folder.iterdir())
trial("prepare",True)

mount("tmpfs",inv,"tmpfs","-o","mode=0700")
try:
    trial(key,True)
finally:
    unmount(inv)
assert (inv/"marker").read_bytes()==b"unchanged"
print("prepare, ready, existing folder, changed device, bad pin, preservation: passed",flush=True)
fat=base/"disk"
subprocess.run(["truncate","-s","32M",str(fat)],check=True)
subprocess.run(["mkfs.vfat",str(fat)],check=True)
volume=base/"volume"
volume.mkdir()
mount("vfat",volume,str(fat),"-o","loop,dmask=0077,fmask=0177")
try:
    folder=volume/"backup"
    assert volume.stat().st_mode & 0o777 == 0o700
    try:
        os.open(volume,os.O_TMPFILE|os.O_WRONLY,0o600)
    except OSError as e:
        assert e.errno==95
    else:
        raise AssertionError
    trial("prepare",True)
    assert not list(volume.iterdir())
finally:
    unmount(volume)
print("unsupported FAT rejected and clean: passed")
