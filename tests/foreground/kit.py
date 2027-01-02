"""Independent preflight. Verify this file from the external list before calling it."""
from pathlib import Path
import hashlib,re,os,sys,stat,shutil
HEX='[0-9a-f]{64}'
FILES={'human.py','plan.json','blocks.json','start.sh','start.ps1','kit.py'}
def digest(b):return hashlib.sha256(b).hexdigest()
def require(x):
    if not x:raise ValueError('STOP package')
def readfile(p):
    st=p.lstat()
    require(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and not getattr(st,'st_file_attributes',0)&1024)
    return p.read_bytes()
def package(root,pin):
    root=Path(root)
    require(not root.is_symlink() and root.is_dir() and not getattr(root.stat(),'st_file_attributes',0)&1024)
    manifest=readfile(root/'SHA256SUMS')
    require(digest(manifest)==pin)
    files=set()
    for l in manifest.decode('ascii').splitlines():
        require(re.fullmatch(HEX+r'  [a-z][a-z0-9_.-]{0,60}',l))
        h,name=l.split('  ')
        require(name not in files and digest(readfile(root/name))==h)
        files.add(name)
    require(files==FILES and {p.name for p in root.iterdir()}==files|{'SHA256SUMS'})
    if os.name=='nt':
        import subprocess
        cmd=r"""
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User
foreach($p in @((Get-Item -LiteralPath .)) + @(Get-ChildItem -Force -LiteralPath .)){
 $acl=Get-Acl -LiteralPath $p.FullName
 if ($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $sid.Value) {exit 31}
 $rules=$acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])
 if (-not $rules.Count) {exit 32}
 foreach ($a in $rules) {
  if ($a.AccessControlType -eq 'Allow' -and $a.IdentityReference.Value -ne $sid.Value -and
      ([int]$a.FileSystemRights -band 0xD0156)) {exit 33}
 }
}
'ACL_OK'
"""
        shell=Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
        r=subprocess.run([str(shell),'-NoProfile','-NonInteractive','-Command',cmd],cwd=root,capture_output=True,timeout=20)
        if r.returncode or r.stderr or r.stdout.strip()!=b'ACL_OK':
            raise ValueError('ACL check '+str(r.returncode)+' stderr='+str(bool(r.stderr)))
    elif os.name=='posix':
        for p in [root,*root.iterdir()]:
            require(p.stat().st_uid==0 and stat.S_IMODE(p.stat().st_mode)==(0o700 if p==root else 0o600))


if __name__=='__main__':
    root=Path(__file__).resolve().parent
    if sys.argv[1]=='build':
        target=Path(sys.argv[2]);target.mkdir(mode=0o700)
        for name in sorted(FILES):
            (target/name).write_bytes(readfile(root/name))
        data=''.join(digest(readfile(target/n))+'  '+n+'\n' for n in sorted(FILES)).encode()
        (target/'SHA256SUMS').write_bytes(data)
        if os.name=='posix':
            for p in target.iterdir():p.chmod(0o600)
        print('MANIFEST',digest(data))
    elif sys.argv[1]=='check':
        package(root,sys.argv[2]);print('KIT_OK')
    else:raise SystemExit(2)
