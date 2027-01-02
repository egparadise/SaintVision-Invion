"""NB-315 through NB-319. Linux root, no secret output."""
import ctypes, fcntl, getpass, hashlib, json, os, re, resource, stat, subprocess, sys, uuid, warnings
from pathlib import Path

BASE = Path('/etc/saintvision')
STATE = BASE/'founding-server'
P2, P4 = BASE/'pc2-recovery', BASE/'pc4-recovery'
def need(ok):
    if not ok:
        raise ValueError
def folder(p, private=True):
    need(p.is_absolute() and '..' not in p.parts)
    for q in (p,*p.parents):
        s=q.lstat()
        need(stat.S_ISDIR(s.st_mode) and s.st_uid==0 and not s.st_mode & 0o022)
        if q==p and private:
            need(stat.S_IMODE(s.st_mode)==0o700)
def read(p):
    folder(p.parent)
    s=p.lstat()
    need(stat.S_ISREG(s.st_mode) and s.st_uid==0 and stat.S_IMODE(s.st_mode)==0o600
         and s.st_nlink==1 and 0<s.st_size<=16384)
    return p.read_bytes()
def sync(p):
    fd=os.open(p,os.O_DIRECTORY|os.O_NOFOLLOW)
    try: os.fsync(fd)
    finally: os.close(fd)
def absent(p):
    need(not os.path.lexists(p))
def put(p,data):
    folder(p.parent)
    absent(p)
    tmp=p.with_name('.'+p.name+'.part')
    stage(tmp,data)
    need(read(tmp)==data)
    need(ctypes.CDLL(None).renameat2(-100,bytes(tmp),-100,bytes(p),1)==0)
    sync(p.parent)
    need(read(p)==data)
def stage(tmp,data):
    with tmp.open('xb') as f:
        os.fchmod(f.fileno(),0o600)
        f.write(data)
        f.flush()
        os.fsync(f)
def digest(data):
    return hashlib.sha256(data).hexdigest()
def run(*cmd,data=b''):
    return subprocess.run(cmd,input=data,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                          check=True,timeout=30,env={'PATH':'/usr/bin:/bin','LC_ALL':'C'}).stdout
def key():
    return run('/usr/bin/age-keygen')
def pub(k):
    need(len(re.findall(rb'^AGE-SECRET-KEY-',k,re.M))==1)
    line=run('/usr/bin/age-keygen','-y',data=k)
    need(re.fullmatch(rb'age1[a-z0-9]{58}\n',line))
    return line.decode().strip()
def seal(k,to):
    need(re.fullmatch('age1[a-z0-9]{58}',to))
    return run('/usr/bin/age','-r',to,data=k)
def unseal(k,p,pin):
    need(digest(read(p))==pin)
    return run('/usr/bin/age','-d','-i','-',str(p),data=k)
def password():
    warnings.simplefilter('error',getpass.GetPassWarning)
    with open('/dev/tty','rb',buffering=0) as tty: need(tty.isatty())
    w=getpass.getpass('PC2 recovery: ').encode()
    need(len(w)>=24 and w.strip()==w)
    return w
def wrap(w,data,aad,opening=False):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
    prefix=data[:28] if opening else os.urandom(28)
    codec=AESGCM(Scrypt(salt=prefix[:16],length=32,n=2**17,r=8,p=1).derive(w))
    if opening:
        return codec.decrypt(prefix[16:],data[28:],aad)
    return prefix+codec.encrypt(prefix[16:],data,aad)
def recovery(mode,generation,*args):
    need(re.fullmatch('[a-z0-9][a-z0-9-]{2,63}',generation))
    aad=('pc2-for-pc4-v1/'+generation).encode()
    home=P2 if mode in ('lock','accept','audit','send') else P4
    if mode in ('lock','create','temp'):
        absent(home)
        home.mkdir(mode=0o700)
        sync(BASE)
    folder(home)
    a,b,i,t=P2/'wrapper.bin',P2/'identity.age',P4/'identity',P4/'replacement'
    if mode=='lock':
        w=password()
        need(w==password())
        k=key()
        data=wrap(w,k,aad)
        need(wrap(password(),data,aad,True)==k)
        p=pub(k)
        put(a,data)
        print(p,digest(data))
    elif mode in ('create','resume'):
        to,=args
        if mode=='create':
            k=key()
            p=pub(k)
            blob=seal(k,to)
            put(i,k)
        else:
            absent(P4/'identity.age')
            k=read(i)
            p=pub(k)
            blob=seal(k,to)
        put(P4/'identity.age',blob)
        print(p,digest(blob))
    elif mode in ('accept','audit','send'):
        two,four,pa,pb,*more=args
        blob=read(a)
        need(digest(blob)==pa and two!=four)
        src=Path(more[0]) if mode=='accept' else b
        incoming=read(src)
        need(digest(incoming)==pb)
        k=wrap(password(),blob,aad,True)
        need(pub(k)==two)
        old=unseal(k,src,pb)
        need(pub(old)==four)
        if mode=='accept':
            put(b,incoming)
            need(digest(read(b))==pb)
        if mode=='send':
            dest,=more
            need(dest not in (two,four))
            data=seal(old,dest)
            put(P2/('send-'+dest+'.age'),data)
            print(dest,digest(data))
        else:
            print(four)
    elif mode=='temp':
        k=key()
        p=pub(k)
        put(t,k)
        print(p)
    elif mode=='receive':
        four,dest,src,pin=args
        k=read(t)
        need(pub(k)==dest and dest!=four)
        old=unseal(k,Path(src),pin)
        need(pub(old)==four)
        probe=seal(b'only a recovery test',four)
        check=P4/'probe.age'
        if not check.exists(): put(check,probe)
        need(unseal(old,check,digest(read(check)))==b'only a recovery test')
        if not os.path.lexists(i): put(i,old)
        need(read(i)==old and pub(read(i))==four and read(t)==k)
        sync(P4)
        t.unlink()
        sync(P4)
        print(four)
    elif mode=='clean':
        part=P4/'.identity.age.part'
        absent(P4/'identity.age')
        need(pub(read(i))==args[0])
        read(part)
        part.unlink()
        sync(P4)
    elif mode=='public':
        print(pub(read(i)))
    else: raise ValueError

def valid(v):
    need(str(uuid.UUID(v))==v and uuid.UUID(v).int)
    return v
def operator(mode,*args):
    u,r,m=[STATE/name for name in ('operator.id','requester.uuid','requester.binding')]
    folder(STATE)
    if mode=='show':
        pin,=args
        raw=read(m)
        need(digest(raw)==pin)
        user,person,tenant,subject=json.loads(raw)
        need(read(u)==(user+'\n').encode() and read(r)==(valid(person)+'\n').encode())
        print(person)
        return
    import psycopg
    tenant,issuer,owner,dsn_pin,record,pin=args
    raw=Path(record).read_bytes()
    need(digest(raw)==pin)
    base=json.loads(raw)
    need(base["format"]=="saintvision/c19-db-image/v1" and base["database"]=="saintvision"
         and base["revision"]=="0074_device_withdrawal")
    where=str(base['system'])+':'+str(base['databases']['saintvision'][0])
    valid(tenant)
    valid(owner)
    need(re.fullmatch(r'https://[A-Za-z0-9.-]+/realms/[A-Za-z0-9_.-]+',issuer))
    sub='oidc:'+digest(json.dumps([issuer,owner],separators=(',',':')).encode())
    dsn=read(STATE/'admin.dsn')
    need(digest(dsn)==dsn_pin and re.fullmatch(rb'host=127\.0\.0\.1 port=5432 dbname=saintvision user=postgres password=[0-9a-f]{64}\n',dsn))
    for name in list(os.environ):
        if name.startswith('PG'): del os.environ[name]
    with psycopg.connect(dsn.decode().strip(),connect_timeout=5,options='-c default_transaction_read_only=on -c statement_timeout=5000 -c search_path=pg_catalog') as db:
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        need(db.execute("SELECT current_user=session_user AND rolsuper AND current_setting('transaction_read_only')='on' FROM pg_roles WHERE rolname=current_user").fetchone()==(True,))
        need(db.execute("SELECT system_identifier::text||':'||oid::text FROM pg_control_system(),pg_database WHERE datname=current_database()").fetchone()==(where,))
        need(db.execute("SELECT version_num FROM public.alembic_version").fetchall()==[("0074_device_withdrawal",)])
        rows=db.execute("""SELECT u.user_id,u.status,b.enabled,b.subject_id,g.person_id
            FROM public.users u LEFT JOIN inv.business_subjects b USING(tenant_id,user_id)
            LEFT JOIN inv.operator_grants g ON g.tenant_id=u.tenant_id AND g.subject_id=u.external_subject
            WHERE u.tenant_id=%s AND u.external_subject=%s""",(tenant,sub)).fetchall()
        need(len(rows)==1)
        user,status,enabled,sid,old=rows[0]
        need(status=='active' and enabled is True and sid==sub and re.fullmatch('usr_[0-9A-HJKMNP-TV-Z]{26}',user))
        mode='reuse' if old is not None else 'issue'
        person=valid(str(old if old is not None else uuid.uuid4()))
        need(not db.execute('SELECT 1 FROM inv.operator_grants WHERE tenant_id=%s AND person_id=%s AND subject_id<>%s',(tenant,person,sub)).fetchone())
    raw=json.dumps([user,person,tenant,sub],separators=(',',':')).encode()
    for p in (u,r,m): absent(p)
    put(m,raw)
    put(u,(user+'\n').encode())
    put(r,(person+'\n').encode())
    print('REQUESTER_BOUND',mode,digest(raw))
def main():
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    need(os.geteuid()==0)
    folder(BASE,False)
    lock=os.open(BASE,os.O_DIRECTORY)
    try:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        mode,*rest=sys.argv[1:]
        if mode in ('show','bind'): operator(mode,*rest)
        else: recovery(mode,*rest)
    finally: os.close(lock)
if __name__=='__main__':
    try: main()
    except BaseException:
        print('STOP IDENTITY',file=sys.stderr)
        sys.exit(2)
