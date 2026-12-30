param([string]$Directory,[string]$ReaderSid)
$ErrorActionPreference='Stop'
if($ReaderSid -notmatch '^S-1-5-(21|80)-[0-9-]+$'){throw 'reader identity'}
$acl=Get-Acl -LiteralPath $Directory
$admins='S-1-5-32-544'
$system='S-1-5-18'
if(!$acl.AreAccessRulesProtected -or $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -notin $admins,$system){throw 'directory owner or inheritance'}
$seen=@()
foreach($r in $acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])){
    $id=$r.IdentityReference.Value
    if($r.AccessControlType -ne 'Allow' -or $id -notin $admins,$system,$ReaderSid){throw 'unexpected ACL'}
    $readMask=[int][Security.AccessControl.FileSystemRights]::ReadAndExecute -bor [int][Security.AccessControl.FileSystemRights]::Synchronize
    if($id -eq $ReaderSid -and (([int]$r.FileSystemRights -band (-bnot $readMask)) -ne 0)){throw 'reader write access'}
    if(($r.InheritanceFlags -band [Security.AccessControl.InheritanceFlags]::ObjectInherit) -and $r.PropagationFlags -eq 'None'){$seen+=$id}
}
if($ReaderSid -notin $seen -or $admins -notin $seen -or $system -notin $seen){throw 'file inheritance'}

