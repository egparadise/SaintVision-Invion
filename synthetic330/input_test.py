from pathlib import Path
import secrets,os,hashlib,json,sys,subprocess
os.umask(0o077)
root=Path('/opt/saintvision')
root.mkdir()
def h(d):return hashlib.sha256(d).hexdigest()
def write(p,v):
    x=json.dumps(v).encode()
    p.write_bytes(x)
    return h(x)
def make(n,cid):
    kit=root/f'cold-backup-r{n}'
    kit.mkdir()
    write(kit/'site.json',dict(id=cid))
    for i in range(18): write(kit/str(i),i)
    raw=''.join(h(p.read_bytes())+'  '+p.name+'\n' for p in kit.iterdir()).encode()
    (root/f'r{n}.sha256').write_bytes(raw)
    return h(raw)
def run(*args,bad=False):
    x=subprocess.run([sys.executable,'-IB','inputs.py',*args],capture_output=True)
    if x.returncode!=0 and not bad:
        sys.path.insert(0,str(Path.cwd()))
        import inputs
        inputs.main(*args)
    assert (x.returncode!=0)==bad
    return x.stdout.decode().strip()
job=root/'cold-job-test'
job.mkdir()
old,trial,live,plain=[secrets.token_hex(32) for i in range(4)]
pin=make(7,old)
r8=make(8,live)
cipher=write(job/'data.tar.gpg',secrets.token_hex(64))
raw=(cipher+'  data.tar.gpg\n').encode()
(job/'cipher.sha256').write_bytes(raw)
(job/'plain.sha256').write_bytes((plain+'  -\n').encode())
args=['initial',str(job),pin,h(raw),plain,old,'ISOLATED_OK','YES']
assert run(*args)==cipher
for i in range(2,8):
    bad=args.copy()
    bad[i]='0'*64
    run(*bad,bad=True)
w=root/'h2-2684'
w.mkdir()
plan=write(w/'plan',dict(job=str(job),cipher=cipher,old=old))
os.environ.update(H2_JOB=str(job),H2_CIPHER=cipher,H2_R7_SHA=pin)
assert run('plan',plan)==plan
run('plan',old,bad=True)
os.environ.update(H2_PLAN=plan)
for role,cid in [('trial',trial),('live',live)]:
    write(w/role,dict(id=cid,started='test'))
    os.environ.update(S0_LOGIN_ID=cid)
    assert run(role,cid,'LOGIN_OK')==cid
    run(role,cid,'',bad=True)
    run(role,old,'LOGIN_OK',bad=True)
os.environ.update(H2_LOGIN_VERIFIED=live,IDP_ID=live)
assert run('package',live,r8)==r8
run('package',live,pin,bad=True)
print('H2_INPUT_OK')
