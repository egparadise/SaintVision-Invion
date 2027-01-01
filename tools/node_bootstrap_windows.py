"""Native PC5 trust checks. Never infer Windows permissions from POSIX mode bits."""
import os
from pathlib import Path
import subprocess

from node_transition_approval import require

TRUST = Path.home() / "SaintVisionIssuance"
CHECK = r"""
$ErrorActionPreference = 'Stop'
$target = $env:SV_CHECK_PATH
$base = $env:USERPROFILE
$me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$allowed = @($me, 'S-1-5-18', 'S-1-5-32-544')
$volume = [IO.DriveInfo]::new([IO.Path]::GetPathRoot($target))
if ($volume.DriveType -ne 'Fixed' -or $volume.DriveFormat -ne 'NTFS') { throw 'local NTFS required' }
while ($target) {
    $item = Get-Item -LiteralPath $target -Force
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'reparse point' }
    $acl = Get-Acl -LiteralPath $target
    $owner = $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value
    $private = $target -ne $base -and $target.StartsWith($base + '\',[StringComparison]::OrdinalIgnoreCase)
    if ($private -and $owner -ne $me) { throw 'owner' }
    if (!$private -and $owner -notin $allowed -and $owner -ne 'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464') { throw 'parent owner' }
    $dacl = [Security.AccessControl.RawSecurityDescriptor]::new($acl.Sddl).DiscretionaryAcl
    if ($null -eq $dacl) { throw 'null ACL' }
    foreach ($rule in $dacl) {
        if (([int]$rule.AceFlags) -band 8) { continue }
        if ($rule.AceType -eq 'AccessDenied') { continue }
        if ($rule.AceType -ne 'AccessAllowed') { throw 'unsupported ACL' }
        if ($env:SV_OWNER_ONLY -eq '1' -and $target -eq $env:SV_CHECK_PATH -and $rule.SecurityIdentifier.Value -ne $me) {
            throw 'owner only'
        }
        if ($rule.SecurityIdentifier.Value -notin $allowed) {
            # Parent directories may allow creating siblings, never deleting or replacing this path.
            if ($private -or ($rule.AccessMask -band 0x500D0040)) { throw 'untrusted ACL' }
        }
    }
    $target = [IO.Path]::GetDirectoryName($item.FullName)
}
"""


def secure(path, *, owner_only=False):
    require(os.name == "nt" and path.is_absolute() and path.is_relative_to(TRUST)
            and ".." not in path.parts and ":" not in str(path)[2:]
            and all(not p.endswith((" ", ".")) for p in path.parts), "private PC5 path required")
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-Command", CHECK],
                            env=dict(os.environ, SV_CHECK_PATH=str(path), SV_OWNER_ONLY=str(int(owner_only))), capture_output=True,
                            creationflags=subprocess.CREATE_NO_WINDOW, timeout=20)
    require(result.returncode == 0 and (path.is_dir() or path.stat().st_nlink == 1),
            "Windows owner, ACL, volume or link check failed")
    return path
