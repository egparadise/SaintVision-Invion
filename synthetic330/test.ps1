$ErrorActionPreference='Stop'
$ast=[System.Management.Automation.Language.Parser]::ParseFile((Resolve-Path ./pc5-d.ps1),[ref]$null,[ref]$null)
foreach ($node in $ast.FindAll({param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst]},$true)) {
 . ([scriptblock]::Create($node.Extent.Text))
}
function Get-Partition($DriveLetter){[pscustomobject]@{DiskNumber=if($DriveLetter -eq 'C'){1}else{0};Type='Basic'}}
function Get-Volume($DriveLetter){[pscustomobject]@{DriveType='Fixed';FileSystem='NTFS'}}
function Get-Disk($Number){[pscustomobject]@{Number=$Number;SerialNumber="serial$Number";UniqueId="id$Number";BusType='SATA';IsOffline=$false;IsReadOnly=$false}}
function Get-PhysicalDisk {0,1|ForEach-Object {[pscustomobject]@{DeviceId="$_";UniqueId="id$_";SerialNumber="serial$_";BusType='SATA'}}}
function Get-StoragePool($IsPrimordial){}
function Assert-Stop([scriptblock]$action){try{& $action}catch{return};throw 'Expected refusal'}
Check-Media
function Get-Partition($DriveLetter){[pscustomobject]@{DiskNumber=1;Type='Basic'}}
Assert-Stop {Check-Media}
function Get-Partition($DriveLetter){throw 'Unavailable'}
Assert-Stop {Check-Media}
$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User
$dir=New-Item -ItemType Directory -Path "$env:RUNNER_TEMP\acl-sample"
Assert-Stop {Check-PathTree $dir.FullName}
$acl=New-Object Security.AccessControl.DirectorySecurity
$acl.SetAccessRuleProtection($true,$false)
$acl.SetOwner($sid)
$acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($sid,'FullControl','ContainerInherit,ObjectInherit','None','Allow'))
$dir.SetAccessControl($acl)
$actual=Get-Acl -LiteralPath $dir.FullName
Write-Output @($actual.GetOwner([Security.Principal.SecurityIdentifier]).Value -eq $sid.Value)
foreach($a in $actual.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])){ Write-Output ($a.IdentityReference.Value -eq $sid.Value) }
'DIRECTORY_CHECK'
Check-PathTree $dir.FullName
$f=New-Item -ItemType File -Path "$dir\test"
$fileAcl=Get-Acl -LiteralPath $f.FullName
$fileAcl.SetOwner($sid)
$f.SetAccessControl($fileAcl)
'FILE_CHECK'
Check-PathTree $dir.FullName
$null=New-Item -ItemType HardLink -Path "$dir\second" -Target $f.FullName
Assert-Stop {Check-PathTree $dir.FullName}
'MEDIA_ACL_OK'
