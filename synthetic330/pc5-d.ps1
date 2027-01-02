param(
 [Parameter(Mandatory=$true)][ValidateSet('prepare','backup','restore')][string]$Mode,
 [Parameter(Mandatory=$true)][ValidatePattern('^[a-z0-9][a-z0-9_-]{2,60}$')][string]$Job,
 [string]$ApprovalHash
)
$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
function Disk-Proof([string]$Letter) {
 $part=@(Get-Partition -DriveLetter $Letter)
 if($part.Count -ne 1 -or $part[0].Type -ne 'Basic'){throw 'Partition'}
 $disk=@(Get-Disk -Number $part[0].DiskNumber)
 $vol=@(Get-Volume -DriveLetter $Letter)
 if($disk.Count -ne 1 -or $vol.Count -ne 1 -or $vol[0].FileSystem -ne 'NTFS' -or $vol[0].DriveType -ne 'Fixed'){throw 'Volume'}
 $d=$disk[0]
 if($d.BusType -notin @('NVMe','SATA') -or !$d.UniqueId -or !$d.SerialNumber -or $d.IsOffline -or $d.IsReadOnly){throw 'Disk'}
 $match=@(Get-PhysicalDisk | Where-Object { $_.SerialNumber -and $_.SerialNumber.Trim() -eq $d.SerialNumber.Trim() })
 if($match.Count -ne 1 -or $match[0].BusType -ne $d.BusType -or $match[0].DeviceId -ne [string]$d.Number -or !$match[0].UniqueId){throw 'Physical'}
 $pool=@(foreach($group in @(Get-StoragePool | Where-Object { -not $_.IsPrimordial })){ $group | Get-PhysicalDisk | Where-Object { $_.UniqueId -eq $match[0].UniqueId } })
 if($pool.Count){throw 'Pool'}
 $d
}
function Check-Media {
 $c=Disk-Proof C
 $d=Disk-Proof D
 if($c.Number -eq $d.Number -or $c.UniqueId.Trim() -eq $d.UniqueId.Trim() -or $c.SerialNumber.Trim() -eq $d.SerialNumber.Trim()){throw 'Shared disk'}
}
function Check-PathTree([string]$Path) {
 $item=Get-Item -Force -LiteralPath $Path
 if($item.Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'Reparse'}
 $acl=Get-Acl -LiteralPath $Path
 $rules=@($acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]))
 if($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $sid.Value -or !$rules.Count -or @($rules|Where-Object {$_.IdentityReference.Value -ne $sid.Value}).Count){throw 'ACL'}
 if($item.PSIsContainer){Get-ChildItem -Force -LiteralPath $Path | ForEach-Object {Check-PathTree $_.FullName}}
 elseif($item.LinkType){throw 'Linked file'}
}
Check-Media
$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User
$local=[Environment]::GetFolderPath('LocalApplicationData')
if($local -notmatch '^C:\\Users\\[^\\]+\\AppData\\Local$'){throw 'Profile'}
for($p=Get-Item -LiteralPath $local; $null -ne $p; $p=$p.Parent){
 if($p.Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'Profile reparse'}
}
$keys=Join-Path $local 'SV-Cold-R7'
Check-PathTree $keys
if(!(Get-Acl -LiteralPath $keys).AreAccessRulesProtected){throw 'Key inheritance'}
$folder="D:\SV-Cipher-$Job"
if($Mode -eq 'prepare'){
 $acl=New-Object Security.AccessControl.DirectorySecurity
 $acl.SetOwner($sid)
 $acl.SetAccessRuleProtection($true,$false)
 $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($sid,'FullControl','ContainerInherit,ObjectInherit','None','Allow'))
 $null=New-Item -ItemType Directory -Path $folder
 Set-Acl -LiteralPath $folder -AclObject $acl
}
Check-PathTree $folder
if(!(Get-Acl -LiteralPath $folder).AreAccessRulesProtected){throw 'Cipher inheritance'}
if($Mode -eq 'prepare'){
 if(@(Get-ChildItem -Force -LiteralPath $folder).Count){throw 'Not empty'}
 Write-Host 'D_READY'
 return
}
if($ApprovalHash -cnotmatch '^[0-9a-f]{64}$' -or (Get-FileHash -LiteralPath "$folder\approval.json").Hash -ne $ApprovalHash){throw 'Approval'}
if(@(Get-CimInstance Win32_PageFileUsage).Count -or (Get-CimInstance Win32_ComputerSystem).AutomaticManagedPagefile){throw 'Paging'}
if((Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\Power').HibernateEnabled -ne 0){throw 'Hibernation'}
Check-Media
$py=(Get-Command py.exe -CommandType Application).Source
& $py -3.14 -IB -c "import sys;sys.exit(0 if sys.version_info[:2]==(3,14) else 2)"
if($LASTEXITCODE -ne 0){throw 'Python 3.14 required'}
if((Get-FileHash -LiteralPath "$PSScriptRoot\offline.py").Hash -ne 'c39a5b2feda01857cef4c5cbd0e4c8c2c882498825d8eb90e0d11d20d10b6bc8'){throw 'Tool'}
& $py -3.14 -IB "$PSScriptRoot\offline.py" $Mode $folder $keys $ApprovalHash
if($LASTEXITCODE -ne 0){throw 'Offline check incomplete'}
Check-Media
Check-PathTree $keys
Check-PathTree $folder
Write-Host 'D_CHECK_OK'
