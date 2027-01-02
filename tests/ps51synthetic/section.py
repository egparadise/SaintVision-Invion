import chain_v3 as c
from chain_v3 import *
def founding(trust,py):
    import io,tarfile
    sys.path[:0]=[str(repo/'tools'),str(repo/'deploy/lan')]
    import fixture
    host={}
    for slot in list(fixture.ID)[:-1]:
        file=trust/(slot+'.known')
        file.write_text(slot+' ssh-ed25519 '+Ed25519PrivateKey.generate().public_key().public_bytes(ser.Encoding.OpenSSH,ser.PublicFormat.OpenSSH).decode().split()[1]+'\n')
        host[slot]=dict(host=slot+'.invalid',port=22,alias=slot,user='trial',identity=str(trust/'unconnected'),knownHosts=str(file))
    hosts=trust/'hosts.json'
    hosts.write_text(json.dumps(host))
    toc=home/'node5.tar'
    data=fixture.r.canonical({'tenant':fixture.TENANT,'caDigest':pin(fixture.CHAIN),'members':{k:{'id':v} for k,v in fixture.ID.items()}})
    with tarfile.open(toc,'x') as tar:
        d=tarfile.TarInfo('node5/')
        d.type=tarfile.DIRTYPE
        tar.addfile(d)
        for name in ('ca.pem','node-cert.pem','peer-policy.json','signer.pub','founding.json'):
            raw=data if name=='founding.json' else fixture.CHAIN if name=='ca.pem' else b'standin'
            entry=tarfile.TarInfo('node5/'+name)
            entry.size=len(raw)
            tar.addfile(entry,io.BytesIO(raw))
    body=render('151b',{'<승인된 Python의 절대 경로>':py,'<후보 저장소 폴더의 절대 경로>':repo,
        '<옮겨 온 node5.tar의 절대 경로>':toc,'<PC3 화면에서 적은 이 묶음의 해시>':pin(toc.read_bytes()),'<따로 적어 둔 창설 원문의 SHA-256 64자>':pin(data),
        '<SaintVisionIssuance 아래 hosts.json의 절대 경로>':hosts,'<승인된 PC5 관리 이미지의 sha256: ID>':'sha256:'+'9'*64})
    session('151b',body,'FOUNDING_COPY')
    verify((trust/'founding-approved/node5/founding.json').read_bytes()==data and json.loads((trust/'relay.json').read_bytes())['nodes']==fixture.ID,'relay')
    session('151b',body,'FOUNDING_COPY',reject=True)

    bundle=trust/'founding-approved/node5/founding.json'
    ca=render('270a',{'<승인된 Python의 절대 경로>':py,'<후보 저장소 폴더의 절대 경로>':repo,
        '<옮겨 온 node5.tar의 절대 경로>':toc,'<PC3 화면에서 적은 이 묶음의 해시>':pin(toc.read_bytes()),
        '<NB-151b가 낸 FOUNDING_COPY의 경로>':bundle,'<따로 적어 둔 창설 원문의 SHA-256 64자>':pin(data),
        '<S3에서 PC2 화면을 보고 적은 chain.pem의 SHA-256 64자>':pin(fixture.CHAIN)})
    session('270a',ca.replace(pin(fixture.CHAIN),'f'*64),'RENEWAL_CA_READY',reject=True)
    for _ in range(2):session('270a',ca,'RENEWAL_CA_READY node5 '+fixture.TENANT)
    verify((trust/'issuance/regular'/fixture.TENANT/'ca.pem').read_bytes()==fixture.CHAIN,'CA handover')


verify(len(sys.argv)==3 and sys.argv[1]=='true' and sys.argv[2]==os.environ['USERNAME'] and re.fullmatch('trial[a-f0-9]{10}',sys.argv[2]),'CI identity')
os.environ['GITHUB_ACTIONS']=sys.argv[1]
with tempfile.TemporaryDirectory(dir=Path('C:/'),prefix='sv51-') as name:
    home=c.home=Path(name)
    env=c.env=dict(os.environ,USERPROFILE=name,LOCALAPPDATA=name,PYTHONUTF8='1',PYTHONDONTWRITEBYTECODE='1')
    session('scope',"""$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$own=New-Object Security.AccessControl.DirectorySecurity
$own.SetSecurityDescriptorSddlForm("D:P(A;OICI;FA;;;$sid)",'Access')
$own.SetOwner([Security.Principal.WindowsIdentity]::GetCurrent().User)
[IO.Directory]::SetAccessControl($PSScriptRoot,$own)
'ISOLATED'""",'ISOLATED')
    (home/'SaintVisionIssuance/issuance').mkdir(parents=True)
    sys.path.insert(0,str(repo/'tools'))
    import node_bootstrap_windows as win
    for path in [home,home/'SaintVisionIssuance',home/'SaintVisionIssuance/issuance']:
        check=sp.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',win.CHECK],env=dict(env,SV_CHECK_PATH=str(path)),capture_output=True)
        if check.returncode:print('scope check',path.name,check.stderr.decode('utf8','replace').splitlines()[0][:90])
        verify(not check.returncode,'local ACL')
    c.early()
    session('271b',render('271b',{'<승인된 Python의 절대 경로>':sys.executable,'<후보 저장소 폴더의 절대 경로>':repo}),'ISSUANCE_FOLDERS_READY node5 3')
    founding(home/'SaintVisionIssuance',sys.executable)
    import shutil
    for part in ['tools','deploy/lan']:shutil.copytree(repo/part,home/'SaintVisionIssuance/product'/part)
    import fixture
    curr=fixture.renewal()
    op=curr['b']['operation']
    session('273a',render('273a',{'<승인된 Python의 절대 경로>':sys.executable,'<PC3 화면에서 적은 작업 번호>':op,'<PC3 화면에서 적은 currentSHA256 64자>':fixture.r.inventory(curr['b'])}),'CURRENT_READY node5 '+op)
    print('CA_TO_CURRENT_OK')
