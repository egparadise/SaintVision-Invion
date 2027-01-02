"""Build a new offline package or print changed hashes. No installing or overwriting."""
import hashlib,os,pathlib,sys,tempfile,subprocess
from pathlib import Path
HERE=Path(__file__).resolve().parent
def build(dest):
    dest.mkdir(mode=0o700)
    manifest=b''
    for name in ['blocks.json','stage.py']:
        raw=(HERE/name).read_bytes()
        with (dest/name).open('xb') as f:f.write(raw)
        manifest+=hashlib.sha256(raw).hexdigest().encode()+b'  '+name.encode()+b'\n'
    with (dest/'SHA256SUMS').open('xb') as f:f.write(manifest)
    if os.name=='posix':
        for p in dest.iterdir():p.chmod(0o600)
    return hashlib.sha256(manifest).hexdigest()

def trial():
    with tempfile.TemporaryDirectory() as tmp:
        dest=Path(tmp)/'stage-runner'
        pin=build(dest)
        if os.name=='nt':
            # Test directory only. Set protected ACLs on this ephemeral fixture.
            cmd=r"""
$ErrorActionPreference='Stop'
$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User
foreach($p in @((Get-Item -LiteralPath .)) + @(Get-ChildItem -Force -LiteralPath .)){
 $acl=Get-Acl -LiteralPath $p.FullName
 $acl.SetSecurityDescriptorSddlForm(('O:'+ $sid.Value + 'D:P(A;;FA;;;'+$sid.Value+')'),[Security.AccessControl.AccessControlSections]'Owner, Access')
 Set-Acl -LiteralPath $p.FullName -AclObject $acl
 $after=Get-Acl -LiteralPath $p.FullName
 if($after.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $sid.Value){throw 'fixture owner'}
 if($after.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]).Count -ne 1){throw 'fixture access'}
}
"""
            subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',cmd],cwd=dest,check=True)
        def check(pin,ok):
            p=subprocess.run([sys.executable,'-IB',str(dest/'stage.py'),'check','--pin',pin],capture_output=True)
            assert (p.returncode==0)==ok and (b'PACKAGE_OK' in p.stdout)==ok,p.stderr[:600]
        check(pin,True)
        check('0'*64,False)
        (dest/'extra').touch()
        check(pin,False)
        (dest/'extra').unlink()
        (dest/'blocks.json').write_bytes(b'{}')
        check(pin,False)
        print('PACKAGE_STRICT',pin)

if __name__=='__main__':
    if sys.argv[1]=='--test':trial()
    else:print(build(Path(sys.argv[1])))
