"""Disposable account only. Interrupt the actual generator before its public file."""
import os
from pathlib import Path
import subprocess as sp
import sys
import secrets

if os.getenv("RUNNER_ENVIRONMENT")!="github-hosted" or not __debug__ or os.name!="nt":
    sys.exit(2)

repo=Path.cwd()
sys.path.insert(0,str(repo/"tools"))
import node_bootstrap_windows as w
import node_writer_evidence as writer
os.environ.pop("PSModulePath",None)

def own_files():
    """A hosted runner is elevated, so Administrators would own new files. PC5 runs as an ordinary account."""
    import ctypes
    from ctypes import wintypes
    api, kernel = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    api.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    api.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    api.SetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    token, size, user = wintypes.HANDLE(), wintypes.DWORD(), ctypes.create_string_buffer(256)
    assert api.OpenProcessToken(kernel.GetCurrentProcess(), 0x0088, ctypes.byref(token)), ctypes.get_last_error()
    assert api.GetTokenInformation(token, 1, user, len(user), ctypes.byref(size)), ctypes.get_last_error()
    owner = ctypes.c_void_p.from_buffer(user)
    assert api.SetTokenInformation(token, 4, ctypes.byref(owner), ctypes.sizeof(owner)), ctypes.get_last_error()

own_files()
if len(sys.argv)>1:
    if sys.argv[1]=="enable":
        w.TRUST=w.TRUST/"approval-mode"
    phrase=secrets.token_hex(24).encode("ascii")
    writer.password=lambda: phrase
    if sys.argv[2]=="cut":
        def trace(frame,event,a):
            if (event=="line" and frame.f_code==writer.pc5.__code__ and
                Path(writer.__file__).read_text(encoding="utf8").splitlines()[frame.f_lineno-1].strip().startswith('exclusive(home/"operator.pub"')):
                os._exit(71)
            return trace
        sys.settrace(trace)
    writer.pc5("keygen",None)
    sys.exit(0)

def folder(p):
    p.mkdir()
    sp.run(["powershell.exe","-NoProfile","-Command",r"""
    $ErrorActionPreference='Stop'
    $me=[Security.Principal.WindowsIdentity]::GetCurrent().User
    $acl=[Security.AccessControl.DirectorySecurity]::new()
    $acl.SetOwner($me)
    $acl.SetAccessRuleProtection($true,$false)
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($me,'FullControl','ObjectInherit,ContainerInherit','None','Allow'))
    [IO.Directory]::SetAccessControl($env:TRIAL_DIR,$acl)
    $check=Get-Acl -LiteralPath $env:TRIAL_DIR
    if ($check.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $me.Value) {throw 'trial owner'}
    if (!$check.AreAccessRulesProtected -or $check.Access.Count -ne 1) {throw 'trial ACL'}
    """],check=True,env=dict(os.environ,TRIAL_DIR=str(p)))
    try:w.secure(p,owner_only=True)
    except ValueError:
        err=sp.run(["powershell.exe","-NoProfile","-NonInteractive","-Command",w.CHECK],
             env=dict(os.environ,SV_CHECK_PATH=str(p),SV_OWNER_ONLY="1"),capture_output=True).stderr
        print("TRIAL_CHECK",p.name,[s for s in ("parent owner","owner only","owner","ACL","NTFS","point","Get-Acl","SecurityDescriptor","denied") if s.encode() in err])
        raise

base=w.TRUST
assert not base.exists()
folder(base)
for mode in ("writer","enable"):
    root=base
    if mode=="enable":
        root=base/"approval-mode"
        folder(root)
    home=root/"writer-operator"
    folder(home)
    gen=[sys.executable,"-IB",__file__,mode]
    assert sp.run([*gen,"cut"]).returncode==71
    private=(home/"operator.pk8").read_bytes()
    assert [x.name for x in home.iterdir()]==["operator.pk8"]
    cmd=[sys.executable,"-IB",Path(__file__).with_name("archive-unused.py"),repo,mode,home,"S3-UNUSED-NO-PLAN-NO-PUBLICATION"]
    assert sp.run(cmd[:-1]+["USED"]).returncode==1
    assert sp.check_output(cmd).startswith(b"UNUSED_ARCHIVED")
    kept,=root.glob("writer-operator.unused-*")
    assert (kept/"operator.pk8").read_bytes()==private
    folder(home)
    sp.run([*gen,"new"],check=True)
    assert (home/"operator.pk8").read_bytes()!=private and (home/"operator.pub").is_file()
    assert sp.run(cmd).returncode==1
    print("WINDOWS_PRIVATE_CUT_RECOVERED",mode)
