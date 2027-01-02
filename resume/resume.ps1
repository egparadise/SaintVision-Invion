# Synthetic only. Dot-source before the 5-minute request in the same PowerShell 5.1 host.
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
if ((Get-FileHash -LiteralPath "$PSScriptRoot\common.ps1").Hash -ne 'B88ABE3B29E3339A9B7CE39A08EA188BCDA817E5B24B51328B26631C30821EB2'){throw 'library'}
. "$PSScriptRoot\common.ps1"
function Invoke-Isolation($card) {
 $global:LASTEXITCODE=0
 $none=@(& ([scriptblock]::Create((Get-Body 261 @{node=$card.node5;step='look';line='none'}))))
 if($LASTEXITCODE -ne 0 -or $none.Count -ne 1 -or $none[0] -cne 'PC5_OTHERS_NONE'){throw '261 거절'}
 Write-Host $none[0]
 if((Get-FileHash -LiteralPath $card.check).Hash -ne 'e5a1f1f20c7d14bc34bdea5c2745c10ded6e8117d300fc68a55f0edd12b3f623'){throw 'K1 지문'}
 $lines=@(& "$PSHOME\powershell.exe" -NoProfile -File $card.check)
 $rc=$LASTEXITCODE
 $lines|ForEach-Object {Write-Host $_}
 if($rc -ne 0 -or !$lines.Count -or $lines[-1] -cne 'AGENTS STOPPED. 켜진 에이전트와 동기화를 찾지 못했습니다'){throw 'K1 거절'}
}
function Invoke-Original($id,$values){
 # Do not capture the terminal, signer output or answers.
 $original=Get-Body $id $values
 $global:LASTEXITCODE=0
 & ([scriptblock]::Create($original))
 if($LASTEXITCODE -ne 0){throw "NB-$id 종료 오류"}
 Write-Host "NB-$id 종료 0"
}

function Read-Resume {
 if ([Console]::IsInputRedirected -or [Console]::KeyAvailable){throw 'pending input'}
 Write-Host '서명 결과와 종료 0을 직접 확인한 뒤 같은 운반을 재개하려면 Enter'
 $key=[Console]::ReadKey($true)
 if ($key.Key -ne [ConsoleKey]::Enter -or $key.Modifiers -ne 0 -or [Console]::KeyAvailable){throw 'not Enter'}
}
function Get-RoundHash($fields){
 $body=Get-Body '174' $fields
 return Get-Hex ([Text.Encoding]::UTF8.GetBytes($body))
}
function New-RoundState($slot,$fields){
 if ($slot -cnotmatch '\Anode[1-5]\z' -or $fields.without -cne '-' -or
    !(($fields.step -ceq 'first' -and $fields.batch -cmatch '\A[a-f0-9]{64}\z') -or
      ($fields.step -ceq "boot-$slot" -and $slot -cne 'node5' -and $fields.batch -ceq '-'))){throw 'step'}
 $copy=$fields.Clone()
 return @{phase='prepared';pid=$PID;runspace=[runspace]::DefaultRunspace.InstanceId;slot=$slot;fields=$copy;pin=(Get-RoundHash $copy)}
}
function Assert-RoundState($state,$until,$floor){
 if ($state.pid -ne $PID -or $state.runspace -ne [runspace]::DefaultRunspace.InstanceId -or
    (Get-RoundHash $state.fields) -cne $state.pin){throw 'round changed'}
 $left=($until-[DateTimeOffset]::UtcNow).TotalSeconds
 if ($left -le 0 -or $left -gt 300 -or $left -lt $floor){throw 'deadline'}
}
function Get-TrustRoot {Join-Path $HOME "SaintVisionIssuance"}
function Assert-Request($file,$pin){
 if ($pin -cnotmatch '\A[0-9a-f]{64}\z' -or (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ine $pin){throw 'request changed'}
}
function Invoke-CheckedRound($state,$card,$signedFields,$until,$file,$pin){
 if ($state.phase -cne 'prepared'){throw 'already attempted'}
 $state.phase='checking'
 try {
  $boot=$state.fields.step -cne 'first'
  $floor=if ($boot){60}else{120}
  $id=if ($boot){'235a'}else{'142b'}
  $fields=$signedFields.Clone()
  if ($fields.slot -cne $state.slot -or $fields.python -cne $state.fields.python){throw 'binding'}
  $trust=Get-TrustRoot
  $expected=if ($boot){Join-Path $trust "handover\boot-$pin\grant.json"}else{Join-Path $trust "first-$pin\request.json"}
  if ($file -cne $expected){throw 'path'}
  $answer=Join-Path (Split-Path -Parent $file) $(if ($boot){'grant.sig'}else{'response.json'})
  if (Test-Path -LiteralPath $answer){throw 'existing answer'}
  if ($boot){
   if ($fields.grant -cne 'relay' -or $fields.sha -cne $pin){throw 'grant'}
   Assert-Request $file $pin
  }elseif ($fields.request -cne $pin -or $pin -cnotmatch '\A[a-f0-9]{64}\z' -or
           $fields.batch -cne $state.fields.batch -or $fields.copy -cne $state.fields.copy){throw 'manual full digest'}
  $null=Get-Body $id $fields
  Assert-RoundState $state $until $floor
  # The caller must already have confirmed planned transport termination.
  Invoke-Isolation $card
  if ($boot){Assert-Request $file $pin}
  Assert-RoundState $state $until $floor
  if (Test-Path -LiteralPath $answer){throw 'existing answer'}
  $state.phase='signing'
  Invoke-Original $id $fields
  if (!(Test-Path -LiteralPath $answer -PathType Leaf)){throw 'no answer'}
  $answerPin=(Get-FileHash -LiteralPath $answer).Hash.ToLowerInvariant()
  $state.phase='signed'
  Assert-RoundState $state $until 0
  Read-Resume
  if ($state.phase -cne 'signed'){throw 'not signed'}
  Assert-Request $file $pin
  Assert-Request $answer $answerPin
  Assert-RoundState $state $until 0
  $state.phase='consumed'
  Invoke-Original '174' $state.fields
  Write-Host "운반 종료 0 · $($state.slot) · $($state.fields.step)"
 }finally{$state.phase='closed'}
}
