"""Disposable hosted Windows job. All keys, node material and peers are synthetic."""
from chain_v3 import *
import chain_v3 as c
import io,tarfile,shutil,time
mode,user,token=sys.argv[1:4]
sys.argv_digest=sys.argv[4] if mode=='back' else None
verify(mode in ('make','back','empty') and user==os.environ['USERNAME'] and re.fullmatch('trial[a-f0-9]{10}',user) and re.fullmatch('[a-f0-9]{32}',token),'CI owner')
os.environ['GITHUB_ACTIONS']='true'
home=c.home=Path('C:/sv51-'+token)
repo=here.parents[1]/'baseline'
env=c.env=dict(os.environ,USERPROFILE=str(home),LOCALAPPDATA=str(home),HOME=str(home),PYTHONDONTWRITEBYTECODE='1',PYTHONUTF8='1',GIT_CONFIG_COUNT='1',GIT_CONFIG_KEY_0='safe.directory',GIT_CONFIG_VALUE_0=repo.as_posix(),GIT_OPTIONAL_LOCKS='0')
blocks.update(json.loads((here/'recovery.json').read_bytes()))
trust=home/'SaintVisionIssuance'
node=trust/'node5'
py=sys.executable
image='sha256:'+'7'*64
work='sha256:'+'8'*64
key=trust/'node-key.pem'
limits=trust/'limits.json'
def fill(k,*args):
    holes=re.findall("'(<[^'\\n]+>)'",blocks[k]['raw'])
    verify(len(holes)==len(args),k)
    return render(k,dict(zip(holes,args)))
def start():
    home.mkdir(mode=0o700)
    session('scope',"""$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$own=New-Object Security.AccessControl.DirectorySecurity
$own.SetSecurityDescriptorSddlForm("D:P(A;OICI;FA;;;$sid)(A;OICI;FRFX;;;BA)",'Access')
$own.SetOwner([Security.Principal.WindowsIdentity]::GetCurrent().User)
[IO.Directory]::SetAccessControl($PSScriptRoot,$own)
'ISOLATED'""",'ISOLATED')
    (trust/'issuance').mkdir(parents=True)
    session('271b',fill('271b',py,repo),'ISSUANCE_FOLDERS_READY')
def tar(path,data):
    with tarfile.open(path,'x') as f:
        d=tarfile.TarInfo('node5/')
        d.type=tarfile.DIRTYPE
        f.addfile(d)
        for n in ['ca.pem','node-cert.pem','peer-policy.json','signer.pub','founding.json']:
            raw=data if n=='founding.json' else b'fixture'
            m=tarfile.TarInfo('node5/'+n)
            m.size=len(raw)
            f.addfile(m,io.BytesIO(raw))
def doc():
    values={'operation':uid(),'tenant':uid(),'caDigest':pin(b'fixture'),'serverIP':'192.0.2.21','members':{'node'+str(i):{'id':'nod_'+str(i)*26,'endpoint':'https://192.0.2.'+str(47+i)+':56417'} for i in range(1,6)}}
    return json.dumps(values,sort_keys=True,separators=(',',':')).encode()
def before():
    data=doc()
    ident=json.loads(data)
    op=ident['operation']
    nid=ident['members']['node5']['id']
    meta=trust/'founding-node/public/node5.json'
    meta.parent.mkdir(parents=True)
    meta.write_text(json.dumps({'id':nid}))
    hand=trust/'handover'
    plan=hand/'plan-full/plan.json'
    plan.parent.mkdir(parents=True)
    plan.write_text(json.dumps({'operation':op}))
    pkg=hand/'bundles/node5.tar'
    pkg.parent.mkdir()
    tar(pkg,data)
    raw=str(int(time.time()))
    gate='.'.join(['node5',op,pin(data),pin(plan.read_bytes()),nid,raw,raw])
    gate+='.'+pin(gate.encode())
    def call(step,expected,deny=False):
        body=fill('347',py,repo,step,gate,expected)
        orig='def docker(*a): return run(*engine(),*a)'
        verify(body.count(orig)==1,'engine')
        body=body.replace(orig,"def docker(*a):\n    need(a[:2] in [('volume','ls'),('container','ls')],'unexpected query')\n    return b''")
        return session('347',body,'FILES_SHA256' if step=='look' else 'RECOVERY_NAMES_FREE',reject=deny)
    digest=re.search('FILES_SHA256 ([a-f0-9]{64})',call('look','none'))[1]
    call('keep','f'*64,True)
    verify(plan.exists() and pkg.exists(),'denial wrote data')
    for _ in range(2):verify(digest in call('keep',digest),'same snapshot')
    dest=trust/'handover-kept'/op
    verify(not plan.exists() and not pkg.exists() and (dest/'bundles/node5.tar').is_file() and (dest/'plan-full/plan.json').is_file(),'archive')
    print('PRECREATE_347_OK')
def mock(body):
    body=re.sub(r'(?m)^\$docker = Join-Path [^;]+;',"$docker = 'Mock-Volume';",body)
    verify('docker.exe' not in body and 'Mock-Volume' in body,'no docker')
    return pre+body.replace('& $python -B ','Mock-Manage ')
pre=r"""
function Mock-Volume {
 $global:LASTEXITCODE=0
 $vol=Join-Path $HOME 'vol'
 if ($args[1] -eq 'volume' -and $args[2] -eq 'create') {[IO.File]::WriteAllText($vol,$label);return}
 if ($args[1] -eq 'volume' -and $args[2] -eq 'ls'){if(Test-Path $vol){'sv-pc5-fixed'};return}
 if ($args[1] -eq 'container' -and $args[2] -eq 'ls'){if(Test-Path "$HOME/created"){'a'*64};return}
 if ($args[1] -eq 'run' -and $args -contains $step -and $args -contains $operation -and $args -contains $sha -and $args -contains $cid){
   if($step -eq 'stop'){[IO.File]::WriteAllText("$HOME/stopped",$operation)}
   elseif($step -eq 'keep' -and [IO.File]::ReadAllText("$HOME/stopped") -eq $operation){[IO.File]::Delete("$HOME/created")}
   else {throw 'sequence'}
   return
 }
 throw 'engine args'
}
function Mock-Manage {
 $global:LASTEXITCODE=0
 if ($args -contains 'import-node5'){if(!(Test-Path "$node\limits.json")){throw 'limits'};return}
 if ($args -contains 'create-founding'){[IO.File]::WriteAllText((Join-Path $HOME 'created'),$sha);return}
 if ($args[0] -ne '-c' -or $args -notcontains ('a'*64)){throw 'inspect'}
}
"""
def deploy(k,payload,data):
    return mock(fill(k,py,repo,payload,pin(payload.read_bytes()),key,limits,pin(limits.read_bytes()),pin(data),image,work,'trial','/test'))
def make():
    hosts={}
    for i in range(1,5):
        slot='node'+str(i)
        file=trust/(slot+'.known')
        file.write_bytes(slot.encode()+b' '+Ed25519PrivateKey.generate().public_key().public_bytes(ser.Encoding.OpenSSH,ser.PublicFormat.OpenSSH)+b'\n')
        hosts[slot]=dict(host=slot+'.invalid',port=22,alias=slot,user='trial',identity=str(trust/'unconnected'),knownHosts=str(file))
    host=trust/'hosts.json'
    host.write_text(json.dumps(hosts))
    data=doc()
    path=home/'node5.tar'
    tar(path,data)
    key.write_bytes(b'inert fixture')
    limits.write_bytes(b'{}')
    session('151b',fill('151b',py,repo,path,pin(path.read_bytes()),pin(data),host,'sha256:'+'9'*64),'FOUNDING_COPY')
    session('151c',deploy('151c',path,data),'NODE_CREATED node5')
    verify((node/'founding.json').read_bytes()==(trust/'founding-approved/node5/founding.json').read_bytes()==data,'created')
    print('STANDARD_HANDOVER',pin(data))
def back():
    original=(node/'founding.json').read_bytes()
    verify(pin(original)==sys.argv_digest,'admin and standard mismatch')
    op=json.loads(original)['operation']
    hand=trust/'handover'
    (hand/'plan-full').mkdir(parents=True)
    (hand/'plan-full/plan.json').write_text(json.dumps({'operation':op}))
    (hand/'bundles').mkdir()
    (home/'node5.tar').rename(hand/'bundles/node5.tar')
    (hand/'limits').mkdir()
    shutil.copyfile(limits,hand/'limits/node5.json')
    def recover(step):
        return mock(fill('208',step,op,'a'*64,image,'sha256:'+'9'*64,trust/'founding-approved/node5/founding.json',pin(original),here/'first_start_recovery.py'))
    session('208',recover('names'),'RECOVERY_NAMES_FREE',reject=True)
    for step in ['stop','keep','names']:
        session('208',recover(step),'RECOVERY_NAMES_FREE' if step=='names' else 'RECOVERY_STEP_OK '+step)
    old=trust/('kept-'+op+'-node5')
    verify(not node.exists() and (old/'founding.json').read_bytes()==original and (trust/'handover-kept'/op/'bundles/node5.tar').exists(),'saved')
    data=doc()
    path=hand/'bundles/node5.tar'
    path.parent.mkdir()  # PC3 delivery creates a fresh destination after archive
    tar(path,data)
    body=deploy('209',path,data)
    session('209',body.replace(pin(path.read_bytes()),'0'*64),'NODE_CREATED',reject=True)
    verify(not node.exists(),'wrong pin')
    session('209',body,'NODE_CREATED node5')
    verify((node/'founding.json').read_bytes()==data and (node/'node-key.pem').read_bytes()==key.read_bytes() and (old/'founding.json').read_bytes()==original,'replacement')
    session('209',body,'NODE_CREATED',reject=True)
    print('STANDARD_RETURN_208_209_OK',pin(original))
if mode=='make':
    start()
    make()
elif mode=='back':
    try:back()
    finally:shutil.rmtree(home)
else:
    start()
    try:before()
    finally:shutil.rmtree(home)
