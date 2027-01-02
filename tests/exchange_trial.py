"""Disposable PG16 only. Test each rename boundary with separate client processes."""
import hashlib,os,signal,sys,subprocess,json,time,uuid
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
import psycopg
from psycopg import sql
import begin_rollback as b
assert os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted" and os.geteuid()==0
os.umask(0o077)
saved=Path("/root/exchange-trial")
def call(kind,point):
    r=subprocess.run([sys.executable,"-B",__file__,kind,str(point)],capture_output=True,timeout=50)
    if r.returncode!=-signal.SIGKILL:
        print('child failed',kind,point,flush=True)
        raise AssertionError()
def refuse(fn):
    try:fn()
    except b.tool.Refused:return
    raise AssertionError("unexpected success")
class Interrupted:
    def __init__(self,db,point):
        self.db=db
        self.point=point
        self.i=0
    def hit(self):
        self.i+=1
        if self.i==self.point:os.kill(os.getpid(),signal.SIGKILL)
    def execute(self,q,*a):
        r=self.db.execute(q,*a)
        if isinstance(q,sql.Composed):self.hit()
        return r
    @contextmanager
    def transaction(self):
        with self.db.transaction():
            yield
            self.hit()
        self.hit()
if len(sys.argv)>1:
    with b.temporary_access():
        if sys.argv[1]=='files':os.kill(os.getpid(),signal.SIGKILL)
        with b.connect("postgres") as db:
            b.exchange(Interrupted(db,int(sys.argv[2])),json.loads((saved/'proof').read_bytes()),sys.argv[1]=='undo')
    raise AssertionError("boundary not reached")
saved.mkdir(mode=0o700)
def stale():
    assert b.ACCESS.exists()
    refuse(lambda:b.temporary_access().__enter__())
    assert not b.ACCESS.exists()
def clear(ok):
    p=subprocess.run([sys.executable,"-IB",str(Path(b.__file__)),"--recover-access"],capture_output=True)
    assert (p.returncode==0)==ok and (b"RESTORE_ACCESS_CLEAR" in p.stdout)==ok
call("files",0)
clear(False)
assert not b.ACCESS.exists()
clear(True)
b.ACCESS.mkdir(mode=0o700)
(b.ACCESS/"pass").symlink_to(b.SOURCE)
clear(False)
assert (b.ACCESS/"pass").is_symlink() and b.SOURCE.exists()
(b.ACCESS/"pass").unlink()
clear(False)
clear(True)
print("recovery CLI and unsafe entry refusal passed",flush=True)
with b.temporary_access() as fd:
    clear(False)
    assert len((b.ACCESS/'pass').read_bytes().splitlines())==3
    with b.connect('postgres') as admin:
        assert admin.info.port==5432
        system=admin.execute('SELECT system_identifier::text FROM pg_control_system()').fetchone()[0]
        def oid(name):
            return admin.execute("select oid from pg_database where datname=%s",(name,)).fetchone()[0]
        def names(db=None):
            return dict((db or admin).execute("SELECT datname,oid FROM pg_database WHERE datname NOT IN ('postgres','template0','template1')"))
        def change(old,new):
            admin.execute(sql.SQL("ALTER DATABASE {} RENAME TO {}").format(sql.Identifier(old),sql.Identifier(new)))
        admin.execute("CREATE DATABASE pc3_verify")
        admin.execute("ALTER DATABASE saintvision CONNECTION LIMIT 5")
        orig,stage=oid('saintvision'),oid('pc3_verify')
        args=SimpleNamespace(directory=saved/'backup',manifest_sha256='a'*64,operation=str(uuid.uuid4()),epoch=str(uuid.uuid4()))
        args.directory.mkdir()
        manifest=dict(sourceOid=orig,operational=dict(systemIdentifier=system,connectionLimit=7))
        kept='saintvision_preserved_20200101_000000'
        # An empty database created before the interruption is not proof of origin.
        before=names()
        refuse(lambda:b.discard(admin,manifest,args))
        assert names()==before
        record=b.stage_path(args)
        b.exclusive(record,b'{')
        refuse(lambda:b.discard(admin,manifest,args))
        assert names()==before and record.read_bytes()==b'{'
        record.unlink()
        same=dict(source=orig,manifest=args.manifest_sha256,system=system)
        b.exclusive(record,(json.dumps(dict(same,stage=orig))+'\n').encode())
        refuse(lambda:b.discard(admin,manifest,args))
        assert names()==before and record.exists()
        record.unlink()
        b.exclusive(record,(json.dumps(dict(same,stage=stage))+'\n').encode())
        assert b.discard(admin,manifest,args)["dropped"] and names()=={"saintvision":orig}
        assert not record.exists()
        admin.execute("CREATE DATABASE pc3_verify")
        stage=oid("pc3_verify")
        print("unrecorded, partial, mismatched, and recorded stage gates passed",flush=True)
        proof=b.remember(admin,manifest,args,stage,kept)
        (saved/'proof').write_text(json.dumps(proof))
        before=names()
        assert before=={'saintvision':orig,'pc3_verify':stage}
        refuse(lambda:b.undo(admin,manifest,args))
        for key,val in [('source',stage),('stage',orig),('system','0'),('state',[])]:
            refuse(lambda:b.exchange(admin,dict(proof,**{key:val})))
            assert names()==before
        for n in ('pc3_verify','saintvision'):
            change(n,'held')
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(n)))
            current=names()
            refuse(lambda:b.exchange(admin,proof))
            assert names()==current
            # Only the disposable empty namesake created immediately above.
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(n)))
            change('held',n)
        with b.connect('saintvision'):
            refuse(lambda:b.exchange(admin,proof))
        assert names()==before
        print("identity and session gates passed",flush=True)
assert not b.ACCESS.exists()
def check(expected,allow_undo):
    with b.temporary_access():
        with b.connect('postgres') as admin:
            assert names(admin)==expected
            if not allow_undo:refuse(lambda:b.undo(admin,manifest,args))
            if 'pc3_verify' not in expected:refuse(lambda:b.discard(admin,manifest,args))
            assert names(admin)==expected
for point in range(1,7):
    call('swap',point)
    stale()
    check(before,False)
print("six precommit interruptions preserved both databases",flush=True)
call('swap',7)
stale()
after={'saintvision':stage,kept:orig}
check(after,True)
print("lost commit response identified",flush=True)
for point in range(1,8):
    call('undo',point)
    stale()
    check(after,True)
print("seven reverse interruptions preserved both databases",flush=True)
call('undo',8)
stale()
final={'saintvision':orig,proof['replaced']:stage}
check(final,False)
with b.temporary_access():
    with b.connect('postgres') as admin:
        attrs=dict((o,(a,l)) for o,a,l in admin.execute("SELECT oid,datallowconn,datconnlimit FROM pg_database"))
        assert attrs[orig]==(True,5) and attrs[stage]==(False,0)
print("original restored, repeated cancellation rejected, both OIDs retained",flush=True)
