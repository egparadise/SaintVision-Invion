# No real tool, account, prompt, credentials or network.
if ($PSVersionTable.PSVersion.Major -ne 5 -or $PSVersionTable.PSVersion.Minor -ne 1){throw '5.1 only'}
. "$PSScriptRoot\resume.ps1"
function Get-TrustRoot {return $script:temp}
function Invoke-Isolation($card){
 $script:events+='K'
 if($scenario -eq 'k1'){throw 'K1 refused'}
 if($scenario -eq 'changed' -and $boot){[IO.File]::WriteAllText($file,'changed')}
}
function Read-Resume {
 $script:events+='E'
 if($scenario -eq 'enter'){throw 'not Enter'}
 if($scenario -eq 'changed' -and !$boot){[IO.File]::WriteAllText($file,'changed')}
 if($scenario -eq 'answer'){[IO.File]::WriteAllText($answer,'changed')}
 if($scenario -eq 'round'){$state.fields.copy='C:\other'}
}
function Invoke-Original($id,$values){
 $null=Get-Body $id $values
 if($id -eq '174'){
  if($script:events -cne 'KSE' -or $state.phase -ne 'consumed'){throw 'premature'}
  $script:events+='R'
  if($scenario -eq 'lost'){throw 'delivery unknown'}
  return
 }
 $script:events+='S'
 if($scenario -eq 'sign'){throw 'sign failed'}
 if($scenario -eq 'nested'){
  try {Invoke-CheckedRound $state @{} $values $until $file $pin;throw 'nested accepted'}
  catch {if($_.Exception.Message -ne 'already attempted'){throw}}
 }
 if(!$boot){[IO.File]::WriteAllBytes($file,$bytes)}
 if($scenario -ne 'missing'){[IO.File]::WriteAllText($answer,'synthetic response')}
}
foreach($mode in 'first','boot-node2'){
 $boot=$mode -ne 'first'
 foreach($scenario in 'ok','changed','deadline','k1','nested','sign','round','existing','missing','answer','enter','lost'){
  $script:temp=Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString())
  $script:events=''
  $bytes=[Text.Encoding]::ASCII.GetBytes('synthetic request')
  $pin=Get-Hex $bytes
  $batch=if($boot){'-'}else{'a'*64}
  $inputs=@{python='C:\trial\python.exe';copy='C:\trial';step=$mode;batch=$batch;without='-'}
  $state=New-RoundState node2 $inputs
  $fields=@{python=$inputs.python;slot='node2'}
  if($boot){
   $fields+=@{grant='relay';sha=$pin;repo='C:\trial';tool='C:\trial\boot_sign.py';tenant=[guid]::NewGuid().ToString();epoch=[guid]::NewGuid().ToString();node=('nod_'+'1'*26);container=('b'*64)}
   $file=Join-Path $temp "handover\boot-$pin\grant.json"
  }else{
   $fields+=@{request=$pin;batch=$batch;copy=$inputs.copy}
   $file=Join-Path $temp "first-$pin\request.json"
  }
  $null=[IO.Directory]::CreateDirectory((Split-Path -Parent $file))
  if($boot){[IO.File]::WriteAllBytes($file,$bytes)}
  $answer=Join-Path (Split-Path -Parent $file) $(if ($boot){'grant.sig'}else{'response.json'})
  if($scenario -eq 'existing'){[IO.File]::WriteAllText($answer,'old')}
  $until=[DateTimeOffset]::UtcNow.AddSeconds($(if($scenario -eq 'deadline'){if($boot){59}else{119}}else{290}))
  $watch=[Diagnostics.Stopwatch]::StartNew()
  $reason=''
  try {Invoke-CheckedRound $state @{} $fields $until $file $pin}
  catch {$reason=$_.Exception.Message}
  $watch.Stop()
  $wanted=@{ok='';nested='';deadline='deadline';changed='request changed';k1='K1 refused';round='round changed';sign='sign failed';lost='delivery unknown';existing='existing answer';answer='request changed';missing='no answer';enter='not Enter'}
  if($reason -cne $wanted[$scenario]){throw "$mode $scenario $reason $events"}
  $prior=$events
  try {Invoke-CheckedRound $state @{} $fields $until $file $pin;throw 'replayed'}
  catch {if($_.Exception.Message -ne 'already attempted'){throw}}
  if($events -cne $prior -or (($scenario -in 'ok','nested','lost') -ne ($events -ceq 'KSER'))){throw 'bad dispatch'}
  Write-Output "RESUME $mode $scenario $events $($watch.Elapsed.TotalMilliseconds) ms"
 }
}
Write-Output 'RESUME PS51 PASS 24'
