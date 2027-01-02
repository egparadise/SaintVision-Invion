"""Return only a single private evidence file. No changes to existing folders."""
import hashlib,os,pwd,re,stat,sys,subprocess,tempfile
from pathlib import Path
def need(x):
    if not x:raise ValueError()
def read(p,pin):
    with os.fdopen(os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as f:
        info=os.fstat(f.fileno())
        need(stat.S_ISREG(info.st_mode) and info.st_nlink==1 and 0<info.st_size<=64*1024**2)
        data=f.read()
        need(hashlib.sha256(data).hexdigest()==pin)
        return data,info
def sync(p):
    fd=os.open(p,os.O_DIRECTORY|os.O_NOFOLLOW)
    try:os.fsync(fd)
    finally:os.close(fd)
def main(mode,top,file,pin,host):
    os.umask(0o077)
    need(re.fullmatch('[0-9a-f]{64}',pin) and re.fullmatch('/[A-Za-z0-9._/-]+',top) and '..' not in Path(top).parts)
    folder=Path(top)/'release'; remote=folder/('pitr-'+pin+'.json')
    local=Path(file)
    need(local.name=='target.json' and local.resolve()==local and local.parent.stat().st_uid==os.getuid() and not local.parent.stat().st_mode&0o077)
    if mode=='take':
        need(os.getuid()==0 and re.fullmatch('/tmp/sv410-[A-Za-z0-9]{8}/target.json',host))
        staged=Path(host);need(staged.resolve()==staged and staged.parent.stat().st_uid!=0 and not staged.parent.stat().st_mode&0o077)
        data,info=read(staged,pin)
        need(info.st_uid==staged.parent.stat().st_uid and not info.st_mode&0o077)
        with local.open('xb') as f:f.write(data);f.flush();os.fsync(f.fileno())
        sync(local.parent);read(local,pin)
    elif mode=='drop':
        need(os.getuid()!=0 and host=='none' and re.fullmatch('/tmp/sv410-[A-Za-z0-9]{8}/target.json',str(local)))
        _,info=read(local,pin);need(info.st_uid==os.getuid() and os.path.samestat(local.lstat(),info))
        local.unlink();sync(local.parent);local.parent.rmdir()
    elif mode=='get':
        need(os.getuid()!=0 and re.fullmatch(r'([0-9]{1,3}\.){3}[0-9]{1,3}',host))
        opts=['-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','-o','ConnectTimeout=10']
        dest='sv-archive@'+host
        need(subprocess.check_output(['ssh','-n',*opts,dest,'check'],timeout=30).decode().strip()=='ARCHIVE_ACCOUNT_OK sv-archive '+top)
        with tempfile.TemporaryDirectory(dir=local.parent) as tmp:
            subprocess.run(['sftp','-q',*opts,'-b','-',dest],input=f'get {remote} result\n'.encode(),cwd=tmp,timeout=120,check=True,capture_output=True)
            data,_=read(Path(tmp)/'result',pin)
            with local.open('xb') as f:f.write(data);f.flush();os.fsync(f.fileno())
        sync(local.parent);read(local,pin)
    else:
        need(mode in ('put','clear') and host=='none' and os.getuid()==0)
        owner=pwd.getpwnam('sv-archive').pw_uid
        need(folder.resolve()==folder and folder.stat().st_uid==owner)
        data,source=read(local,pin);need(source.st_uid==0 and not source.st_mode&0o077)
        if mode=='put':
            with remote.open('xb') as f:
                f.write(data);f.flush();os.fchown(f.fileno(),owner,folder.stat().st_gid)
                os.fchmod(f.fileno(),0o640);os.fsync(f.fileno())
        copied,info=read(remote,pin)
        need(data==copied and info.st_uid==owner and os.path.samestat(remote.lstat(),info))
        if mode=='clear':remote.unlink()
        sync(folder)
    print('TARGET_'+mode.upper()+'_OK',pin)
if __name__=='__main__':
    try:main(*sys.argv[1:])
    except Exception as e:print('STOP_RETURN',type(e).__name__);sys.exit(2)
