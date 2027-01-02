import json,sys,os,subprocess as sp,hashlib,shutil
from pathlib import Path
import pc1_delivery as x
sha=lambda b:hashlib.sha256(b).hexdigest()
def put(p,b):
    p.parent.mkdir(parents=True,exist_ok=True)
    p.write_bytes(b)
    return sha(b)
def group(d,ns):
    return put(d/'SHA256SUMS',b''.join((put(d/n,n.encode())+'  '+n+'\n').encode() for n in ns))
def deny(f):
    try: f()
    except (SystemExit,ValueError,OSError): return
    raise RuntimeError('not rejected')
top=Path.cwd()
kit,wheel,tar,images,access=paths=[top/n for n in ['kit','wheels','bundle.tar','images','access']]
pins=x.PINS.copy()
rows=[]
for i in range(12):
    n='cards/t%d.py'%i
    rows.append('1234 F 0600 '+put(kit/n,b'test')+' '+n+' /root/tool')
rows.append('1234 S 0600 '+group(kit/'ac12',['a%d'%i for i in range(7)])+' ac12/SHA256SUMS /root/list')
rows.append('3 F 0600 '+put(kit/'omit',b'not for this machine')+' omit /root/omit')
pins['kit']=put(kit/'sv-tools.list','\n'.join(rows).encode())
pins['access']=group(access,['file%d'%i for i in range(18)])
pins['wheels']=group(wheel,['sample.whl'])
pins['renewal']=put(tar,b'fixture')
pins['image']=put(images/'node-image.tar',b'X'*2200000)
pins['approval']=put(images/'approval.json',json.dumps(dict(revision=pins['revision'],tree='test',node=dict(revision=pins['revision'],tag='test',platform='linux/amd64',imageId='test',manifest='test',archive=pins['image']))).encode())
guide=top/'pc1.txt'
pins['guide']=put(guide,b'example')
paths.append(guide)
work=top/'work'
work.mkdir()
rows=x.prepare(paths,pins,work)
assert len(rows)==46 and not (work/'kit/omit').exists()
for k in ('kit','access','wheels','renewal','image','approval','guide'):
    deny(lambda:x.prepare(paths,dict(pins,**{k:'0'*64}),top/('bad-'+k)))
put(images/'unexpected',b'bad')
deny(lambda:x.prepare(paths,pins,top/'BAD'))
(images/'unexpected').unlink()
print("PREPARE_OK",len(rows),"DENIED",8,flush=True)
import base64
keys=top/'pub'
fps={}
for i,name in enumerate(['agent-old.pub','agent-read.pub','relay.pub']):
    blob=b'\0\0\0\x0bssh-ed25519\0\0\0\x20'+bytes([i])*32
    put(keys/name,b'ssh-ed25519 '+base64.b64encode(blob)+b' ignore comment\n')
    fps[name]='SHA256:'+base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip('=')
der=bytes.fromhex('302a300506032b6570032100')+b'X'*32
put(keys/'bootstrap.pub',b'-----BEGIN PUBLIC KEY-----\n'+base64.b64encode(der)+b'\n-----END PUBLIC KEY-----\n')
put(keys/'bootstrap.spki-sha256',sha(der).encode())
pubwork=top/'checked'
pubwork.mkdir()
def getkeys(old):
    return x.public_keys(keys,'no',old,sha(der),pubwork,lambda s:fps[s.split()[0]])
deny(lambda:getkeys('bad'))
assert len(getkeys(fps['agent-old.pub']))==5 and b'comment' not in (pubwork/'agent-old.pub').read_bytes()
put(keys/'private.key',b'not a key')
deny(lambda:getkeys(fps['agent-old.pub']))
print('KEYS_OK DENIED 2')
if os.name=='nt':sys.exit()
assert os.getuid()!=0 and os.environ.get('TRIAL')=='container'
sp.run(['ssh-keygen','-q','-t','ed25519','-N','','-f','testkey'],check=True)
pub=Path("testkey.pub").read_bytes().split()[1]
result=sp.check_output(['bash','/tmp/key.sh'],input=pub+b'\n')
assert b'KEY_FILE=' in result
d=Path.home()/'.ssh'
d.mkdir(mode=0o700)
put(d/'authorized_keys',b'from="127.0.0.1",no-agent-forwarding,no-port-forwarding,no-X11-forwarding '+Path("testkey.pub").read_bytes())
put(top/'host',b'127.0.0.1 '+Path('/etc/ssh/ssh_host_ed25519_key.pub').read_bytes())
import shlex
cmd=['ssh','-T','-F','none','-i','testkey','-oBatchMode=yes','-oStrictHostKeyChecking=yes','-oUserKnownHostsFile=host','-oIdentitiesOnly=yes','127.0.0.1','/usr/bin/python3 -ISB -c '+shlex.quote(x.RECEIVER)]
raw=(json.dumps(rows,separators=(',',':'))+'\n').encode()
pin=sha(raw)
dest=Path.home()/('sv-in-'+pin)
def run():x.send(cmd,work,rows,100,lambda prompt:'SEND')
def check(pin=pin):sp.run(['bash','/tmp/verify.sh'],input=(pin+'\n').encode(),check=True)
p=sp.Popen(cmd,stdin=sp.PIPE,stdout=sp.PIPE)
p.stdin.write(raw)
p.stdin.flush()
assert json.loads(p.stdout.readline())[1]>2200000
partial=b''.join((work/n).read_bytes() for n,_,_ in rows)[:1100000]
p.stdin.write(b'SEND\n'+partial)
p.stdin.close()
assert p.wait()!=0 and not (dest/'LIST').exists()
q=dest/'images/node-image.tar'
assert q.stat().st_size==len(partial)-rows[0][1]-rows[1][1] and rows[1][0]=='images/approval.json'
print('PARTIAL_BYTES',q.stat().st_size,flush=True)
with q.open('r+b') as f:f.write(b'Y')
deny(run)
with q.open('r+b') as f:f.write(b'X')
for token in ('            need(ctypes.CDLL','            os.fsync(lock)'):
    assert token in x.RECEIVER
    temp=cmd[:-1]+['/usr/bin/python3 -ISB -c '+shlex.quote(x.RECEIVER.replace(token,"            os._exit(73)\n"+token,1))]
    deny(lambda:x.send(temp,work,rows,100,lambda prompt:'SEND'))
    assert not (dest/'LIST').exists() if 'ctypes' in token else (dest/'LIST').stat().st_nlink==1
print('LIST_PUBLISH_INTERRUPTED_TWICE_OK')
run()
check()
run()
check()
def rejected():
    try: check()
    except sp.CalledProcessError:return
    raise RuntimeError('bad acceptance')
put(dest/'unexpected',b'not allowed')
rejected()
deny(run)
(dest/'unexpected').unlink()
keys3=[[n,p.stat().st_size,sha(p.read_bytes())] for n,p in sorted((q.name,q) for q in pubwork.iterdir())]
x.send(cmd,pubwork,keys3,100,lambda prompt:'SEND')
ypin=sha((json.dumps(keys3,separators=(',',':'))+'\n').encode())
check(ypin)
placed=Path('/tmp/access.sh').read_text().replace(x.PINS['access'],pins['access'])
def stage():
    return sp.run(['bash','-c',placed],input=(pin+'\n'+ypin+'\n').encode()).returncode
assert stage()==0 and stage()==0
put(Path.home()/'sv-access'/'unknown',b'new')
assert stage()!=0
print('ACCESS_SETUP_INPUTS_OK')
(top/'root-inputs').write_text(str(dest/'images')+'\n'+pins['approval']+'\n'+pins['image'])
q.write_bytes(b'changed')
rejected()
print('RESUME_PREFIX_OK VERIFY_OK REPLAY_OK EXTRA_DENIED CHANGED_DENIED',flush=True)
(d/'authorized_keys').unlink()
assert sp.run(cmd,input=b'').returncode==255
print('TEMP_LOGIN_DENIED')
shutil.copyfile(work/'images/node-image.tar',q)
