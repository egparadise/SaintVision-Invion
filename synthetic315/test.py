import os,sys,uuid,secrets,subprocess,pexpect,hashlib,json,shutil
from pathlib import Path
os.umask(0o077)
tool=Path(__file__).with_name('identity315.py')
sys.path.insert(0,str(tool.parent))
import identity315 as t
assert os.environ.get('GITHUB_ACTIONS')=='true' and not t.BASE.exists()
t.BASE.mkdir()
w=secrets.token_hex(24)
def test(*args,bad=False,answers=()):
    proc=pexpect.spawn('/usr/bin/python3',['-IB',str(tool),*map(str,args)],encoding='utf8',echo=False,timeout=25)
    for ans in answers:
        proc.expect_exact('PC2 recovery: ')
        proc.sendline(ans)
    proc.expect(pexpect.EOF)
    out=proc.before.strip()
    proc.close()
    assert w not in out and 'SECRET' not in out
    assert (proc.exitstatus,out if bad else '')==((2,'STOP IDENTITY') if bad else (0,''))
    return out
g='trial-1'
for wrong in [('',),(' '*25,),(w,'wrong')]:
    test('lock',g,answers=wrong,bad=True)
    test('lock',g,bad=True)
    t.P2.rmdir()
two,pa=test('lock',g,answers=[w]*3).split()
test('lock',g,bad=True)
four,pb=test('create',g,two).split()
test('create',g,two,bad=True)
src=t.P4/'identity.age'
part=t.P4/'.identity.age.part'
src.rename(part)
test('resume',g,two,bad=True)
test('clean',g,four)
assert test('resume',g,two).split()[0]==four
pb=t.digest(src.read_bytes())
args=[two,four,pa,pb]
test('accept',g,*args,src,answers=['X'*30],bad=True)
test('accept','other',*args,src,answers=[w],bad=True)
test('accept',g,four,two,pa,pb,src,answers=[w],bad=True)
raw=src.read_bytes()
src.write_bytes(raw[:-1]+bytes([raw[-1]^1]))
test('accept',g,*args,src,bad=True)
test('accept',g,two,four,pa,t.digest(src.read_bytes()),src,answers=[w],bad=True)
src.write_bytes(raw)
assert test('accept',g,*args,src,answers=[w])==four
assert test('audit',g,*args,answers=[w])==four
t.P4.rename(t.BASE/'gone')
dest=test('temp',g)
got,pin=test('send',g,*args,dest,answers=[w]).split()
assert got==dest
recv=['receive',g,four,dest,t.P2/('send-'+dest+'.age'),pin]
temp=t.P4/'replacement'
t.put(t.P4/'identity',t.key())
test(*recv,bad=True)
assert temp.exists()
(t.P4/'identity').unlink()
t.put(t.P4/'identity',t.read(t.BASE/'gone'/'identity'))
assert test(*recv)==four and not temp.exists()
test(*recv,bad=True)
assert test('public',g)==four
print('AGE_OK',flush=True)
def sql(statement):
    subprocess.run(['sudo','-u','postgres','psql','-Xq','-v','ON_ERROR_STOP=1','-d','postgres'],input=statement.encode(),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True)
tenant,owner,old=map(str,[uuid.uuid4() for _ in range(3)])
issuer='https://example.test/realms/test'
subject='oidc:'+t.digest(json.dumps([issuer,owner],separators=(',',':')).encode())
word=secrets.token_hex(32)
sql(f"""ALTER ROLE postgres PASSWORD '{word}';
CREATE DATABASE saintvision;""")
def db(statement): sql('\\connect saintvision\n'+statement)
user='usr_'+'A'*26
db(f"""CREATE SCHEMA inv;
CREATE TABLE public.alembic_version(version_num text);
INSERT INTO public.alembic_version VALUES ('0074_device_withdrawal');
CREATE TABLE public.users(tenant_id uuid,user_id text,external_subject text,status text);
CREATE TABLE inv.business_subjects(tenant_id uuid,user_id text,subject_id text,enabled boolean);
CREATE TABLE inv.operator_grants(tenant_id uuid,subject_id text,person_id uuid);
INSERT INTO public.users VALUES('{tenant}','{user}','{subject}','active');
INSERT INTO inv.business_subjects VALUES('{tenant}','{user}','{subject}',true);
INSERT INTO inv.operator_grants VALUES('{tenant}','{subject}','{old}');""")
for n in range(2):
    t.STATE.mkdir()
    data=f'host=127.0.0.1 port=5432 dbname=saintvision user=postgres password={word}\n'.encode()
    t.put(t.STATE/'admin.dsn',data)
    system,oid=subprocess.check_output(['sudo','-u','postgres','psql','-XAt','-d','saintvision','-c',"SELECT system_identifier,oid FROM pg_control_system(),pg_database WHERE datname=current_database()"]).decode().strip().split('|')
    path=t.BASE/'record'
    def record(idx):
        path.write_text(json.dumps(dict(format="saintvision/c19-db-image/v1",database="saintvision",revision="0074_device_withdrawal",system=system,databases={"saintvision":[idx]})))
        return ['bind',tenant,issuer,owner,t.digest(data),path,t.digest(path.read_bytes())]
    test(*record(0),bad=True)
    args=record(oid)
    db("UPDATE public.alembic_version SET version_num='other';")
    test(*args,bad=True)
    db("UPDATE public.alembic_version SET version_num='0074_device_withdrawal';")
    m=t.STATE/'requester.binding'
    t.put(m,b'partial')
    test(*args,bad=True)
    assert t.read(m)==b'partial'
    m.unlink()
    test('bind',tenant,issuer,uuid.uuid4(),*args[4:],bad=True)
    db('UPDATE inv.business_subjects SET enabled=false;')
    test(*args,bad=True)
    db('UPDATE inv.business_subjects SET enabled=true;')
    _,kind,pin=test(*args).split()
    test(*args,bad=True)
    val=test('show',pin)
    assert (val==old and kind=='reuse') if not n else (val!=old and kind=='issue' and uuid.UUID(val).version==4)
    test('show','0'*64,bad=True)
    (t.STATE/'operator.id').chmod(0o644)
    test('show',pin,bad=True)
    t.STATE.rename(t.BASE/('done'+str(n)))
    db('DELETE FROM inv.operator_grants;')
print('REQUESTER_OK')
