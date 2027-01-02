$ErrorActionPreference='Stop'
if($env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:GITHUB_ACTIONS -ne 'true' -or $PSVersionTable.PSVersion.ToString() -notlike '5.1.*'){throw 'disposable hosted Windows 5.1 only'}
$ownerId=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$id=[guid]::NewGuid().ToString('N')
$n="K1Trial-$id"
$base="\K1Trial-$id\"
$other="\K1TrialB-$id\"
$action=New-ScheduledTaskAction -Execute "$PSHOME\powershell.exe" -Argument '-NoProfile -Command exit'
$trigger=New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(15) -RepetitionInterval (New-TimeSpan -Minutes 15)
function New-Example($folder,$label,$when) {
 $null=Register-ScheduledTask -TaskPath $folder -TaskName $label -Action $action -Trigger $when
}
function Assert-Example($folder,$label,$on) {
 $item=Get-ScheduledTask -TaskPath $folder -TaskName $label
 if($item.Settings.Enabled -ne $on){throw "wrong state $label"}
}
function Test-Step($m,$folder,$label,$key,$want,$answer='auto'){
 if($answer -eq 'auto'){$answer="$m $folder$label"}
 function Read-Host {param($Prompt) return $answer}
 $failed=$null
 try{ & "$PSScriptRoot\TaskWindow.ps1" -OwnerSid $ownerId -Mode $m -Path $folder -Name $label -Receipt $key }
 catch{$failed=$_.Exception.Message}
 if($want -eq 'ok'){if($failed){throw $failed}}
 elseif(!$failed -or $failed -notmatch $want){throw "expected $want got $failed"}
 Write-Host "CASE PASS $m $want"
}
New-Example $base $n $trigger
New-Example $other $n $trigger
New-Example '\' "GoogleUpdaterTrial-$id" $trigger
New-Example $base "Late-$id" (New-ScheduledTaskTrigger -Once -At (Get-Date).AddHours(7))
$rid=[guid]::NewGuid().ToString('N')
Test-Step Hold '\Microsoft\Demo\' $n $rid 'invalid task identity'
Test-Step Hold $base 'SaintVision-test' $rid 'protected task'
Test-Step Hold $base $n 'bad' 'pattern|validate'
Test-Step Hold $base 'missing' $rid 'No MSFT|no matching|not exactly one'
function Test-DifferentOwner {
 $ownerId='unknown'
 Test-Step Hold $base $n $rid 'owner identity mismatch'
}
Test-DifferentOwner
function Test-DifferentTaskUser {
 function Get-ScheduledTask {
  param($TaskName,$TaskPath,$ErrorAction)
  $real=ScheduledTasks\Get-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath
  [pscustomobject]@{TaskName=$real.TaskName;TaskPath=$real.TaskPath;Principal=@{UserId='S-1-5-18';GroupId=$null}}
 }
 Test-Step Hold $base $n $rid 'different task user'
}
Test-DifferentTaskUser
Test-Step Hold $base $n $rid 'not confirmed' 'NO'
Test-Step Hold '\' "GoogleUpdaterTrial-$id" $rid 'not rejected'
Test-Step Hold $base "Late-$id" $rid 'not upcoming'
Test-Step Hold $base '*' $rid 'invalid task identity'
Assert-Example $base $n $true
Test-Step Hold $base $n $rid 'ok'
Assert-Example $base $n $false
Assert-Example $other $n $true
Test-Step Hold $base $n $rid 'pending hold'
Test-Step Restore $other $n $rid 'Unprotect|Data invalid|incorrect|invalid data'
Test-Step Restore $base $n $rid 'not confirmed' 'NO'
Assert-Example $base $n $false
& "$PSHOME\powershell.exe" -NoProfile -Command "& { function Read-Host { 'Restore $base$n' }; & '$PSScriptRoot\TaskWindow.ps1' -OwnerSid $ownerId -Mode Restore -Path '$base' -Name '$n' -Receipt '$rid' }"
$rc=$LASTEXITCODE
if($rc){throw 'fresh process restore'}
Assert-Example $base $n $true
Test-Step Restore $base $n $rid 'ok'
Test-Step Hold $base $n $rid 'CreateNew|already exists|already exist|Exception calling .Open'
Assert-Example $base $n $true
$rid2=[guid]::NewGuid().ToString('N')
Test-Step Hold $base $n $rid2 'ok'
Test-Step Restore $base $n $rid 'receipt already restored'
$changed=New-ScheduledTaskAction -Execute "$PSHOME\powershell.exe" -Argument '-NoProfile -Command exit 0'
$null=Set-ScheduledTask -TaskName $n -TaskPath $base -Action $changed
Test-Step Restore $base $n $rid2 'definition changed'
Assert-Example $base $n $false
$null=Set-ScheduledTask -TaskName $n -TaskPath $base -Action $action
Test-Step Restore $base $n $rid2 'ok'
Assert-Example $base $n $true
Assert-Example $other $n $true
$dir=Join-Path $env:LOCALAPPDATA 'SV-K1-Receipts'
function Next-Key { [guid]::NewGuid().ToString('N') }
function Test-FailedAttempt {
 $a=Next-Key
 $b=Next-Key
 $probeState=@{Reads=0}
 function Get-ScheduledTaskInfo {
  param($InputObject,$ErrorAction)
  $probeState.Reads++
  $r=ScheduledTasks\Get-ScheduledTaskInfo -InputObject $InputObject
  if($probeState.Reads -eq 2){return @{NextRunTime=$r.NextRunTime.AddMinutes(1)}}
  return $r
 }
 Test-Step Hold $base $n $a 'next run changed'
 Test-Step Hold $base $n $b 'ok'
 Test-Step Restore $base $n $a 'different or damaged'
 Assert-Example $base $n $false
 Test-Step Restore $base $n $b 'ok'
}
Test-FailedAttempt
function Test-Interrupt($point) {
 $taskName="$point-$id"
 New-Example $base $taskName $trigger
 $ticket=Next-Key
 $enableState=@{Calls=0}
 function Disable-ScheduledTask {
  param($InputObject,$ErrorAction)
  $null=ScheduledTasks\Disable-ScheduledTask -InputObject $InputObject
  if($point -eq 'off'){throw 'after disable'}
 }
 function Enable-ScheduledTask {
  param($InputObject,$ErrorAction)
  $enableState.Calls++
  $null=ScheduledTasks\Enable-ScheduledTask -InputObject $InputObject
  throw 'after enable'
 }
 if($point -eq 'off'){
  Test-Step Hold $base $taskName $ticket 'after disable'
  Test-Step Restore $base $taskName $ticket 'hold unconfirmed'
  Assert-Example $base $taskName $false
 }else{
  Test-Step Hold $base $taskName $ticket 'ok'
  Test-Step Restore $base $taskName $ticket 'after enable'
  Test-Step Restore $base $taskName $ticket 'restore unconfirmed'
  Assert-Example $base $taskName $true
  $null=ScheduledTasks\Disable-ScheduledTask -TaskPath $base -TaskName $taskName
  Test-Step Restore $base $taskName $ticket 'restore unconfirmed'
  Assert-Example $base $taskName $false
 }
 if($point -eq 'on' -and $enableState.Calls -ne 1){throw 'enable retried'}
 Test-Step Hold $base $taskName (Next-Key) 'pending hold'
}
Test-Interrupt off
Test-Interrupt on
$busy=Next-Key
function Test-Concurrent {
 function Read-Host {
  param($Prompt)
  Test-Step Hold $base $n (Next-Key) 'another process|being used|sharing violation'
  "Hold $base$n"
 }
 & "$PSScriptRoot\TaskWindow.ps1" -OwnerSid $ownerId -Mode Hold -Path $base -Name $n -Receipt $busy
}
Test-Concurrent
Test-Step Restore $base $n $busy 'ok'
function Test-Running {
 function Get-ScheduledTask {
  param($TaskName,$TaskPath,$ErrorAction)
  $t=ScheduledTasks\Get-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath
  $t | Add-Member -Force NoteProperty State 'Running'
  return $t
 }
 function Export-ScheduledTask {
  param($InputObject,$ErrorAction)
  ScheduledTasks\Export-ScheduledTask -TaskName $n -TaskPath $base
 }
 Test-Step Hold $base $n (Next-Key) 'not ready'
}
Test-Running
function Test-ChangedReceipt {
 $x=Next-Key
 Test-Step Hold $base $n $x 'ok'
 $slot=@(Get-ChildItem -LiteralPath $dir -Filter '*.active' | Where-Object { $_.LastWriteTime -ge (Get-Item -LiteralPath "$dir\$x.bin").LastWriteTime } | Sort-Object LastWriteTime -Descending)[0].FullName
 $original=[IO.File]::ReadAllBytes($slot)
 function Read-Host {
  param($Prompt)
  [IO.File]::WriteAllBytes($slot,[IO.File]::ReadAllBytes("$dir\$busy.done"))
  "Restore $base$n"
 }
 try{
  $msg=''
  try{ & "$PSScriptRoot\TaskWindow.ps1" -OwnerSid $ownerId -Mode Restore -Path $base -Name $n -Receipt $x }
  catch{$msg=$_.Exception.Message}
  if($msg -notmatch 'different or damaged'){throw "wrong active check $msg"}
  Assert-Example $base $n $false
 }finally{[IO.File]::WriteAllBytes($slot,$original)}
 Test-Step Restore $base $n $x 'ok'
}
Test-ChangedReceipt
foreach($suffix in 'bin','bin.done'){
 $target=if($suffix -eq 'bin'){$busy}else{$rid}
 $real="$dir\$target.$suffix"
 [IO.File]::Move($real,"$real.orig")
 $null=New-Item -ItemType SymbolicLink -Path $real -Target "$real.orig"
 Test-Step Restore $base $n $target 'receipt link'
}
[IO.Directory]::Move($dir,"$dir.orig")
$null=New-Item -ItemType Junction -Path $dir -Target "$dir.orig"
Test-Step Hold $base $n (Next-Key) 'receipt link'
Write-Host 'ONE TASK PASS'
