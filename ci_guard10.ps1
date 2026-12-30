$ErrorActionPreference='Stop'
if($env:GITHUB_ACTIONS -ne 'true'){throw 'Runner only'}
. "$PSScriptRoot\publication.ps1"
$d=(New-Item -ItemType Directory (Join-Path $env:TEMP ([guid]::NewGuid()))).FullName
$exe="$d\svc.exe"
Add-Type -ReferencedAssemblies System.ServiceProcess -OutputAssembly $exe -OutputType ConsoleApplication -TypeDefinition @'
using System.ServiceProcess;
class Demo:ServiceBase{public static void Main(string[] a){Run(new Demo{ServiceName=a[0]});}}
'@
$s=@{backend='FixtureBackend';gateway='FixtureGateway';allow='FixtureAllow';isolation='FixtureBlock';generation='demo';lock="$d\lock";journal="$d\journal";owner_alert="$d\alert.ps1";recovery_probe="$d\audit.ps1"}
foreach($k in 'backend','gateway'){$n=$s[$k];New-Service -Name $n -BinaryPathName ('"'+$exe+'" '+$n) -StartupType Manual|Out-Null;Start-Service $n}
foreach($k in 'isolation','allow'){$act=if($k -eq 'allow'){'Allow'}else{'Block'};New-NetFirewallRule -Name $s[$k] -DisplayName $s[$k] -Direction Inbound -Action $act -LocalPort 45500 -Protocol TCP|Out-Null}
'param($generation,$reason);Add-Content "$PSScriptRoot\alerts" $reason;exit 0'|Set-Content $s.owner_alert
'param($generation,$nonce);@{generation=$generation;nonce=$nonce;allThreeAccountLedgersUnchanged=!(Test-Path "$PSScriptRoot\dirty");completeSincePublication=$true;freezeConfigurationVerified=$true;ownerApproved=$true}|ConvertTo-Json -Compress;exit 0'|Set-Content $s.recovery_probe
$s.target_inventory_probe="$d/current.ps1"
$s.target_inventory_config="$d/current.json"
'{}'|Set-Content $s.target_inventory_config
'param($Config,[switch]$CurrentOnly);if(Test-Path "$PSScriptRoot/target-unknown"){exit 2};@{transaction="demo";currentIngressBlocked=$true;currentLaunchersFenced=$true;currentContainersFenced=$true}|ConvertTo-Json -Compress;exit 0'|Set-Content $s.target_inventory_probe
$s.target_inventory_probe_hash=(Get-FileHash $s.target_inventory_probe).Hash
$s.target_inventory_config_hash=(Get-FileHash $s.target_inventory_config).Hash
$s.owner_alert_hash=(Get-FileHash $s.owner_alert).Hash
$s.recovery_probe_hash=(Get-FileHash $s.recovery_probe).Hash
function ssh.exe{if($args[-1] -eq "abandon" -and $global:wstate -eq "closed"){$global:LASTEXITCODE=0;"CUTOVER_PHASE publish_failed";return};if($args[-1] -eq "reconcile" -and $global:wstate -eq "closed"){$global:LASTEXITCODE=0;"CUTOVER_PHASE published";return};if($global:wstate -eq 'unknown'){$global:LASTEXITCODE=255;return};$global:LASTEXITCODE=0;"CUTOVER_WATCH $global:wstate"}
Write-PublicationEvent $s.journal published demo
$global:wstate='unknown'
1..6|ForEach-Object {Test-PublicationGuard $s}
if(@(Get-Content "$d\alerts").Count -ne 6 -or (Get-Service $s.gateway).Status -ne 'Running'){throw 'Missing repeated warning or login interrupted'}
$global:wstate='closed';Test-PublicationGuard $s
$global:wstate='active';Test-PublicationGuard $s
if((Get-Service $s.gateway).Status -ne 'Stopped'){throw 'Conflict not fenced'}
$s|ConvertTo-Json|Set-Content "$d\state.json"
'param($module,$state);. $module;function ssh.exe{$global:LASTEXITCODE=0;"CUTOVER_WATCH closed"};Test-PublicationGuard (Get-Content -Raw $state|ConvertFrom-Json)'|Set-Content "$d\restart.ps1"
& powershell.exe -NoProfile -NonInteractive -File "$d\restart.ps1" "$PSScriptRoot\publication.ps1" "$d\state.json"
if($LASTEXITCODE){throw 'New guard process failed'}
$global:wstate="closed"
if((Get-Service $s.gateway).Status -ne 'Stopped'){throw 'Lost durable fence'}
New-Item "$d\dirty"|Out-Null
try{Resume-Publication $s;throw 'Bad reopen'}catch{if($_.Exception.Message -eq 'Bad reopen'){throw}}
Remove-Item -LiteralPath "$d\dirty"
Resume-Publication $s
if((Get-Service $s.gateway).Status -ne 'Running' -or (Get-Content $s.journal -Tail 1|ConvertFrom-Json).state -ne 'published'){throw 'Failed reopen'}
$s.journal=Join-Path $d 'abandoned.jsonl'
Write-PublicationEvent $s.journal attempting demo
Stop-UnopenedPublication $s
Stop-UnopenedPublication $s
if(@(Get-Content $s.journal).Count -ne 2 -or (Get-Service $s.gateway).Status -ne 'Stopped'){throw 'Pre-opening abort failed'}
Write-PublicationEvent $s.journal opening demo
$denied=$false
try{Stop-UnopenedPublication $s}catch{$denied=$true}
if(!$denied){throw 'Abort accepted exposure'}
'R12_PREOPEN_ABORT_IDEMPOTENT_PASS'
foreach($history in 'attempting','attempting,opening,failed','attempting,opening,failed-noeol','attempting,opening,failed-cr','published,fencing,torn','attempting,torn','attempting,opening,nul','attempting,failed,torn'){
    $s.journal=Join-Path $d ('case-'+[guid]::NewGuid())
    foreach($state in $history.Split(',')){
        if($state -eq 'torn'){[IO.File]::AppendAllText($s.journal,'{"generation":')}
        elseif($state -in 'failed-cr','failed-noeol'){
            Write-PublicationEvent $s.journal failed demo
            $drop=if($state -eq 'failed-cr'){1}else{2}
            $stream=[IO.File]::Open($s.journal,'Open','Write','None')
            try{$stream.SetLength($stream.Length-$drop)}finally{$stream.Dispose()}
        }
        elseif($state -eq 'nul'){$f=[IO.File]::Open($s.journal,'Append','Write','Read');try{$f.WriteByte(0);$f.Flush($true)}finally{$f.Dispose()}}
        else{Write-PublicationEvent $s.journal $state demo}
    }
    $prefix=[Convert]::ToBase64String([IO.File]::ReadAllBytes($s.journal))
    $global:wstate='closed'
    New-Item "$d/target-unknown"|Out-Null
    $blocked=$false
    try{Resume-Publication $s}catch{$blocked=$true}
    Remove-Item -LiteralPath "$d/target-unknown"
    if(!$blocked -or (Get-Service $s.gateway).Status -ne 'Stopped'){throw 'Unknown target reopened'}
    if($history -match 'torn|nul'){
        $saved=@(Get-ChildItem -LiteralPath $d -File | Where-Object {$_.FullName.StartsWith($s.journal+'.torn-tail-r13-')})
        if($saved.Count -ne 1 -or [Convert]::ToBase64String([IO.File]::ReadAllBytes($saved[0].FullName)) -cne $prefix){throw 'Torn original not preserved'}
        Test-PublicationGuard $s
        if((Get-Service $s.gateway).Status -ne 'Stopped'){throw 'Guard reopened repair marker'}
    }
    $global:wstate='unknown'
    $denied=$false
    try{Resume-Publication $s}catch{$denied=$true}
    if(!$denied -or (Get-Service $s.gateway).Status -ne 'Stopped'){throw 'Unknown source reopened'}
    $global:wstate='closed'
    Resume-Publication $s
    $before=[Convert]::FromBase64String($prefix)
    $after=[IO.File]::ReadAllBytes($s.journal)
    if([Convert]::ToBase64String($after,0,$before.Length) -ne $prefix -or
       (Get-Service $s.gateway).Status -ne 'Running' -or (Get-Content $s.journal -Tail 1|ConvertFrom-Json).state -ne 'published'){throw 'Incident recovery failed'}
    $records=@(Read-RecoveryEvent $s -All)
    if($records[-1].state -ne 'published' -or $records[0].state -ne $history.Split(',')[0]){throw 'Normal-write reader lost the recovered history'}
    Write-Output "R12_RECOVERY $history PASS"
}
'TRANSIENT_LONG_LOSS_RESTART_FENCE_AND_AUDITED_REOPEN_PASS'

. "$PSScriptRoot\normal-stage.ps1"
$root="$env:ProgramFiles\SaintVisionIdPGateway"
New-Item -ItemType Directory -Force $root|Out-Null
$s.active_config="$root\Caddyfile"
$s.normal_candidate="$d\normal"
$s.caddy="$d\validate.ps1"
$s.normal_probe="$d\daily.ps1"
'freeze'|Set-Content $s.active_config
'normal'|Set-Content $s.normal_candidate
'exit 0'|Set-Content $s.caddy
'param($generation,$nonce,[switch]$VerifyListening);@{generation=$generation;nonce=$nonce;step12Closed=$true;latestRestoreVerified=$true;ownerAcceptedLoss=$true;normalRouteReviewed=$true;clockVerified=$true;healthy=$true}|ConvertTo-Json -Compress;exit 0'|Set-Content $s.normal_probe
foreach($k in 'active_config','normal_candidate','normal_probe','caddy'){$s[$k+'_hash']=(Get-FileHash $s[$k]).Hash}
try{Open-NormalWrites $s;throw 'Early open'}catch{if($_.Exception.Message -eq 'Early open'){throw}}
$s.journal="$d\normal-journal"
@{generation=$s.generation;state='published';utc=[datetime]::UtcNow.AddDays(-2).ToString('o')}|ConvertTo-Json -Compress|Set-Content $s.journal
$okScript=[IO.File]::ReadAllBytes($s.normal_probe)
$badScript=[IO.File]::ReadAllText($s.normal_probe).Replace('healthy=$true','healthy=$false')
[IO.File]::WriteAllText($s.normal_probe,$badScript)
$s.normal_probe_hash=(Get-FileHash $s.normal_probe).Hash
try{Open-NormalWrites $s;throw 'Unsafe normal open'}catch{if($_.Exception.Message -eq 'Unsafe normal open'){throw}}
if((Get-Content $s.journal -Tail 1|ConvertFrom-Json).state -ne 'normal-failed' -or (Get-Service $s.gateway).Status -ne 'Stopped'){throw 'Failed normal transition not fenced'}
Resume-Publication $s
if((Get-Service $s.gateway).Status -ne 'Running' -or (Get-FileHash $s.active_config).Hash -ne $s.active_config_hash){throw 'Frozen reopen failed'}
[IO.File]::WriteAllBytes($s.normal_probe,$okScript)
$s.normal_probe_hash=(Get-FileHash $s.normal_probe).Hash
Open-NormalWrites $s
if((Get-FileHash $s.active_config).Hash -ne $s.normal_candidate_hash){throw 'Normal config not activated'}
'TIME_GATE_AND_NORMAL_SWITCH_PASS'
