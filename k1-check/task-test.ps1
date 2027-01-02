$ErrorActionPreference='Stop'
if($env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:GITHUB_ACTIONS -ne 'true' -or $PSVersionTable.PSVersion.ToString() -notlike '5.1.*'){throw 'disposable hosted Windows 5.1 only'}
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
 try{ & "$PSScriptRoot\TaskWindow.ps1" -Mode $m -Path $folder -Name $label -Receipt $key }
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
Test-Step Hold $base $n $rid 'not confirmed' 'NO'
Test-Step Hold '\' "GoogleUpdaterTrial-$id" $rid 'not rejected'
Test-Step Hold $base "Late-$id" $rid 'not upcoming'
Test-Step Hold $base '*' $rid 'invalid task identity'
Assert-Example $base $n $true
Test-Step Hold $base $n $rid 'ok'
Assert-Example $base $n $false
Assert-Example $other $n $true
Test-Step Hold $base $n $rid 'not ready'
Test-Step Restore $other $n $rid 'Unprotect|Data invalid|incorrect|invalid data'
Test-Step Restore $base $n $rid 'not confirmed' 'NO'
Assert-Example $base $n $false
& "$PSHOME\powershell.exe" -NoProfile -Command "& { function Read-Host { 'Restore $base$n' }; & '$PSScriptRoot\TaskWindow.ps1' -Mode Restore -Path '$base' -Name '$n' -Receipt '$rid' }"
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
Write-Host 'ONE TASK PASS'
