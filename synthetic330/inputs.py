"""Validate immutable job and independent observations before exporting H2 inputs."""
from pathlib import Path
import hashlib,json,os,re,stat,sys
base=Path('/opt/saintvision')
def need(v):
    if not v:raise ValueError
def safe(p,folder=False):
    for parent in p.parents:
        s=parent.lstat()
        need(stat.S_ISDIR(s.st_mode) and s.st_uid==0 and not s.st_mode&0o022)
    s=p.lstat()
    need(s.st_uid==0 and not s.st_mode&0o077)
    need(stat.S_ISDIR(s.st_mode) if folder else stat.S_ISREG(s.st_mode) and s.st_nlink==1)
    return p
def digest(path):
    with safe(path).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def read(p):return safe(p).read_bytes()
def check(v):
    need(re.fullmatch('[a-f0-9]{64}',v))
    return v
def kit(n,pin):
    m=base/f'r{n}.sha256'
    root=safe(base/f'cold-backup-r{n}',True)
    need(digest(m)==check(pin))
    lines=read(m).decode().splitlines()
    names=set()
    for line in lines:
        h,name=line.split()
        need(Path(name).name==name and name not in names and digest(root/name)==check(h))
        names.add(name)
    need(len(names)==19 and names=={p.name for p in root.iterdir()})
    return json.loads(read(root/'site.json'))
def main(mode,*args):
    need(os.geteuid()==0)
    w=base/'h2-2684'
    if mode=='initial':
        job,pin,meta,plain,old,proof,frozen=args
        j=Path(job)
        need(j.is_absolute() and '..' not in j.parts and str(j)==job and re.fullmatch('cold-job-[A-Za-z0-9_-]+',j.name))
        safe(j,True)
        need(check(old)==kit(7,pin)['id'])
        need(digest(j/'cipher.sha256')==check(meta))
        c=digest(j/'data.tar.gpg')
        need(read(j/'cipher.sha256')==(c+'  data.tar.gpg\n').encode())
        need(read(j/'plain.sha256')==(check(plain)+'  -\n').encode())
        need(proof=='ISOLATED_OK' and frozen=='YES')
        print(c)
        return
    env=os.environ
    h=digest(w/'plan')
    plan=json.loads(read(w/'plan'))
    need(plan['job']==env['H2_JOB'] and plan['cipher']==env['H2_CIPHER'] and plan['old']==kit(7,env['H2_R7_SHA'])['id'])
    if mode=='plan':
        need(args==(h,))
        print(h)
        return
    need(len(args)==2 and h==env['H2_PLAN'] and mode in ('trial','live','package'))
    role='trial' if mode=='trial' else 'live'
    obj=json.loads(read(w/role))
    cid=check(obj['id'])
    need(obj['started'] and cid==check(args[0])==env['S0_LOGIN_ID'])
    if mode=='package':
        need(cid==env['IDP_ID']==env['H2_LOGIN_VERIFIED'] and kit(8,args[1])['id']==cid)
        print(args[1])
    else:
        need(args[1]=='LOGIN_OK')
        print(cid)
if __name__=='__main__':
    try:main(*sys.argv[1:])
    except Exception:sys.exit('STOP H2_INPUT')
