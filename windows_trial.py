import os, sys, time, subprocess as sp, threading, socket, secrets, uuid, shutil, json, logging, traceback
from pathlib import Path
from datetime import datetime,timezone,timedelta
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
import paramiko as ssh
from cryptography.hazmat.primitives import serialization as fmt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey as Key
from cryptography.hazmat.primitives.asymmetric import rsa
from winpty import PtyProcess
logging.disable(logging.CRITICAL)
assert os.environ.get('GITHUB_ACTIONS')=='true' and os.name=='nt'
root=Path.home()/'SaintVisionIssuance'
import win32api, win32security, win32con
access=win32security.OpenProcessToken(win32api.GetCurrentProcess(),win32con.TOKEN_QUERY|win32con.TOKEN_ADJUST_DEFAULT)
sid=win32security.GetTokenInformation(access,win32security.TokenUser)[0]
win32security.SetTokenInformation(access,win32security.TokenOwner,sid)
sp.run(['powershell.exe','-NoProfile','-Command',r"""
$ErrorActionPreference='Stop'
$me = [Security.Principal.WindowsIdentity]::GetCurrent().User
$acl = [Security.AccessControl.DirectorySecurity]::new()
$acl.SetOwner($me)
$acl.SetAccessRuleProtection($true,$false)
$acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($me,'FullControl','ContainerInherit,ObjectInherit','None','Allow'))
[IO.Directory]::CreateDirectory((Join-Path $env:USERPROFILE 'SaintVisionIssuance'),$acl) | Out-Null
"""],check=True)
me=sp.check_output(['whoami','/user','/fo','csv','/nh']).decode('ascii').split('"')[-2]
def acl(path,rule):
    sp.run(['icacls',path,*rule],check=True,stdout=sp.DEVNULL)

D=root/'product'
shutil.copytree('tools',D/'tools')
shutil.copytree('deploy',D/'deploy')
shutil.copytree('fieldtrial',D/'fieldtrial')
shutil.copy('issuance_transfer.py',root)
for mod in Path.cwd().glob('owner_*.py'):shutil.copy(mod,root)
sys.path[:0]=[str(root),str(D/'fieldtrial')]
import issuance_transfer as t
import node_bootstrap_issuance as init
from node_issuance_authority import sign,stamp
import node_first_release_signing as sg
import node_bootstrap_windows as win
import renewal_relay as relay
from pc5_manager import floor
from node_transition_approval import digest
canon=t.canonical
def uid():return str(uuid.uuid4())
def now():return datetime.now(timezone.utc)
def pin(k):return k.public_key().public_bytes(fmt.Encoding.PEM,fmt.PublicFormat.SubjectPublicKeyInfo)
def private(k,p):return k.private_bytes(fmt.Encoding.PEM,fmt.PrivateFormat.PKCS8,fmt.BestAvailableEncryption(p.encode()))
def gen(n):
    p=keys/n
    k=Key.generate()
    p.write_bytes(k.private_bytes(fmt.Encoding.PEM,fmt.PrivateFormat.OpenSSH,fmt.NoEncryption()))
    return ssh.Ed25519Key.from_private_key_file(str(p))
keys=root/'\ud55c\uae00 test key'
keys.mkdir()
host=gen('host')
issue=gen('issue')
route=gen('route')
def known(n,k):
    p=keys/(n+'.pub')
    p.write_bytes((n+' ssh-ed25519 '+k.get_base64()+'\r\n').encode())
    return str(p)
nodes={'node'+str(i):'nod_'+str(i)*26 for i in range(1,6)}
port=24681
def site(n,case):
    return dict(host='127.0.0.'+n[-1],alias=n,user='sv-'+('issue' if case else 'relay'),port=port,
                identity=str(keys/('issue' if case else 'route')),knownHosts=known(n,host))
cfg=dict(managerImage='sha256:'+'1'*64,hosts={n:site(n,False) for n in list(nodes)[:4]},nodes=nodes)
(root/'relay.json').write_bytes(json.dumps(cfg,indent=2).replace('\n','\r\n').encode())
(root/'issuance-transfer.json').write_bytes(canon({n:site(n,True) for n in ['node2','node3']}))
for target in [root,keys,keys/'node3.pub']:
    a=sp.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',win.CHECK],env=dict(os.environ,SV_CHECK_PATH=str(target),SV_OWNER_ONLY='0'),capture_output=True)
    if a.returncode:print(a.stderr[:410].decode(errors='replace'))
    print('ACL',target.name.encode().hex(),a.returncode,[err for err in ('owner','untrusted ACL','null ACL','reparse point','unsupported ACL','local NTFS','Exception','Get-Acl','Get-Item') if err.encode() in a.stderr],flush=True)
assert Path(relay.ssh(cfg['hosts']['node3'])[0]).samefile(Path(os.environ['SystemRoot'])/'System32/OpenSSH/ssh.exe')
batch='1'*64
flags={}
class Gate(ssh.ServerInterface):
    def check_auth_publickey(self,u,k):
        self.user=u
        return ssh.AUTH_SUCCESSFUL if (u,k) in [('sv-issue',issue),('sv-relay',route)] else ssh.AUTH_FAILED
    def get_allowed_auths(self,u):return 'publickey'
    def check_channel_request(self,kind,i):return 0 if kind=='session' else 1
    def check_channel_exec_request(self,c,cmd):
        self.cmd=cmd.decode()
        self.ready.set()
        return True
def serve(conn,n):
    tr=ssh.Transport(conn)
    try:
        tr.add_server_key(host)
        g=Gate()
        g.ready=threading.Event()
        tr.start_server(server=g)
        c=tr.accept(10)
        if c is None or not g.ready.wait(10):return
        c.settimeout(340)
        source=c.makefile('rb')
        def line():
            b=source.readline()
            assert b.endswith(b'\n') and not b.endswith(b'\r\n')
            return json.loads(b)
        a=g.cmd.split()
        print("command",n,Path(a[2]).name,flush=True)
        assert a[:2]==['sudo','-n']
        if g.user=='sv-issue':
            assert n=='node2' and a[2:]==['/opt/saintvision/issuance-transfer-node2']
            if flags.get('binary'):
                data=source.read()
                c.sendall(data)
            else:
                assert json.loads(t.receive(source))==dict(mode='bootstrap',token=token)
                c.sendall(b64encode(packet)+b'\n')
                if flags.get('drop'):return
                answer=t.receive(source)
                assert answer==ack
                flags['answered']=True
                c.sendall(b64encode(digest(answer).encode())+b'\n')
        elif a[2].endswith('/s12-close'):
            q=line()
            if q['approvalDigest']=='9'*64:
                flags['slow']=time.monotonic()
                while tr.is_active():time.sleep(.25)
                return
            ch=dict(q,nonce=secrets.token_hex(32))
            c.sendall(canon(ch)+b'\n')
            got=line()
            assert got['challenge']==ch and len(got['observations'])==5
            c.sendall(canon(dict(q,action='close'))+b'\n')
        elif a[2].endswith('/s12-observe'):
            q=line()
            assert q['slot']==n
            c.sendall(canon(floor(q['node'],q['nonce']))+b'\n')
        elif a[2].endswith('/first-release-endpoint'):
            assert n=='node4' and a[4]==digest(request)
            if a[3]=='fetch':c.sendall(request)
            else:
                reply=source.read()
                op.public_key().verify(rkey.decrypt(sg.check_response(reply,digest(request)),sg.seal(request)),grant['purpose'].encode()+b'\0'+sg.release.canonical(grant))
                flags['signed']=digest(reply)
        elif a[2].endswith('/s14-check'):
            c.sendall(canon(dict(body=dict(kind='install',issued=int(time.time()),count=5,remaining=5,closure=False,proposal=batch),signature='2'*128)))
        elif a[2].endswith('/s14-install'):
            data=source.read()
            assert json.loads(data)['body']['proposal']==batch
            c.sendall(digest(data).encode())
        else:raise ValueError()
        c.send_exit_status(0)
        c.shutdown_write()
        time.sleep(.15)
    except Exception as e:print('endpoint',type(e).__name__,traceback.extract_tb(e.__traceback__)[-1].lineno,flush=True)
    finally:tr.close()
def listen(n):
    s=socket.socket()
    s.bind(('127.0.0.'+n[-1],port))
    s.listen()
    while True:threading.Thread(target=serve,args=(s.accept()[0],n),daemon=True).start()
for n in list(nodes)[:4]:threading.Thread(target=listen,args=(n,),daemon=True).start()
def cmd(name,*args):
    return [sys.executable,'-IB',str(root/'issuance_transfer.py' if name=='issue' else D/'fieldtrial'/(name+'.py')),*args]
def cli(name,*args,ok=True,timeout=100):
    before=time.monotonic()
    r=sp.run(cmd(name,*args),capture_output=True,timeout=timeout)
    print(name,r.returncode,round(time.monotonic()-before,2),flush=True)
    if (r.returncode==0)!=ok:
        print(r.stderr[-650:].decode(errors='replace'))
        if name=='s12':
            import s12
            s12.run(cfg,dict(operation=uid(),approvalDigest=batch))
        raise AssertionError()
    return r.stdout
def slow():
    start=time.monotonic()
    cli('s12',uid(),'9'*64,ok=False,timeout=337)
    if 'slow' not in flags:print("slow challenge not seen",flush=True)
    assert 'slow' in flags and 300<=time.monotonic()-start<337
    print('S12 300s deadline enforced',flush=True)
def console(args,actions,success):
    p=PtyProcess.spawn(sp.list2cmdline(args),dimensions=(60,220))
    result=''
    try:
        for prompt,key in actions:
            while prompt not in result:
                result+=p.read()
            if key:p.write(key)
            result=''
        while p.isalive():
            try:result+=p.read()
            except EOFError:break
        assert (p.exitstatus==0)==success,(p.exitstatus,success)
    except BaseException:
        print('terminal stage',prompt,'status',p.exitstatus,'error types',[v for v in ('STOP','ValueError','KeyboardInterrupt','Traceback','PermissionError','EOFError') if v in result])
        raise
    finally:
        if p.isalive():p.terminate(force=True)
def test():
    global grant,request,rkey,op,token,packet,ack
    binary=bytes(range(256))*22+b'\r\n\x00\n'
    flags['binary']=True
    def echo():
        with t.connection('node2') as (src,dst):
            dst.write(binary)
            dst.close()
            assert src.read()==binary
    p=sp.run(relay.ssh(site('node2',True))[:-1]+['/opt/saintvision/issuance-transfer-node2'],input=binary,capture_output=True)
    print('direct echo',p.returncode,len(p.stdout),[m for m in ('bad permissions','Permission denied','host key','Host key','not accessible','No such file','invalid format','Connection refused','Could not','Bad owner') if m.encode() in p.stderr])
    echo()
    print('native OpenSSH binary SHA256',digest(binary),keys.name.encode().hex(),flush=True)
    known('node2',route)
    try:echo()
    except (AssertionError,ValueError,OSError):print('wrong host pin rejected')
    else:raise AssertionError()
    known('node2',host)
    acl(keys/'issue',['/grant','*S-1-1-0:R'])
    try:echo()
    except (AssertionError,ValueError,OSError):print('broad SSH key ACL refused')
    else:raise AssertionError('broad SSH key ACL accepted')
    acl(keys/'issue',['/remove:g','*S-1-1-0'])
    echo()
    flags['binary']=False
    import s12
    s12.run(cfg,dict(operation=uid(),approvalDigest=batch))
    assert b'S12 CLOSED' in cli('s12',uid(),batch)
    assert b'Receipt SHA256' in cli('s14','install','node1',batch)
    print('S12 LF, five slots and S14 install passed',flush=True)
    tenant=uid()
    owner=Key.generate()
    rootkey=Key.generate()
    plan=dict(purpose=init.DOMAIN[:-1].decode(),planId=uid(),tenant=tenant,epoch=uid(),database='fixture',
              systemIdentifier='99',inventorySha256='1'*64,backupSha256='2'*64,
              targets={s:dict(spki=init.pin(k.public_key()),count=1) for s,k in
                      (('root',rootkey),('issuer',Key.generate()),('CP',Key.generate()))},
              expires=stamp(now()+timedelta(hours=1)))
    raw=canon(plan)
    pub=root/'issuance'
    home=pub/'bootstrap'/tenant
    home.mkdir(parents=True)
    t.EX.mkdir()
    (pub/'bootstrap.pub').write_bytes(pin(owner))
    for d in (pub,home):(d/'bootstrap.spki-sha256').write_text(init.pin(owner.public_key()))
    (home/'installation.json').write_bytes(raw)
    (home/'installation.sig').write_text(sign(init.DOMAIN,plan,owner))
    (home/'installation.sha256').write_text(digest(raw))
    token=secrets.token_hex(32)
    req=t.boot.request(plan,[],'root',plan['planId'],token,plan['expires'])
    packet=canon(dict(history=[],request=req))
    ack=sign(t.boot.ACK,req,owner).encode()
    (t.EX/(token+'.ack')).write_bytes(ack)
    command=cmd('issue','bootstrap',token)
    console(command,[('Retype SHA256','\x03')],False)
    assert 'answered' not in flags
    flags['drop']=True
    console(command,[('Retype SHA256',digest(packet)+'\r'),('type SEND','SEND\r')],False)
    assert 'answered' not in flags
    flags['drop']=False
    console(command,[('Retype SHA256',digest(packet)+'\r'),('type SEND','SEND\r'),('Transfer complete',None)],True)
    assert flags['answered'] and (t.EX/(token+'.json')).read_bytes()==packet
    print('ConPTY Ctrl+C and disconnect then same packet succeeded',flush=True)
    op=Key.generate()
    password=secrets.token_hex(24)
    folder=root/'writer-operator'
    folder.mkdir()
    key=folder/'operator.pk8'
    key.write_bytes(private(op,password))
    (folder/'operator.pub').write_bytes(pin(op))
    (folder/'operator.spki-sha256').write_text(init.pin(op.public_key()))
    acl(key,['/grant','*S-1-5-18:R'])
    try:win.secure(key,owner_only=True)
    except ValueError:print('non-owner signing key ACL rejected')
    else:raise AssertionError()
    acl(key,['/remove:g','*S-1-5-18'])
    rkey=rsa.generate_private_key(public_exponent=65537,key_size=3072)
    def make(seconds):
        global grant,request
        at=now()-timedelta(seconds=1)
        grant=dict(purpose=sg.release.PURPOSE,verifiedAt=at.isoformat(),expires=(at+timedelta(seconds=seconds)).isoformat(),nonce=uid(),
            operation=uid(),batch=batch,tenant=tenant,epoch=uid(),generation=1,node=nodes['node1'],inventory=batch,checkpoint=batch,controlCommit=batch,restoreEvidence=None)
        request=sg.release.canonical(dict(purpose=sg.REQUEST,grant=sg.release.canonical(grant).decode(),replyKey=pin(rkey).decode()))
        return ['sign','node1',batch,digest(request)]
    cli('s14',*make(301),ok=False)
    cli('s14',*make(1),ok=False)
    assert 'signed' not in flags
    args=make(300)
    sg.review(request,digest(request))
    console(cmd('s14',*args),[('with SIGN','SIGN\r'),('key password',password+'\r'),('Sealed response delivered',None)],True)
    assert flags['signed']==digest((root/('first-'+digest(request))/'response.json').read_bytes())
    import s14
    from unittest.mock import patch
    rotation=b"node5-test"
    proposal=digest(rotation)
    manifest=canon(dict(nodes=[dict(nodeId=nodes['node5'],proposalDigest=proposal)]))
    place=root/'renewal-node5'/digest(manifest)
    src=place/'inspect-install'
    src.mkdir(parents=True)
    (src/'batch.json').write_bytes(manifest)
    (src/'rotation.json').write_bytes(rotation)
    ticket=canon(dict(body=dict(kind='install',issued=int(time.time()),count=5,remaining=5,closure=False,proposal=proposal),signature='2'*128))
    s14.install5(root,digest(manifest),nodes['node5'],ticket)
    assert (place/'install/fleet-check.json').read_bytes()==ticket
    print("S14 node5 owner inherited",flush=True)
    import owner_vault as vault
    secret=secrets.token_hex(32)
    folders=vault.inputs(t,"pc5")
    (pub/"sealed").mkdir()
    (pub/"rescue").mkdir()
    fresh={"operator":op,"enable":Key.generate(),"transfer":Key.generate(),"bootstrap":owner}
    records={}
    for n,target in folders.items():
        target.parent.mkdir(parents=True,exist_ok=True)
        if n!="operator":target.write_bytes(private(fresh[n],password))
        if n in ("operator","enable"): win.secure(target,owner_only=True)
        prefix={"operator":"writer-operator/operator","enable":"approval-mode/writer-operator/operator","bootstrap":"issuance/bootstrap","transfer":"issuance/transfer"}[n]
        records[prefix+".pub"]=pin(fresh[n])
        records[prefix+".spki-sha256"]=init.pin(fresh[n].public_key()).encode()
    for n in t.boot.BASE: records["issuance/bootstrap/"+tenant+"/"+n]=(home/n).read_bytes()
    program=[sys.executable,"-IB",str(root/"owner_custody.py")]
    console(program+["seal",tenant],[("Separate recovery passphrase:",secret+"\r"),("Repeat recovery passphrase:",secret+"\r"),("Sealed pc5",None)],True)
    stored,=(pub/"sealed").glob("*.box")
    box=stored.read_bytes()
    raw=canon(dict(export="1"*64,role="pc5",tenant=tenant,epoch=plan["epoch"],sequence=2,tip="2"*64,box=digest(box),plan="3"*64,
                   files={k:b64encode(v).decode() for k,v in records.items()}))
    name=digest(raw)
    folder=pub/"rescue"/name
    folder.mkdir()
    for k,v in (("sealed.box",box),("public.ledger",raw),("complete",digest(raw+box).encode())):(folder/k).write_bytes(v)
    assert root==Path.home()/"SaintVisionIssuance" and os.environ["GITHUB_ACTIONS"]=="true"
    for path in folders.values():path.unlink()
    for n in records:
        if (root/n).exists():(root/n).unlink()
    assert not any(p.exists() for p in folders.values())
    console(program+["recover",name,name,"2","2"*64],[("Separate recovery passphrase:",secret+"\r"),("Recovery files restored",None)],True)
    for n,path in folders.items():
        win.secure(path,owner_only=(n in ("operator","enable")))
        assert pin(fmt.load_pem_private_key(path.read_bytes(),password.encode()))==pin(fresh[n])
    print("PC5 four sealed keys restored with current user NTFS ACL and public pins",flush=True)

    print('S14 301s and expired refused, 300s valid encrypted response verified',flush=True)
    print('\ud55c\uae00 \uacbd\ub85c \ubc0f \uc804\uc1a1 \ud655\uc778',flush=True)
pool=ThreadPoolExecutor(1)
future=pool.submit(slow)
try:
    test()
    future.result()
except BaseException as exc:
    for f in traceback.extract_tb(exc.__traceback__):print(Path(f.filename).name,f.lineno)
    print(type(exc).__name__,flush=True)
    for path in root.glob("first-*/**/*"):
        print(path.name,"confirmed owner",win.secure(path)==path,flush=True)
    os._exit(1)
