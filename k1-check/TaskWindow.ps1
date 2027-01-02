# Windows PowerShell 5.1. One exact task and one fresh receipt per hold.
[CmdletBinding()]
param(
 [Parameter(Mandatory)][ValidateSet('Hold','Restore')][string]$Mode,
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
$homeDir=Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'SV-K1-Receipts'
$record=Join-Path $homeDir ($Receipt+'.bin')
$entropy=[Text.Encoding]::UTF8.GetBytes("K1/1|$env:COMPUTERNAME|$Receipt|$full")
function Read-OneTask {
 $found=@(Get-ScheduledTask -TaskPath $Path -TaskName $Name -ErrorAction Stop)
 if($found.Count -ne 1 -or $found[0].TaskName -cne $Name -or $found[0].TaskPath -cne $Path){throw 'not exactly one'}
 $t=$found[0]
 $xmlText=Export-ScheduledTask -InputObject $t -ErrorAction Stop
 $doc=[xml]$xmlText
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
if($Mode -eq 'Hold'){
 $item=Read-OneTask
 $when=Assert-BlockedTask $item
 Write-Host "Ready $when"
 Confirm-TaskChoice
 [void][IO.Directory]::CreateDirectory($homeDir)
 if((Get-Item -LiteralPath $homeDir -Force).Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'receipt link'}
 $payload=@{Path=$Path;Name=$Name;Enabled=$true;State='Ready';Next=$when.ToString('o');Xml=$item.Raw;Definition=$item.Definition;Time=[datetime]::UtcNow.ToString('o')} | ConvertTo-Json -Compress
 $sealed=[Security.Cryptography.ProtectedData]::Protect([Text.Encoding]::UTF8.GetBytes($payload),$entropy,'CurrentUser')
 $f=[IO.File]::Open($record,'CreateNew','Write','None')
 try{$f.Write($sealed,0,$sealed.Length)
     $f.Flush($true)}finally{$f.Dispose()}
}
if(((Get-Item -LiteralPath $homeDir -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) -or
   ((Get-Item -LiteralPath $record -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)){throw 'receipt link'}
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
 $null=Disable-ScheduledTask -InputObject $current.Task -ErrorAction Stop
 if((Get-RecordedTask).On){throw 'hold unverified'}
 Write-Host "HELD $full $Receipt"
}else{
 $done=$record+'.restored'
 if([IO.File]::Exists($done) -and !$current.On){throw 'receipt already restored'}
 if(!$current.On){
  Confirm-TaskChoice
  $current=Get-RecordedTask
  if(!$current.On){$null=Enable-ScheduledTask -InputObject $current.Task -ErrorAction Stop}
 }
 $after=Get-RecordedTask
 if(!$after.On){throw 'restore unverified'}
 if(![IO.File]::Exists($done)){
  $marker=[IO.File]::Open($done,'CreateNew','Write','None')
  $marker.Dispose()
 }
 Write-Host "RESTORED $full $Receipt"
}
