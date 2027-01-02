"""Run once after complete and before the first regular rotation."""
import hashlib,os,re,stat,sys,uuid
from pathlib import Path
def need(v):
    if not v:raise ValueError
def sha(data):
    return hashlib.sha256(data).hexdigest()
def read(p,private=False):
    for parent in p.parents:
        info=parent.lstat()
        need(stat.S_ISDIR(info.st_mode) and not info.st_uid and not info.st_mode&0o022)
    s=p.lstat()
    need(stat.S_ISREG(s.st_mode) and not s.st_uid and s.st_nlink==1 and not s.st_mode&0o022)
    if private:need(stat.S_IMODE(s.st_mode)==0o600)
    return p.read_bytes()
def publish(folder,tenant,pin):
    import fcntl,ctypes
    need(str(uuid.UUID(tenant))==tenant and re.fullmatch('[0-9a-f]{64}',pin))
    for p in (folder,*folder.parents):
        s=p.lstat()
        need(stat.S_ISDIR(s.st_mode) and not s.st_uid and not s.st_mode&0o022)
    need(stat.S_IMODE(folder.lstat().st_mode)==0o700 and not folder.lstat().st_gid)
    lock=os.open(folder,os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        final=folder/tenant
        part=folder/('.'+tenant+'.part')
        data=(pin+'\n').encode('ascii')
        if os.path.lexists(final):
            need(not os.path.lexists(part) and read(final,True)==data)
            os.fsync(lock)
            return 'SAME'
        if os.path.lexists(part):need(read(part,True)==data)
        else:
            with part.open('xb') as f:
                os.fchmod(f.fileno(),0o600)
                f.write(data)
                f.flush()
        need(read(part,True)==data)
        with part.open('rb') as f:
            need(f.read()==data and os.path.samestat(os.fstat(f.fileno()),part.lstat()))
            os.fsync(f.fileno())
        need(ctypes.CDLL(None).renameat2(-100,bytes(part),-100,bytes(final),1)==0)
        os.fsync(lock)
        need(read(final,True)==data)
        return 'PLACED'
    finally:os.close(lock)
def verify(api,conn,raw,approved,trust):
    need(sha(raw)==approved)
    report=api.inspect(conn,raw,'complete',trust)
    need(report['ok'] is True and report['phase']=='complete' and not report['errors'])
    doc=api.parse(raw)
    tenant,epoch,op=(doc[k] for k in ('tenant','epoch','operation'))
    for v in (tenant,epoch,op):need(str(uuid.UUID(v))==v)
    owner=api.plan_operation(conn,doc)
    need(str(uuid.UUID(owner))==owner)
    rows=conn.execute("""SELECT o.batch FROM sv_transition.operations o
        JOIN sv_transition.fleet_foundings f USING(operation,scope)
        WHERE o.scope=%s AND o.operation=%s""",(tenant+'/'+epoch,op)).fetchall()
    need(rows==[(doc['planDigest'],)])
    plan=read(trust/'founding'/owner/'plan.json')
    need(sha(plan)==doc['planDigest'])
    body=api.parse(plan)
    need((body['tenant'],body['epoch'],body['operation'])==(tenant,epoch,owner))
    return tenant,doc['planDigest']
def main(repo,operation,pin):
    need(os.geteuid()==0 and str(uuid.UUID(operation))==operation)
    os.umask(0o077)
    repo=Path(repo)
    sys.path[:0]=[str(repo/p) for p in ('tools','deploy/lan','services/control-plane/src','src')]
    import node_founding_status as api
    trust=api.TRUST
    need(read(Path('/etc/saintvision/sv-approval/slot')).strip()==b'node3')
    approval=trust/'founding'/operation/'founding.json'
    raw=read(approval)
    need(api.parse(raw)['operation']==operation)
    settings=read(Path('/etc/saintvision/founding-server/admin.dsn'),True).decode().strip()
    need(len(settings.splitlines())==1)
    for key in list(os.environ):
        if key.startswith('PG'):del os.environ[key]
    with api.psycopg.connect(settings,connect_timeout=5,options='-c default_transaction_read_only=on') as conn:
        tenant,digest=verify(api,conn,raw,pin,trust)
    need(read(approval)==raw)
    print('FOUNDING_PIN',publish(trust/'issuance/founding-plan',tenant,digest),digest)
if __name__=='__main__':
    try:main(*sys.argv[1:])
    except Exception:sys.exit('STOP FOUNDING_PIN')
