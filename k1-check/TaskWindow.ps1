# Windows PowerShell 5.1. One exact task and one fresh receipt per hold.
[CmdletBinding()]
param(
 [Parameter(Mandatory)][ValidateSet('Hold','Restore')][string]$Mode,
 [Parameter(Mandatory)][string]$OwnerSid,
 [Parameter(Mandatory)][string]$Path,
 [Parameter(Mandatory)][string]$Name,
 [Parameter(Mandatory)][ValidatePattern('^[0-9a-f]{32}$')][string]$Receipt
)
$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
Add-Type -AssemblyName System.Security
if(!$Path.StartsWith('\') -or !$Path.EndsWith('\') -or $Path -like '\Microsoft\*' -or
   $Name.Contains('\') -or ($Path+$Name) -match '[/*?\[\]:\x00-\x1f]|\\\\|\\\.{1,2}(\\|$)' -or !$Name.Trim()){throw 'invalid task identity'}
$full=$Path+$Name
if($full -match '(?i)saintvision|\\sv[-_]|\\observer'){throw 'protected task'}
$ident=[Security.Principal.WindowsIdentity]::GetCurrent()
if(!([Security.Principal.WindowsPrincipal]$ident).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)){throw 'owner administrator console required'}
$me=$ident.User.Value
if($OwnerSid -cne $me){throw 'owner identity mismatch'}
function Assert-NoLink($location){
 $cursor=[IO.Path]::GetFullPath($location)
 while($cursor){
  if([IO.File]::GetAttributes($cursor) -band [IO.FileAttributes]::ReparsePoint){throw 'receipt link'}
  $parent=[IO.Directory]::GetParent($cursor)
  if(!$parent){break}
  $cursor=$parent.FullName
 }
}
function Assert-Private($location){
 Assert-NoLink $location
 $acl=Get-Acl -LiteralPath $location
 $rules=@($acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]))
 if($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $me -or !$acl.AreAccessRulesProtected -or
    $rules.Count -ne 1 -or $rules[0].IdentityReference.Value -ne $me -or $rules[0].AccessControlType -ne 'Allow' -or
    $rules[0].FileSystemRights -ne [Security.AccessControl.FileSystemRights]::FullControl){throw 'not private'}
}
function New-PrivateStream($location){
 $a=[Security.AccessControl.FileSecurity]::new()
 $a.SetSecurityDescriptorSddlForm("O:${me}D:P(A;;FA;;;$me)")
 return [IO.FileStream]::new($location,[IO.FileMode]::CreateNew,[Security.AccessControl.FileSystemRights]::FullControl,[IO.FileShare]::None,4096,[IO.FileOptions]::WriteThrough,$a)
}

$homeDir=Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'SV-K1-Receipts'
$record=Join-Path $homeDir ($Receipt+'.bin')
$entropy=[Text.Encoding]::UTF8.GetBytes("K1/1|$env:COMPUTERNAME|$Receipt|$full")
function Read-OneTask {
 $found=@(Get-ScheduledTask -TaskPath $Path -TaskName $Name -ErrorAction Stop)
 if($found.Count -ne 1 -or $found[0].TaskName -cne $Name -or $found[0].TaskPath -cne $Path){throw 'not exactly one'}
 $t=$found[0]
 $runAs=[string]$t.Principal.UserId
 if(!$runAs -or $t.Principal.GroupId){throw 'unknown task user'}
 if($runAs -notmatch '^S-1-'){
  $runAs=[Security.Principal.NTAccount]::new($runAs).Translate([Security.Principal.SecurityIdentifier]).Value
 }
 if($runAs -cne $me){throw 'different task user'}
 $xmlText=Export-ScheduledTask -InputObject $t -ErrorAction Stop
 $settings=[Xml.XmlReaderSettings]::new()
 $settings.DtdProcessing='Prohibit'
 $settings.XmlResolver=$null
 $doc=[Xml.XmlDocument]::new()
 $doc.XmlResolver=$null
 $reader=[Xml.XmlReader]::Create([IO.StringReader]::new($xmlText),$settings)
 try{$doc.Load($reader)}finally{$reader.Dispose()}
 if($xmlText -match '(?i)saintvision|sv-observer'){throw 'protected task'}
 $flag=@($doc.SelectNodes("/*[local-name()='Task']/*[local-name()='Settings']/*[local-name()='Enabled']"))
 if($flag.Count -ne 1 -or $flag[0].InnerText -cnotin 'true','false'){throw 'unknown enabled state'}
 $on=$flag[0].InnerText -ceq 'true'
 if($on -ne [bool]$t.Settings.Enabled -or (!$on -and $t.State -ne 'Disabled')){throw 'task state changed'}
 $flag[0].InnerText='true'
 [pscustomobject]@{Task=$t;On=$on;Definition=$doc.OuterXml;Raw=$xmlText}
}
function Assert-BlockedTask($item) {
 if(!$item.On -or $item.Task.State -ne 'Ready'){throw 'not ready'}
 $at=(Get-ScheduledTaskInfo -InputObject $item.Task -ErrorAction Stop).NextRunTime
 if(!$at -or $at -le (Get-Date) -or $at -gt (Get-Date).AddHours(4)){throw 'not upcoming'}
 $file=Join-Path $PSScriptRoot 'Test-AgentsStopped.ps1'
 if((Get-FileHash -LiteralPath $file).Hash -ne 'e5a1f1f20c7d14bc34bdea5c2745c10ded6e8117d300fc68a55f0edd12b3f623'){throw 'K1 hash'}
 $bytes=[IO.File]::ReadAllBytes($file)
 $hash=[BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash($bytes)).Replace('-','')
 if($hash -ne 'e5a1f1f20c7d14bc34bdea5c2745c10ded6e8117d300fc68a55f0edd12b3f623'){throw 'K1 changed'}
 $source=[Text.Encoding]::UTF8.GetString($bytes,3,$bytes.Length-3)
 . ([scriptblock]::Create($source.Substring(0,$source.IndexOf('if ($SelfTest)'))))
 $one=[pscustomobject]@{Name=$full;State='Ready';Soon=$true}
 $verdict=Get-Verdict @{Processes=@();Tasks=@($one);Containers=@();Ssh=@()}
 if($verdict.Code -ne 1 -or $verdict.Fail.Count -ne 1){throw 'not rejected by K1'}
 return $at
}
function Confirm-TaskChoice {
 Write-Host "$Mode $full $Receipt"
 if((Read-Host '소유자 승낙과 정책 확인 후 위 동작과 전체 경로 입력') -cne "$Mode $full"){throw 'not confirmed'}
}
$hashKey=[BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::UTF8.GetBytes($full.ToUpperInvariant()))).Replace('-','')
$active=Join-Path $homeDir ($hashKey+'.active')
function Write-Stage($dest,$stage){
 $temp=Join-Path $homeDir ([guid]::NewGuid().ToString('N')+'.tmp')
 $data=[Security.Cryptography.ProtectedData]::Protect([Text.Encoding]::UTF8.GetBytes("$Receipt/$stage"),$entropy,'CurrentUser')
 $stream=New-PrivateStream $temp
 try{$stream.Write($data,0,$data.Length)
     $stream.Flush($true)}finally{$stream.Dispose()}
 [IO.File]::Move($temp,$dest)
}
function Test-Stage($dest,$stage){
 if(!(Test-Path -LiteralPath $dest -ErrorAction Stop)){return $false}
 Assert-Private $dest
 if((Get-Item -LiteralPath $dest -Force).Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'state link'}
 try{$v=[Security.Cryptography.ProtectedData]::Unprotect([IO.File]::ReadAllBytes($dest),$entropy,'CurrentUser')}
 catch{throw 'different or damaged transaction'}
 if([Text.Encoding]::UTF8.GetString($v) -cne "$Receipt/$stage"){throw 'stage mismatch'}
 return $true
}
function Assert-Current {
 if(!(Test-Stage $active 'active') -or (Test-Stage "$record.done" 'done')){throw 'not the active hold'}
}
Assert-NoLink ([IO.Path]::GetDirectoryName($homeDir))
if($Mode -eq 'Hold' -and ![IO.Directory]::Exists($homeDir)){
 $folderAcl=[Security.AccessControl.DirectorySecurity]::new()
 $folderAcl.SetSecurityDescriptorSddlForm("O:${me}D:P(A;OICI;FA;;;$me)")
 [void][IO.Directory]::CreateDirectory($homeDir,$folderAcl)
}
Assert-Private $homeDir
if((Get-Item -LiteralPath $homeDir -Force).Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'receipt link'}
if(![IO.File]::Exists("$active.lock")){(New-PrivateStream "$active.lock").Dispose()}
Assert-Private "$active.lock"
$lock=[IO.File]::Open("$active.lock",'Open','ReadWrite','None')
try{
if($Mode -eq 'Hold' -and (Test-Path -LiteralPath $active -ErrorAction Stop)){throw 'pending hold'}
if($Mode -eq 'Hold'){
 $item=Read-OneTask
 $when=Assert-BlockedTask $item
 Write-Host "Ready $when"
 Confirm-TaskChoice
 [void][IO.Directory]::CreateDirectory($homeDir)
 if((Get-Item -LiteralPath $homeDir -Force).Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'receipt link'}
 $payload=@{Path=$Path;Name=$Name;Enabled=$true;State='Ready';Next=$when.ToString('o');Xml=$item.Raw;Definition=$item.Definition;Time=[datetime]::UtcNow.ToString('o')} | ConvertTo-Json -Compress
 $sealed=[Security.Cryptography.ProtectedData]::Protect([Text.Encoding]::UTF8.GetBytes($payload),$entropy,'CurrentUser')
 $f=New-PrivateStream $record
 try{$f.Write($sealed,0,$sealed.Length)
     $f.Flush($true)}finally{$f.Dispose()}
}
if(((Get-Item -LiteralPath $homeDir -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) -or
   ((Get-Item -LiteralPath $record -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)){throw 'receipt link'}
Assert-Private $record
$plain=[Security.Cryptography.ProtectedData]::Unprotect([IO.File]::ReadAllBytes($record),$entropy,'CurrentUser')
$saved=[Text.Encoding]::UTF8.GetString($plain) | ConvertFrom-Json
if($saved.Path -cne $Path -or $saved.Name -cne $Name -or !$saved.Enabled -or $saved.State -ne 'Ready'){throw 'receipt mismatch'}
function Get-RecordedTask {
 $current=Read-OneTask
 if(!$current.Definition.Equals($saved.Definition,[StringComparison]::Ordinal)){throw 'definition changed'}
 return $current
}
$current=Get-RecordedTask
if($Mode -eq 'Hold'){
 $again=Assert-BlockedTask $current
 $current=Get-RecordedTask
 if(!$current.On -or $current.Task.State -ne 'Ready'){throw 'not ready'}
 if($again.ToString('o') -cne $saved.Next){throw 'next run changed'}
 Write-Stage $active 'active'
 Assert-Current
 $null=Disable-ScheduledTask -InputObject $current.Task -ErrorAction Stop
 if((Get-RecordedTask).On){throw 'hold unverified'}
 Write-Stage "$record.held" 'held'
 Write-Host "HELD $full $Receipt"
}else{
 if(Test-Stage "$record.done" 'done'){
  if(!$current.On){throw 'receipt already restored'}
  if(Test-Path -LiteralPath $active -ErrorAction Stop){
   if(!(Test-Stage $active 'active')){throw 'not current'}
   [IO.File]::Move($active,"$record.closed")
  }
  Write-Host "RESTORED $full $Receipt"
  return
 }
 Assert-Current
 if(!(Test-Stage "$record.held" 'held')){throw 'hold unconfirmed - manual review required'}
 if(Test-Stage "$record.enabling" 'enabling'){throw 'restore unconfirmed - manual review required'}
 if($current.On){throw 'externally enabled or incomplete restore - manual review required'}
 if(!$current.On){
  Confirm-TaskChoice
  $current=Get-RecordedTask
  Assert-Current
  if(!(Test-Stage "$record.held" 'held') -or $current.On){throw 'hold changed'}
  Write-Stage "$record.enabling" 'enabling'
  Assert-Current
  $null=Enable-ScheduledTask -InputObject $current.Task -ErrorAction Stop
 }
 $after=Get-RecordedTask
 if(!$after.On){throw 'restore unverified'}
 Assert-Current
 Write-Stage "$record.done" 'done'
 [IO.File]::Move($active,"$record.closed")
 Write-Host "RESTORED $full $Receipt"
}
}finally{$lock.Dispose()}
